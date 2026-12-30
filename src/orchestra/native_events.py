"""Чтение событий winws2. Только наблюдение за адресами из своего блока hosts запускает сетевую проверку."""

from __future__ import annotations

import ipaddress
import json
import re
import threading
import time
from collections import deque
from pathlib import Path

from orchestra._paths import EVENTS, RUNNING, STATE_LOCK, data_dir
from orchestra.event_text import EngineNotices, describe

# Движок дописывает пачки примерно раз в четверть секунды. Загружать весь журнал для сводки не нужно.
_READ_LIMIT = 256 * 1024
_LINE_LIMIT = 4096
_RECHECK_S = 30 * 60
_SYN_HOLD_S = 120
# При смене пресета не повторяем ту же проверку. На одном IP могут оставаться
# другие имена, на которые ещё не было ни одной пробы.
_LAST_RECHECK: dict[tuple[Path, str, str], float] = {}
_LINE_WARNING: dict[Path, tuple[threading.Event, float, str]] = {}
_SAFE_LABEL = re.compile(r"[A-Za-z0-9._+:#/-]{1,253}")
_DESCRIPTIONS = {
    "lock": "Стратегия закреплена",
    "unlock": "Закрепление снято",
    "relock": "Стратегия заменена",
    "reset": "Подбор начат заново",
    "success": "Сервер ответил",
    "fail": "Попытка не удалась",
    "addr_blocked": "Сервер не ответил на попытки подключения",
    "unreach": "Не удалось подключиться",
    "syn_broken": "Не сработал способ начала соединения",
    "faster": "Найден более быстрый вариант",
    "dpi_changed": "Движок пересматривает решения",
}


