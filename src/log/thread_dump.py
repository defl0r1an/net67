"""Снимки стеков всех потоков для разбора зависаний.

`crash_handler` покрывает падения, но не зависания: процесс жив, окно не
отвечает, а в логе — пустой промежуток. Здесь лежат два инструмента, которыми
`ui.ui_freeze_watchdog` превращает такой эпизод в улику.

Почему уровня два:

* `format_thread_dump()` — питоновский снимок: имена потоков и Python-стеки.
  Читаемый, но выполняется только пока GIL свободен, то есть когда GUI-поток
  занят долгой работой, а не мёртв.
* `FaulthandlerHangTimer` — сторожевой таймер в нативном потоке. Он не берёт
  GIL, поэтому пишет стеки и при настоящем дедлоке: правка QWidget из чужого
  потока на Windows уходит в `SendMessage` оконному потоку, который не может
  ответить, пока вызывающий держит GIL, — в таком эпизоде питоновский код в
  процессе больше не исполняется вообще.

Модуль намеренно не знает про Qt: Qt-обвязка живёт в `ui/ui_freeze_watchdog.py`.
"""

from __future__ import annotations

import _thread
import datetime
import os
import threading
import time
from pathlib import Path

from log.live_stack import all_thread_places, format_places, places_from

DISABLE_ENV_VAR = "ZAPRET_DISABLE_HANG_DUMPS"
FAULTHANDLER_DUMP_NAME = "hangs_faulthandler.log"


DISARM_WAIT_S = 1.0
DUMP_QUIET_S = 0.9  # столько файл снимка не растёт — снимок дописан
DUMP_GIVE_UP_S = 30.0  # срок вышел, а в файле ничего: снимка уже не будет (диск полон)
DUMP_SOON_S = 0.2  # до срока осталось меньше — считаем, что снимок уже начат
REARM_EVERY_S = 30.0  # чаще взвода нет: каждый может остановить всю программу


def is_thread_dump_disabled(environ: dict[str, str] | None = None) -> bool:
    source = os.environ if environ is None else environ
    return str(source.get(DISABLE_ENV_VAR, "")).strip() == "1"


def format_thread_dump(
    *,
    stalled_seconds: float,
    gui_thread_ident: int | None = None,
    frames: dict[int, object] | None = None,
    threads: list[threading.Thread] | None = None,
    now_text: str | None = None,
) -> str:
    """Читаемый отчёт: имена потоков + Python-стеки на момент вызова."""
    timestamp = now_text or datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    # Освобождаем живые кадры до чтения файлов с исходным кодом.
    stacks = all_thread_places() if frames is None else {
        ident: places_from(frame) for ident, frame in frames.items()
    }
    thread_list = list(threading.enumerate()) if threads is None else list(threads)
    names = {int(thread.ident): thread for thread in thread_list if thread.ident is not None}

    lines = [
        "=" * 80,
        f"🧊 UI FREEZE REPORT - {timestamp}",
        "=" * 80,
        "",
        f"Интерфейс не отвечает: {stalled_seconds:.1f}с",
        f"GUI thread id: {gui_thread_ident if gui_thread_ident is not None else 'неизвестен'}",
        f"Всего потоков: {len(thread_list)}",
        "",
    ]

    for ident, places in sorted(stacks.items()):
        thread = names.get(int(ident))
        name = thread.name if thread is not None else "<unknown>"
        marks = []
        if thread is not None and thread.daemon:
            marks.append("daemon")
        if gui_thread_ident is not None and int(ident) == int(gui_thread_ident):
            marks.append("GUI")
        suffix = f" [{', '.join(marks)}]" if marks else ""
        lines.append("─" * 40)
        lines.append(f"Thread {ident}: {name}{suffix}")
        lines.append("─" * 40)
        try:
            lines.extend(line.rstrip() for line in format_places(places))
        except Exception as exc:  # pragma: no cover - защита от гонки со снятием потока
            lines.append(f"<не удалось получить стек: {exc}>")
        lines.append("")

    lines.append("=" * 80)
    return "\n".join(lines)


def dump_reports_dir() -> Path:
    from config.runtime_layout import APPLICATION_PATHS

    return Path(APPLICATION_PATHS.crash_logs_dir)


