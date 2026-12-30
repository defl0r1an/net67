"""Память winws2. В рабочую базу пишет только сам движок, ручной выбор меняется между запусками."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from orchestra._paths import DATABASE, RUNNING, STATE_LOCK, _check_path, data_dir


BEFORE_RESET = "before-reset.sqlite"
_LEARNED = ("host_stat", "host_lock", "strategy_stat")


@dataclass(frozen=True, slots=True)
class SiteChoice:
    host: str
    pool: str
    strategy: str
    manual: bool = False
    locked: bool = False
    successes: int = 0
    failures: int = 0


@dataclass(frozen=True, slots=True)
class NativeStatus:
    sites: int = 0
    locked: int = 0
    recent: tuple[str, ...] = ()
    choices: tuple[SiteChoice, ...] = ()
    calls: str | None = None
    can_undo_reset: bool = False

    def choice_for(self, host: str, pool: str = "tls", *, ipv6: bool = False) -> SiteChoice | None:
        """Поддомен с собственной оценкой важнее общей записи. IPv6 движок помнит отдельно под суффиксом #6."""
        target = str(host or "").strip().casefold()
        if target.endswith("#6"):
            target = target[:-2]
            ipv6 = True
        target = target.rstrip(".")
        if not target:
            return None
        found = None
        for item in self.choices:
            if item.pool != pool or item.host.endswith("#6") != ipv6:
                continue
            name = item.host.removesuffix("#6").casefold()
            if name == target:
                return item
            if (name and "." in name and not name[-1].isdigit() and target.endswith("." + name)
                    and (found is None or len(item.host) > len(found.host))):
                found = item
        return found


# На сотнях вариантов для каждого из тысяч сайтов выбор в Python занимает поток интерфейса надолго.
# SQLite сворачивает статистику до одной записи на сайт и протокол. Закрепление пользователя важнее
# выученного. Пока нет ни одного закрепления, показываем вариант с лучшей долей ответов.
_CHOICES_SQL = """
    WITH s AS (
        SELECT pool, host, id,
               CAST(ROUND(ok) AS INTEGER) AS ok, CAST(ROUND(fail) AS INTEGER) AS fail
        FROM host_stat WHERE ROUND(ok) > 0 OR ROUND(fail) > 0),
    best AS (
        SELECT pool, host, id, ok, fail, ROW_NUMBER() OVER (
            PARTITION BY pool, host ORDER BY ROUND(100.0 * ok / (ok + fail)) DESC, ok DESC, id) AS n
        FROM s),
    lk AS (
        SELECT pool, host, id, 1 AS manual FROM user_lock
        UNION ALL
        SELECT pool, host, id, 0 FROM host_lock h
        WHERE NOT EXISTS (SELECT 1 FROM user_lock u WHERE u.pool = h.pool AND u.host = h.host)),
    keys AS (SELECT pool, host FROM s UNION SELECT pool, host FROM lk)
    SELECT k.host, k.pool, COALESCE(lk.id, best.id, ''), COALESCE(lk.manual, 0), lk.id IS NOT NULL,
           COALESCE(s.ok, 0), COALESCE(s.fail, 0)
    FROM keys k
    LEFT JOIN lk ON lk.pool = k.pool AND lk.host = k.host
    LEFT JOIN best ON best.pool = k.pool AND best.host = k.host AND best.n = 1
    LEFT JOIN s ON s.pool = k.pool AND s.host = k.host AND s.id = COALESCE(lk.id, best.id)
    ORDER BY 4 DESC, 5 DESC, 1, 2
"""
_EXPECTED_TABLES = {"host_stat", "strategy_stat", "host_lock", "user_lock", "user_block", "strategy", "meta"}


