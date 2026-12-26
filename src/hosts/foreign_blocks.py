"""Диагностика локальных перенаправлений в пользовательских строках hosts. Только чтение."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

from hosts.hosts_blocks import BLOCK_USER, ROLE_ENTRY, STATE_NONE, classify_hosts_line

SINK_ADDRESSES = frozenset({"0.0.0.0", "127.0.0.1", "::", "::1", "0:0:0:0:0:0:0:0", "0:0:0:0:0:0:0:1"})
LOCAL_NAMES = frozenset({"localhost", "localhost.localdomain", "local", "broadcasthost", "ip6-localhost", "ip6-loopback"})
LISTS = ("russia-blacklist.txt", "porn.txt")


@dataclass(frozen=True)
class Sink:
    line: int  # с единицы, как в редакторе
    address: str
    name: str


def find_sinks(text: str, wanted: Callable[[str], bool]) -> list[Sink]:
    """Чужие строки «адрес-никуда имя» для имён, которые `wanted` считает нужными, по порядку файла."""
    from hosts.hosts import _parse_hosts_mapping_line

    found: list[Sink] = []
    seen: set[str] = set()
    state = STATE_NONE
    for number, line in enumerate(str(text or "").splitlines(), start=1):
        kind, role, state = classify_hosts_line(line, state)
        if kind != BLOCK_USER or role != ROLE_ENTRY:
            continue
        parsed = _parse_hosts_mapping_line(line)
        if parsed is None:
            continue
        address, names, _comment = parsed
        if address.strip().casefold() not in SINK_ADDRESSES:
            continue
        for name in names:
            key = name.strip().rstrip(".").casefold()
            if not key or key in LOCAL_NAMES or key in seen or not wanted(key):
                continue
            seen.add(key)
            found.append(Sink(number, address.strip(), key))
    return found


def _read_list(path: Path) -> set[str]:
    names: set[str] = set()
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for raw in f:
                item = raw.split("#", 1)[0].strip().lstrip("*.").rstrip(".").casefold()
                if item and "." in item and " " not in item:
                    names.add(item)
    except OSError:
        pass
    return names


def list_matcher(list_dirs: Iterable[str | os.PathLike]) -> Callable[[str], bool]:
    """Имя или любой его родитель есть в списках заблокированных сайтов (первая папка, где файл нашёлся)."""
    names: set[str] = set()
    for file_name in LISTS:
        for folder in list_dirs:
            path = Path(folder) / file_name
            if path.is_file():
                names |= _read_list(path)
                break

    def wanted(name: str) -> bool:
        parts = str(name or "").casefold().split(".")
        return any(".".join(parts[i:]) in names for i in range(len(parts) - 1))

    return wanted


def _list_dirs() -> list[str]:
    from lists.core.paths import get_lists_base_dir, get_lists_dir

    return [get_lists_dir(), get_lists_base_dir()]


def scan(*, read: Callable[[], str | None] | None = None, list_dirs: Iterable[str] | None = None) -> list[Sink]:
    if read is None:
        from hosts.hosts import safe_read_hosts_file as read
    text = read() or ""
    # Обычно подходящих перенаправлений в файле вообще нет. В этом случае не читаем
    # большие списки и не задерживаем остальные проверки при запуске.
    candidates = find_sinks(text, lambda _name: True)
    if not candidates:
        return []
    wanted = list_matcher(_list_dirs() if list_dirs is None else list_dirs)
    return [entry for entry in candidates if wanted(entry.name)]


def startup_notification() -> dict | None:
    from app_notifications import advisory_notification

    sinks = scan()
    if not sinks:
        return None
    # В уведомлении достаточно номеров строк. Не выводим названия сайтов поверх других окон.
    lines = list(dict.fromkeys(str(sink.line) for sink in sinks))
    preview = ", ".join(lines[:5]) + ("…" if len(lines) > 5 else "")
    return advisory_notification(
        level="warning", title="Проверьте записи в hosts",
        content=f"Часть сайтов направлена на локальный адрес. Если они не открываются, проверьте строки {preview} "
                "в редакторе hosts. Эти записи net67 не меняет.",
        source="startup.hosts", queue="startup", duration=15000, dedupe_key="startup.hosts.foreign",
    )