def save_thread_dump(
    report: str,
    *,
    folder: Path | str | None = None,
    now_text: str | None = None,
) -> str:
    """Кладёт отчёт рядом с крэш-логами. Возвращает путь либо пустую строку."""
    try:
        target = Path(folder) if folder is not None else dump_reports_dir()
        target.mkdir(parents=True, exist_ok=True)
        timestamp = now_text or datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        path = target / f"freeze_{timestamp}.log"
        # Длинные стеки сотен фоновых работников могут многократно повторяться.
        data = report.encode("utf-8", "replace")
        if len(data) > 256 * 1024:
            marker = "\n… Остальные стеки опущены\n".encode()
            data = data[:256 * 1024 - len(marker)].decode("utf-8", "ignore").encode() + marker
        path.write_bytes(data)
        return str(path)
    except Exception:
        return ""


class FaulthandlerHangTimer:
    """Системный таймер защищает от остановки Python. Не перезапускаем его во время записи или запуска предыдущего потока."""

    def __init__(self, path: Path | str, *, rest_seconds: float = REARM_EVERY_S,
                 start_thread_fn=_thread.start_new_thread, loader_free_fn=None) -> None:
        self._path = Path(path)
        self._rest_seconds = max(0.0, float(rest_seconds))
        self._file = None
        # где в файле кончается шапка этого запуска: всё, что выше, писали прошлые запуски
        self._session_from = 0
        self._armed = False
        self._loader_free_fn = loader_free_fn
        self._start_thread_fn = start_thread_fn
        self._armed_at = 0.0
        self._due_at = 0.0
        self._passed_due_at = 0.0  # последний срок, до которого окно не дожило
        self._size_known = 0  # длина файла без снимка, который сейчас пишется
        self._dump_over = threading.Event()
        self._stop_watcher = threading.Event()
        self._retry_watch_at: float | None = None
        self._longest_wait = 0.0
        self._thread_started = threading.Event()
        self._loader_busy_since: float | None = None
        self._loader_pause = 0.0

    @property
    def path(self) -> Path:
        return self._path

    def _ensure_file(self):
        if self._file is not None:
            return self._file
        self._path.parent.mkdir(parents=True, exist_ok=True)
        # Файл можно переносить только до первого взведения системного таймера.
        try:
            if self._path.stat().st_size >= 2 * 1024 * 1024:
                self._path.replace(self._path.with_suffix(".previous.log"))
        except OSError:
            pass
        handle = open(self._path, "a", encoding="utf-8")
        handle.write(f"\n{'=' * 60}\n")
        handle.write(f"Session started: {datetime.datetime.now()}\n")
        handle.write(f"{'=' * 60}\n\n")
        handle.flush()
        self._file = handle
        self._size_known = self._session_from = os.fstat(handle.fileno()).st_size
        return handle

    def take_loader_pause(self) -> float:
        """Сколько секунд Windows не давала начать новый поток (загружала библиотеку); отдаётся один раз."""
        pause, self._loader_pause = self._loader_pause, 0.0
        return pause

    def take_own_wait(self) -> float:
        """Сколько секунд самый долгий взвод держал общий замок Python, то есть всю программу; отдаётся один раз."""
        wait, self._longest_wait = self._longest_wait, 0.0
        return wait

    def _dump_in_progress(self, now: float) -> bool:
        """Срок вышел, и поток-таймер пишет снимок (или вот-вот начнёт): отменять его — значит ждать его диск."""
        if now < self._due_at - DUMP_SOON_S:
            return False
        self._passed_due_at = self._due_at
        if self._retry_watch_at is not None and now >= self._retry_watch_at:
            self._start_watcher()
        return not self._dump_over.is_set()

    def _start_watcher(self) -> None:
        try:
            self._start_thread_fn(
                self._watch_timer, (self._thread_started, self._stop_watcher, self._dump_over, self._due_at)
            )
            self._retry_watch_at = None
        except RuntimeError:
            # При нехватке потоков таймер уже запущен. Пропускаем сам момент снимка,
            # но оставляем возможность дождаться записи на следующем сигнале окна.
            self._retry_watch_at = max(self._due_at, time.monotonic()) + DUMP_QUIET_S
            self._thread_started.set()

    def _watch_timer(
        self, started: threading.Event, stop: threading.Event, over: threading.Event, due_at: float
    ) -> None:
        # Создание потока ровно во время обхода стеков faulthandler приводило к падению
        # Python на Windows. Оставляем ждать уже запущенный при взводе поток-метку.
        started.set()
        if stop.wait(max(0.0, due_at - time.monotonic()) + 0.05):
            return
        seen_size, seen_at = self._size_known, time.monotonic()
        while not stop.is_set():
            size, now = self.written(), time.monotonic()
            if size != seen_size:
                seen_size, seen_at = size, now
            elif (size > self._size_known and now - seen_at >= DUMP_QUIET_S) or (
                size <= self._size_known and now - due_at >= DUMP_GIVE_UP_S
            ):
                if not stop.is_set():
                    self._size_known = seen_size
                    over.set()
                return
            stop.wait(0.05)

    def was_due(self, since: float, until: float) -> bool:
        """Выходил ли срок таймера за это время: только тогда отсутствие снимка что-то значит."""
        return any(since <= due <= until - DUMP_QUIET_S for due in (self._passed_due_at, self._due_at))

    def arm(self, timeout_seconds: float) -> None:
        import faulthandler

        now, timeout = time.monotonic(), max(float(timeout_seconds), 0.1)
        if self._armed and now - self._armed_at < self._rest_seconds:
            return
        ready = self._loader_free_fn if self._loader_free_fn is not None else self._thread_started.is_set
        if self._armed and not ready():
            # Окно живо, а новый поток начаться не может: его не пускает Windows, а не остановка самой программы.
            if self._loader_busy_since is None:
                self._loader_busy_since = now
            return
        if self._armed and self._dump_in_progress(now):
            return
        if self._loader_busy_since is not None:
            self._loader_pause, self._loader_busy_since = now - self._loader_busy_since, None
        file = self._ensure_file()
        asked_at = time.monotonic()
        # Таймер переживает весь отдых и ещё ``timeout``: столько окно должно молчать самое меньшее.
        faulthandler.dump_traceback_later(self._rest_seconds + timeout, repeat=False, file=file, exit=False)
        armed_at = time.monotonic()
        self._longest_wait = max(self._longest_wait, armed_at - asked_at)
        self._stop_watcher.set()
        self._stop_watcher = threading.Event()
        self._armed, self._armed_at, self._thread_started = True, armed_at, threading.Event()
        self._due_at, self._dump_over = armed_at + self._rest_seconds + timeout, threading.Event()
        self._start_watcher()

    def written(self) -> int:
        """Сколько байт уже в файле. Спрашивается у открытого файла: размер в папке Windows обновляет только при закрытии."""
        try:
            return os.fstat(self._file.fileno()).st_size if self._file is not None else 0
        except (OSError, ValueError):
            return 0

    def text_since(self, offset: int) -> str:
        """Шапка и старые снимки в общем файле не относятся к этой остановке."""
        if self._file is None:
            return ""
        try:
            with open(self._path, "rb") as handle:
                handle.seek(max(0, int(offset), self._session_from))
                return handle.read(256 * 1024).decode("utf-8", "replace")
        except OSError:
            return ""

    def disarm(self) -> None:
        import faulthandler

        if not self._armed:
            return
        # Отмена тоже ждёт поток-таймер с замком Python: если он так и не начал работать, отменять нечего.
        until = time.monotonic() + DISARM_WAIT_S
        while self._dump_in_progress(time.monotonic()) and time.monotonic() < until:
            time.sleep(0.05)
        if self._thread_started.wait(DISARM_WAIT_S) and not self._dump_in_progress(time.monotonic()):
            faulthandler.cancel_dump_traceback_later()
            self._stop_watcher.set()
            self._armed = False

    def close(self) -> None:
        self.disarm()
        if self._armed:  # поток-таймер ещё может начать работать и писать в этот файл
            return
        handle = self._file
        self._file = None
        if handle is not None:
            try:
                handle.close()
            except Exception:
                pass


__all__ = [
    "DISABLE_ENV_VAR",
    "FAULTHANDLER_DUMP_NAME",
    "FaulthandlerHangTimer",
    "dump_reports_dir",
    "format_thread_dump",
    "is_thread_dump_disabled",
    "save_thread_dump",
]