@contextmanager
def _database(path: Path, *, writable: bool = False) -> Iterator[sqlite3.Connection]:
    # Оба режима требуют уже существующую базу. Новые таблицы создаёт только winws2 при первом запуске.
    try:
        mode = "rw" if writable else "ro"
        con = sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True, timeout=1.0)
        try:
            con.execute("PRAGMA trusted_schema = OFF")
            con.execute("BEGIN IMMEDIATE" if writable else "BEGIN")
            tables = {row[0] for row in con.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
            if not _EXPECTED_TABLES <= tables or con.execute(
                "SELECT value FROM meta WHERE key='schema_version'"
            ).fetchone() != ("1",):
                raise RuntimeError("Неизвестный формат базы автоподбора")
            yield con
            if writable:
                con.commit()
        finally:
            con.close()
    except sqlite3.Error as exc:
        raise RuntimeError("Не удалось открыть или изменить базу автоподбора") from exc


def _choices(con: sqlite3.Connection) -> Iterator[SiteChoice]:
    for host, pool, strategy, manual, locked, ok, fail in con.execute(_CHOICES_SQL):
        if all(isinstance(value, str) and value for value in (host, pool, strategy)):
            yield SiteChoice(host, pool, strategy, bool(manual), bool(locked), ok, fail)


def direct_history(root: str | Path) -> list:
    """История прямых подключений для оценки общих сбоев. Движок мог ещё не создать базу."""
    try:
        path = data_dir(root) / DATABASE
        if path.is_file() and path.stat().st_size:
            with _database(path) as con:
                return con.execute(
                    "SELECT host, id, ok, fail FROM host_stat "
                    "WHERE pool='tls' AND id GLOB 'pass*' AND ok>=1 ORDER BY ok DESC LIMIT 20000"
                ).fetchall()
    except (OSError, RuntimeError, ValueError):
        pass
    return []


def _has_learning(con: sqlite3.Connection) -> bool:
    return any(con.execute(f"SELECT 1 FROM main.{table} LIMIT 1").fetchone() for table in _LEARNED)


def _available_copy(path: Path) -> bool:
    try:
        _check_path(path)
        return path.is_file() and path.stat().st_size > 0 and not any(
            os.path.lexists(str(path) + suffix) for suffix in ("-wal", "-shm", "-journal")
        )
    except (OSError, ValueError):
        return False


def read_status(root: str | Path) -> NativeStatus:
    """Чтение для страницы из рабочего потока. Отсутствие базы до первого запуска штатно."""
    from orchestra.native_events import recent_events

    folder = data_dir(root)
    db = folder / DATABASE
    choices = ()
    can_undo = False
    if db.is_file() and db.stat().st_size:
        with _database(db) as con:
            choices = tuple(_choices(con))
            can_undo = not _has_learning(con) and _available_copy(folder / BEFORE_RESET)
    recent, calls = recent_events(folder)
    return NativeStatus(len(choices), sum(item.locked for item in choices), recent, choices, calls, can_undo)


@contextmanager
def _stopped(root: str | Path, is_running: Callable[[], bool]) -> Iterator[sqlite3.Connection]:
    # Не берём блокировку службы из-под STATE_LOCK. При старте в обратном порядке раннер мог бы зависнуть.
    if not callable(is_running) or is_running() is not False:
        raise RuntimeError("Для изменения автоподбора сначала остановите обход")
    with STATE_LOCK:
        folder = data_dir(root)
        if folder in RUNNING:
            raise RuntimeError("Для изменения автоподбора сначала остановите обход")
        if not (folder / DATABASE).is_file():
            raise RuntimeError("База автоподбора ещё не создана")
        with _database(folder / DATABASE, writable=True) as con:
            yield con


def _backup_before_reset(con: sqlite3.Connection) -> None:
    # Повторный сброс пустой базы не должен затереть последнюю полезную копию.
    if not _has_learning(con):
        return
    source = Path(con.execute("PRAGMA database_list").fetchone()[2])
    target = source.with_name(BEFORE_RESET)
    started = time.monotonic()

    def check_time(_status, _remaining, _count):
        if time.monotonic() - started > 10:
            raise TimeoutError("Не удалось дождаться копии базы")

    try:
        _check_path(target)
        if any(os.path.lexists(str(target) + ext) for ext in ("-wal", "-shm", "-journal")):
            raise OSError("Предыдущая копия открыта")
        # Простое копирование файла потеряло бы записи WAL. Сама транзакция записи
        # удерживает базу от изменений, поэтому для backup открываем второго читателя.
        with tempfile.TemporaryDirectory(dir=source.parent, prefix=".before-reset-") as tmp:
            staged = Path(tmp) / BEFORE_RESET
            with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=1)) as reader, \
                    closing(sqlite3.connect(staged)) as copy:
                reader.execute("PRAGMA trusted_schema = OFF")
                copy.execute("PRAGMA trusted_schema = OFF")
                reader.backup(copy, pages=128, progress=check_time, sleep=0.05)
                copy.execute("PRAGMA journal_mode = DELETE")
                if copy.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise OSError("База не прошла проверку")
            os.replace(staged, target)
    except (OSError, sqlite3.Error, ValueError) as exc:
        raise RuntimeError("Не удалось сохранить копию. Обучение осталось без изменений") from exc


