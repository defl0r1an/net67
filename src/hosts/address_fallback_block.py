"""Временные адреса BlockCheck. Остальные части hosts меняют только их владельцы."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from ipaddress import ip_address

from hosts.commands import hosts_write_lock
from hosts.hosts import safe_read_hosts_file, safe_write_hosts_file
from hosts.hosts_blocks import FALLBACK_BEGIN, FALLBACK_END, mapping_domains

TTL = timedelta(hours=24)
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_LINE = re.compile(r"(\S+) (\S+) # until (\S+)(?: from (\S+))?")


@dataclass(frozen=True)
class Entry:
    ip: str
    until: datetime
    original: str = ""


def public_address(value: str) -> bool:
    try:
        address = ip_address(value)
    except ValueError:
        return False
    return address.is_global and not address.is_multicast and "%" not in value


def valid_site(name: str) -> bool:
    if "." not in name or len(name) > 253 or not all(_LABEL.fullmatch(s) for s in name.split(".")):
        return False
    return not name.split(".")[-1].isdigit() and not name.endswith((".localhost", ".local", ".internal"))


def _parse(text: str) -> tuple[str, dict[str, Entry]] | None:
    outside = []
    entries = {}
    inside = False
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if stripped == FALLBACK_BEGIN and not inside:
            inside = True
        elif stripped == FALLBACK_END and inside:
            inside = False
        elif not inside:
            outside.append(line)
        else:
            # При повреждённых границах или ручных правках не вырезаем остаток файла.
            match = _LINE.fullmatch(stripped)
            if not match:
                return None
            ip, host, deadline, bad = match.groups()
            try:
                until = datetime.fromisoformat(deadline)
            except ValueError:
                return None
            if (not valid_site(host) or not public_address(ip) or until.tzinfo is not None
                    or bad and not public_address(bad) or host in entries):
                return None
            entries[host] = Entry(ip, until, bad or "")
    return None if inside else ("".join(outside), entries)


def _build(outside: str, entries: dict[str, Entry]) -> str:
    if not entries:
        return outside
    prefix = outside + ("\n" if outside and not outside.endswith("\n") else "")
    lines = [FALLBACK_BEGIN]
    for name, row in sorted(entries.items()):
        origin = f" from {row.original}" if row.original else ""
        lines.append(f"{row.ip} {name} # until {row.until.isoformat(timespec='seconds')}{origin}")
    return prefix + "\n".join([*lines, FALLBACK_END, ""])


def _taken(outside: str) -> set[str]:
    return {name.lower().rstrip(".") for line in outside.splitlines() for name in mapping_domains(line)}


def _flush() -> None:
    from dns.commands import flush_dns_cache
    from log.log import log

    try:
        if not flush_dns_cache().success:
            log("Запасной адрес записан, но кэш DNS не очищен", "WARNING")
    except Exception as exc:
        log(f"Кэш DNS после изменения hosts не очищен. {exc}", "WARNING")


def set_entry(name: str, ip: str, original: str = "", *, now: datetime | None = None) -> bool:
    key = name.strip().lower().rstrip(".")
    if not valid_site(key) or not public_address(ip) or (original and not public_address(original)):
        return False
    with hosts_write_lock():
        text = safe_read_hosts_file()
        parsed = _parse(text) if text is not None else None
        if parsed is None:
            return False
        outside, entries = parsed
        if key in _taken(outside):
            return False
        entries[key] = Entry(ip, (now or datetime.now()) + TTL, original)
        if not safe_write_hosts_file(_build(outside, entries)):
            return False
    _flush()
    return True


def answers(ip: str, host: str) -> bool:
    from hosts.address_probe import ALIVE, check_address

    return valid_site(host) and public_address(ip) and check_address(ip, host, front=host).verdict == ALIVE


def refresh(*, check: bool, now: datetime | None = None, probe: Callable = answers) -> bool:
    """Сетевые пробы идут без замка. После них сверяем, что человек не поменял запись."""
    from utils.probe_gate import user_run_active

    moment = now or datetime.now()
    with hosts_write_lock():
        text = safe_read_hosts_file()
        if not text or FALLBACK_BEGIN not in text:
            return False
        parsed = _parse(text)
    if not parsed:
        return False
    outside, existing = parsed
    used = _taken(outside)
    updates: dict[str, Entry | None] = {}
    for host, row in existing.items():
        if host in used or row.until <= moment:
            updates[host] = None
        elif check and row.original and not user_run_active():
            if probe(row.original, host):
                updates[host] = None
            elif row.until - moment < TTL / 2 and not user_run_active() and probe(row.ip, host):
                updates[host] = Entry(row.ip, moment + TTL, row.original)
    if not updates:
        return False
    with hosts_write_lock():
        text = safe_read_hosts_file()
        parsed = _parse(text) if text else None
        if not parsed:
            return False
        outside, current = parsed
        used = _taken(outside)
        after = dict(current)
        for host, row in updates.items():
            if existing[host] != current.get(host):
                continue
            if row is None or host in used:
                after.pop(host, None)
            else:
                after[host] = row
        if after == current or not safe_write_hosts_file(_build(outside, after)):
            return False
    if after.keys() != current.keys():
        _flush()
    return True
