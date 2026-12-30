"""Раз в минуту проверяем расход процессорного времени главного потока.
При устойчивой нагрузке в местном журнале остаётся до десяти самых частых
мест выполнения. Не чаще одного замера в полчаса.
"""

from __future__ import annotations

import collections
import os
import threading
import time

from log.live_stack import places_from, thread_places

LIMIT = 0.15          # доля одного ядра за минуту
CHECK_S = 60.0
MEASURE_S = 8.0
SAMPLE_HZ = 50
REPEAT_S = 30 * 60
TOP = 10
_lock = threading.Lock()
_sampler: threading.Thread | None = None
_IDLE_FUNCS = {"exec", "exec_", "_exec", "run_event_loop", "_run_app"}


def _main_thread_cpu(proc, native_id: int) -> float | None:
    try:
        for thread in proc.threads():
            if int(thread.id) == int(native_id):
                return float(thread.user_time) + float(thread.system_time)
    except Exception:
        return None
    return None


def _site(place) -> str:
    file_name, line, function = place
    return f"{os.path.basename(file_name)}:{function}:{line}"


def _key(frame) -> str:
    """Самая глубокая функция программы и две выше неё; пусто — главный поток в цикле событий Qt."""
    chain = places_from(frame, 3)
    return _key_from_chain(chain)


def _key_from_chain(chain) -> str:
    if not chain:
        return ""
    if chain[0][2] in _IDLE_FUNCS:
        return ""
    return " ← ".join(_site(f) for f in chain)


def sample_main_thread(
    seconds: float = MEASURE_S,
    hz: int = SAMPLE_HZ,
    *,
    frames=None,
    stopping: threading.Event | None = None,
) -> tuple[int, collections.Counter]:
    main_ident = threading.main_thread().ident
    counts: collections.Counter = collections.Counter()
    total = 0
    step = 1.0 / max(1, hz)
    end = time.monotonic() + seconds
    stop = stopping or threading.Event()
    while not stop.is_set() and time.monotonic() < end:
        # Не держим стек окна (и виджеты из локальных переменных) во время ожидания.
        # Чужие кадры могут удерживать QPainter до завершения фонового замера.
        key = _key_from_chain(thread_places(main_ident, 3)) if frames is None else _key(frames().get(main_ident))
        counts[key] += 1
        total += 1
        stop.wait(step)
    return total, counts


def report_text(share: float, state: str, total: int, counts: collections.Counter) -> str:
    busy = total - counts.get("", 0)
    lines = [f"[GUI CPU] главный поток занял {share * 100:.0f}% ядра за минуту (окно: {state}); где он был "
             f"({total} замеров): в коде программы {busy * 100 // max(1, total)}%, в цикле Qt (ожидание или "
             f"перерисовка без кода программы) {counts.get('', 0) * 100 // max(1, total)}%"]
    for key, n in counts.most_common(TOP + 1):
        if key:
            lines.append(f"  {n * 100 / max(1, total):5.1f}%  {key}")
    return "\n".join(lines[: TOP + 1])[:4096]


def _state() -> str:
    try:
        from core.runtime.presence import window_shown

        shown = window_shown()
        return "на экране" if shown else ("свёрнуто или в трее" if shown is False else "ещё не показывалось")
    except Exception:
        return "?"


def _loop(stopping: threading.Event) -> None:
    try:
        import psutil
    except Exception:
        return
    from log.log import log

    try:
        proc = psutil.Process()
    except (OSError, psutil.Error):
        return
    native_id = threading.main_thread().native_id
    last_cpu = _main_thread_cpu(proc, native_id)
    last_t = time.monotonic()
    last_report = -1e9
    while not stopping.wait(CHECK_S):
        if not threading.main_thread().is_alive():
            return
        cpu = _main_thread_cpu(proc, native_id)
        now = time.monotonic()
        if cpu is None or last_cpu is None:
            last_cpu, last_t = cpu, now
            continue
        share = (cpu - last_cpu) / max(1e-3, now - last_t)
        last_cpu, last_t = cpu, now
        if share < LIMIT or now - last_report < REPEAT_S:
            continue
        last_report = now
        try:
            total, counts = sample_main_thread(stopping=stopping)
            if stopping.is_set():
                return
            log(report_text(share, _state(), total, counts), "INFO")
        except Exception as exc:
            log(f"[GUI CPU] замер не удался: {exc}", "DEBUG")
        last_cpu, last_t = _main_thread_cpu(proc, native_id), time.monotonic()


def start_gui_cpu_sampler(*, stopping: threading.Event | None = None) -> bool:
    global _sampler
    if os.environ.get("NET67_GUI_CPU_SAMPLER", "1").strip().lower() in {"0", "false", "no", "off"}:
        return False
    stop = stopping or threading.Event()
    with _lock:
        if stop.is_set() or (_sampler is not None and _sampler.is_alive()):
            return False
        _sampler = threading.Thread(target=_loop, args=(stop,), name="gui-cpu-sampler", daemon=True)
        _sampler.start()
        return True