def clear_learned(root: str | Path, *, is_running: Callable[[], bool]) -> None:
    """Сохранить ручные закрепления и запреты. Только обучение этого режима хранится в этих трёх таблицах."""
    with _stopped(root, is_running) as con:
        _backup_before_reset(con)
        for table in _LEARNED:
            con.execute(f"DELETE FROM main.{table}")


def undo_reset(root: str | Path, *, is_running: Callable[[], bool]) -> None:
    """Вернуть только удалённые сбросом данные. Закрепления могли измениться после сброса."""
    with _stopped(root, is_running) as con:
        if _has_learning(con):
            raise RuntimeError("Уже появились новые результаты. Отменить сброс без их потери нельзя.")
        path = Path(con.execute("PRAGMA database_list").fetchone()[2]).with_name(BEFORE_RESET)
        if not _available_copy(path):
            raise RuntimeError("Копия обучения недоступна. Обновите список решений.")
        try:
            con.execute("ATTACH DATABASE ? AS saved", (path.as_uri() + "?mode=ro",))
            if con.execute("PRAGMA saved.quick_check").fetchall() != [("ok",)] or con.execute(
                "SELECT value FROM saved.meta WHERE key='schema_version'"
            ).fetchone() != ("1",):
                raise RuntimeError("Копия обучения повреждена или имеет другой формат.")
            # Новая версия движка могла изменить таблицы после сброса. Все три возвращаются вместе.
            for table in _LEARNED:
                current = con.execute(f"PRAGMA main.table_info({table})").fetchall()
                saved = con.execute(f"PRAGMA saved.table_info({table})").fetchall()
                if current != saved or not con.execute(
                    "SELECT 1 FROM saved.sqlite_schema WHERE type='table' AND name=?", (table,)
                ).fetchone():
                    raise RuntimeError("Таблицы копии обучения отличаются от текущих.")
                con.execute(f"INSERT INTO main.{table} SELECT * FROM saved.{table}")
            if not _has_learning(con):
                raise RuntimeError("В копии нет сохранённых результатов.")
        except sqlite3.Error as exc:
            raise RuntimeError("Не удалось прочитать копию обучения. Решения не изменились.") from exc


def set_pinned(
    root: str | Path, choice: SiteChoice, pinned: bool, *, is_running: Callable[[], bool],
) -> None:
    """Движок читает user_lock один раз при старте. Менять запись при работающем процессе бесполезно."""
    from orchestra._config import has_strategy

    if not isinstance(choice, SiteChoice) or not isinstance(pinned, bool):
        raise ValueError("Выберите сайт в списке автоподбора")
    if pinned and not has_strategy(root, choice.pool, choice.strategy):
        raise ValueError("Стратегии больше нет в каталоге")
    with _stopped(root, is_running) as con:
        current = next((row for row in _choices(con) if row.pool == choice.pool and row.host == choice.host), None)
        if current is None or current.strategy != choice.strategy or current.manual != choice.manual:
            raise ValueError("Выбор уже изменился. Обновите список автоподбора")
        key = current.pool, current.host
        if pinned:
            if not current.locked and not current.successes:
                raise ValueError("Этот вариант ещё ни разу не сработал")
            if con.execute("SELECT 1 FROM strategy WHERE pool=? AND id=?", (current.pool, current.strategy)).fetchone() is None:
                raise ValueError("Эту стратегию движок ещё не использовал")
            con.execute("INSERT OR REPLACE INTO user_lock(pool, host, id) VALUES(?, ?, ?)", (*key, current.strategy))
        else:
            if not current.manual:
                raise ValueError("Для сайта нет ручного закрепления")
            # Если оставить выученное закрепление, сразу после снятия сайт опять покажется закреплённым.
            con.execute("DELETE FROM user_lock WHERE pool=? AND host=?", key)
            con.execute("DELETE FROM host_lock WHERE pool=? AND host=?", key)