def _parse(line: bytes) -> dict | None:
    if not line or len(line) > _LINE_LIMIT:
        return None
    try:
        event = json.loads(line.decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    return event if isinstance(event, dict) and isinstance(event.get("ev"), str) else None


class EventTail:
    """Частично записанная строка дожидается перевода строки. Замена файла сбрасывает смещение."""

    def __init__(self, path: Path, *, skip_existing: bool = False):
        self.path = Path(path)
        self.offset = 0
        self._identity = None
        self._rest = b""
        if skip_existing and self.path.is_file():
            stat = self.path.stat()
            self.offset = stat.st_size
            self._identity = stat.st_dev, stat.st_ino

    def read(self) -> list[dict]:
        try:
            stat = self.path.stat()
        except FileNotFoundError:
            return []
        identity = stat.st_dev, stat.st_ino
        if self._identity != identity or stat.st_size < self.offset:
            self.offset = 0
            self._rest = b""
            self._identity = identity
        if stat.st_size == self.offset:
            return []
        with self.path.open("rb") as stream:
            stream.seek(self.offset)
            chunk = stream.read(_READ_LIMIT)
        self.offset += len(chunk)
        lines = (self._rest + chunk).split(b"\n")
        # Движок ограничивает строку события 1200 байтами. Не копим в памяти повреждённый файл.
        self._rest = lines.pop()[:_LINE_LIMIT + 1]
        return [event for line in lines if (event := _parse(line)) is not None]


def format_event(event: dict) -> str | None:
    from discord.call_diagnostics import format_call_event

    call = format_call_event(event)
    if call:
        return call
    kind = event.get("ev")
    if not isinstance(kind, str):
        return None
    text = _DESCRIPTIONS.get(kind) or describe(event)
    if not text:
        return None
    parts = []
    for key in ("host", "pool", "strategy"):
        value = event.get(key)
        if isinstance(value, str) and _SAFE_LABEL.fullmatch(value):
            if key == "host":
                try:
                    ipaddress.ip_address(value.removesuffix("#6"))
                except ValueError:
                    pass
                else:
                    continue
            parts.append(value.removesuffix("#6") + " (IPv6)" if value.endswith("#6") else value)
    return " · ".join([*parts, text])


def recent_events(folder: Path) -> tuple[tuple[str, ...], str | None]:
    from discord.call_diagnostics import summarize_calls

    path = folder / EVENTS
    try:
        with path.open("rb") as stream:
            size = stream.seek(0, 2)
            with STATE_LOCK:
                start = RUNNING.get(folder, 0)
            if start > size:
                start = 0
            offset = max(size - _READ_LIMIT, start)
            stream.seek(offset)
            lines = stream.read(_READ_LIMIT).split(b"\n")[:-1]
    except FileNotFoundError:
        return (), None
    if offset > start:
        # Первая строка могла начаться раньше выбранного фрагмента.
        lines = lines[1:]
    events = [event for line in lines if (event := _parse(line)) is not None]
    recent = deque(maxlen=12)
    for event in events:
        text = format_event(event)
        if text and (not recent or recent[-1] != text):
            recent.append(text)
    with STATE_LOCK:
        warning = _LINE_WARNING.get(folder)
        if warning and not warning[0].is_set() and warning[1] > time.monotonic():
            recent.append(warning[2])
    return tuple(recent), summarize_calls(events)


def _public_ip(value: object) -> str:
    try:
        ip = ipaddress.ip_address(str(value).strip().strip("[]"))
    except ValueError:
        return ""
    return str(ip) if ip.is_global and not ip.is_multicast and not ip.is_reserved and "%" not in str(ip) else ""


class _RelayFeedback:
    def __init__(self, cancelled: threading.Event, folder: Path):
        self._cancelled = cancelled
        self._folder = folder
        self._broken: dict[str, float] = {}

    def _recent(self, address: str, host: str, now: float, *, reserve: bool = False) -> bool:
        with STATE_LOCK:
            key = self._folder, address, host
            if now - _LAST_RECHECK.get(key, -1e9) < _RECHECK_S:
                return True
            if reserve:
                for stale in [k for k, seen in _LAST_RECHECK.items() if now - seen >= _RECHECK_S]:
                    _LAST_RECHECK.pop(stale, None)
                _LAST_RECHECK[key] = now
            return False

    def handle(self, event: dict) -> None:
        kind = event.get("ev")
        if kind not in ("syn_broken", "unreach", "addr_blocked") or event.get("port") != 443:
            return
        address = _public_ip(event.get("ip"))
        if not address or self._cancelled.is_set():
            return
        now = time.monotonic()
        if kind == "syn_broken":
            if len(self._broken) > 1024:
                self._broken = {key: t for key, t in self._broken.items() if now - t < _SYN_HOLD_S}
            self._broken[address] = now
            return
        # Данные внутри SYN могли помешать именно этой попытке. Движок уже учёл неудачу стратегии.
        if kind == "unreach" and now - self._broken.get(address, -1e9) < _SYN_HOLD_S:
            return
        host = str(event.get("sni") or event.get("host") or "").strip().lower().removesuffix("#6").rstrip(".")
        if kind == "addr_blocked" and (not host or event.get("pool") != "tls"):
            return
        if self._recent(address, host, now):
            return

        from hosts import commands, engine_verdicts, proxy_domains, relay_check
        from utils.probe_gate import HOSTS_ADDRESSES, Why, try_background, user_run_active

        if not commands.smart_addresses_enabled() or user_run_active():
            return
        names = commands.names_on_address(address)
        if not names or address not in proxy_domains.get_relay_addresses():
            return
        if host and host not in {name.lower().rstrip(".") for name in names}:
            return
        permit = try_background(HOSTS_ADDRESSES, why=Why.SIGNAL)
        if permit is None:
            return
        with permit:
            if self._cancelled.is_set() or self._recent(address, host, now, reserve=True):
                return
            # На одном IP могут быть сотни сайтов. Перепроверять их все по событию без имени
            # можно только после двух отказов TCP при работающем интернете.
            failed = relay_check.unreachable_relays([(host or names[0], address)], {address})
            if self._cancelled.is_set() or (not host and not failed):
                return
            confirmed = bool(failed) and relay_check.internet_reachable()
            if self._cancelled.is_set() or not commands.smart_addresses_enabled() or (not host and not confirmed):
                return
            if kind == "addr_blocked" and confirmed:
                if host not in {name.lower().rstrip(".") for name in commands.names_on_address(address)}:
                    return
                engine_verdicts.condemn(address, host)
            commands.recheck_after_unreachable(address, host=host)


class NativeMonitor:
    """Один последовательный обработчик на установку. Сетевые пробы не держат поток окна и запуск winws2."""

    def __init__(self, root: str | Path):
        self._root = root
        self._folder = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """После проверки пресета, перед запуском. Рабочий журнал остаётся только на этом компьютере."""
        with STATE_LOCK:
            if self._thread is not None:
                return
            folder = data_dir(self._root, create=True)
            if folder in RUNNING:
                raise RuntimeError("Наблюдение за автоподбором уже запущено")
            path = folder / EVENTS
            # Движок открывает файл на дозапись. Большой журнал можно обнулить только между запусками.
            if path.exists() and path.stat().st_size >= 8 * 1024 * 1024:
                with path.open("wb"):
                    pass
            tail = EventTail(path, skip_existing=True)
            self._folder = folder
            self._stop = threading.Event()
            self._thread = threading.Thread(
                target=self._watch, args=(tail, self._stop), name="net67-orchestra", daemon=True,
            )
            RUNNING[folder] = tail.offset
            try:
                self._thread.start()
            except Exception:
                RUNNING.pop(folder, None)
                self._thread = None
                raise

    def stop(self) -> None:
        with STATE_LOCK:
            if self._thread is None:
                return
            self._stop.set()
            _LINE_WARNING.pop(self._folder, None)
            RUNNING.pop(self._folder, None)
            self._thread = None

    @staticmethod
    def _watch(tail: EventTail, stop: threading.Event) -> None:
        from log.log import log
        from orchestra.provider_watch import DOWN, from_installation

        folder = tail.path.parent
        feedback = _RelayFeedback(stop, folder)
        try:
            line = from_installation(folder.parent.parent)
        except Exception as exc:
            # Сбой чтения старой статистики не должен останавливать обработку новых событий.
            log(f"Не удалось загрузить историю прямых подключений — {type(exc).__name__}", "WARNING")
            line = None
        notices = EngineNotices()
        warned = False
        while not stop.wait(0.5):
            try:
                for event in tail.read():
                    if stop.is_set():
                        return
                    changed = line.note(event) if line is not None else None
                    if changed:
                        log(f"Автоподбор · {changed}", "INFO")
                    if text := notices.take(event, time.monotonic()):
                        log(f"Автоподбор · {text}", "INFO")
                    # Отдельный IP нельзя считать нерабочим, пока не отвечают и обычные сайты.
                    if line is None or not line.warning:
                        feedback.handle(event)
                with STATE_LOCK:
                    if stop.is_set():
                        return
                    if line is not None and line.warning:
                        _LINE_WARNING[folder] = (stop, time.monotonic() + 10, DOWN)
                    else:
                        _LINE_WARNING.pop(folder, None)
                warned = False
            except Exception as exc:
                if not warned:
                    log(f"Не удалось обработать события автоподбора — {exc}", "WARNING")
                    warned = True
