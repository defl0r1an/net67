"""Наблюдаемые признаки паузы процесса без предположений о сторонних программах."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass

# Снимок снимается через 8 секунд после последнего удара окна; короче этой остановки его отсутствие ничего не значит.
SNAPSHOT_EXPECTED_S = 10.0
CPU_SHORT_PERCENT = 85.0
# Счётчик включает и обращения без чтения с диска.
PAGING_FAULTS = 5000
_FRAMES_SHOWN = 3
_THREADS_SHOWN = 14
# вершина стека потока, который просто ждёт своей очереди
_WAITING = frozenset({"wait", "get", "sleep", "select", "_worker", "run_forever", "_run_once", "wait_fn", "_readerthread"})
_THREAD_RE = re.compile(r"^(?:Current thread|Thread) (0x[0-9a-fA-F]+)(?: \[([^\]]*)\])? \(most recent call first\)")
_FRAME_RE = re.compile(r'^\s+File "([^"]*)", line (\d+) in (.+)$')


@dataclass(frozen=True)
class Reading:
    """Показания счётчиков в один момент; None — система не сказала."""

    process_cpu: float
    system_idle: float | None = None
    system_total: float | None = None
    memory_percent: int | None = None
    page_faults: int | None = None


def read() -> Reading:
    from log.windows_pause import system_load

    return Reading(time.process_time(), **system_load())


def thread_lines(dump: str) -> list[str]:
    """Снимок faulthandler — по строке на поток: где он стоял. Ждущие своей очереди потоки пропущены."""
    threads: list[tuple[str, list[str], str]] = []
    for line in dump.splitlines():
        head = _THREAD_RE.match(line)
        if head:
            threads.append(((head[2] or "").strip() or head[1], [], ""))
            continue
        frame = _FRAME_RE.match(line)
        if frame and threads:
            name, places, top = threads[-1]
            if len(places) < _FRAMES_SHOWN:
                file = "/".join(frame[1].replace("\\", "/").split("/")[-2:])
                places.append(f"{file}:{frame[2]} {frame[3]}")
            threads[-1] = (name, places, top or frame[3].strip())
    lines = [f"  {name}: {' ← '.join(places)}" for name, places, top in threads if places and top not in _WAITING]
    more = len(lines) - _THREADS_SHOWN
    return lines[:_THREADS_SHOWN] + ([f"  … и ещё потоков: {more}"] if more > 0 else [])


def load_text(before: Reading, after: Reading) -> str:
    """Чем были заняты программа и компьютер между двумя замерами."""
    return ", ".join(_load(before, after)[0])


def _load(before: Reading, after: Reading) -> tuple[list[str], float, float | None, int | None]:
    used = max(0.0, after.process_cpu - before.process_cpu)
    facts, busy = [f"программа заняла процессор на {used:.1f} с"], None
    if None not in (before.system_total, after.system_total, before.system_idle, after.system_idle):
        total = after.system_total - before.system_total
        if total > 0:
            busy = max(0.0, min(100.0, 100.0 * (1.0 - (after.system_idle - before.system_idle) / total)))
            facts.append(f"процессор был занят на {busy:.0f} %")
    if after.memory_percent is not None:
        facts.append(f"память занята на {after.memory_percent} %")
    faults = None if None in (before.page_faults, after.page_faults) else max(0, after.page_faults - before.page_faults)
    if faults is not None:
        facts.append(f"обращений к страницам памяти {faults}")
    return facts, used, busy, faults


def verdict(gap: float, before: Reading, after: Reading, dump: str) -> str:
    """Нагрузка и наличие снимка различают причины лишь предположительно."""
    facts, used, busy, faults = _load(before, after)
    if dump.strip():
        why = "программа работала с высокой нагрузкой" if used >= gap * 0.5 else "программа в основном ждала"
    elif busy is not None and busy >= CPU_SHORT_PERCENT:
        why = "высокая загрузка процессора"
    elif faults is not None and faults >= PAGING_FAULTS:
        why = "много обращений к страницам памяти"
    elif gap >= SNAPSHOT_EXPECTED_S:
        why = "снимка потоков за это время нет"
    else:
        why = "причина не установлена"
    return f"{why} ({', '.join(facts)})"
