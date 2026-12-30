"""На Windows короткое ожидание GIL занимает ядро. Ускоряем только короткие участки сборки видимого окна."""

from __future__ import annotations

import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager


# Не меньше миллисекунды: меньшее Windows превращает в ноль, и ждущие потоки крутятся (см. выше).
GUI_GIL_SWITCH_INTERVAL_SEC = 0.001
# Только на время сборки страницы: окно берёт замок сразу.
RUSH_GIL_SWITCH_INTERVAL_SEC = 0.0005
RUSH_LIMIT_S = 0.25
# Значение Python по умолчанию: для окна, которого нет на экране.
BACKGROUND_GIL_SWITCH_INTERVAL_SEC = 0.005

_guard = threading.Lock()
_crowded = False
_precise = False  # точный таймер системы включён нами
_rush_depth = 0
_rush_over = False  # сборка затянулась: крутиться дальше вредно
_rush_number = 0  # которая по счёту: сборки идут одна за другой, и сторож не должен принять новую за прежнюю
# Поднят, пока идёт сборка страницы: по нему просыпается сторож, который её ограничивает.
rush_started = threading.Event()
# Поднят, пока окну нужен короткий интервал: по нему спит и просыпается ui.python_lock_crowd.
window_wants_priority = threading.Event()


def set_gui_gil_priority(enabled: bool) -> None:
    """Окно на экране: замок Python достаётся ему за миллисекунду, а не за 5–16."""
    with _guard:
        if enabled:
            window_wants_priority.set()
        else:
            window_wants_priority.clear()
        _apply()


def set_lock_crowded(crowded: bool) -> None:
    """У замка толпа потоков: пока она не разойдётся, интервал обычный и при видимом окне (ui.python_lock_crowd)."""
    global _crowded
    with _guard:
        _crowded = bool(crowded)
        _apply()


@contextmanager
def window_rush() -> Iterator[None]:
    """Поток окна собирает страницу: замок Python он берёт сразу, но не дольше RUSH_LIMIT_S подряд."""
    global _rush_depth, _rush_over, _rush_number
    with _guard:
        _rush_depth += 1
        if _rush_depth == 1:
            _rush_number += 1
        rush_started.set()
        _apply()
    try:
        yield
    finally:
        with _guard:
            _rush_depth -= 1
            if not _rush_depth:
                _rush_over = False
                rush_started.clear()
            _apply()


def rush_number() -> int:
    """Номер идущей сборки; 0 — сейчас ничего не собирается."""
    return _rush_number if _rush_depth else 0


def end_long_rush(number: int) -> None:
    """Зовёт сторож, когда сборка ``number`` идёт дольше RUSH_LIMIT_S."""
    global _rush_over
    with _guard:
        if _rush_depth and _rush_number == number:
            _rush_over = True
            _apply()


def _precise_clock(enabled: bool) -> bool:
    if sys.platform != "win32":
        return False
    import ctypes

    try:
        timer = ctypes.windll.winmm
        return (timer.timeBeginPeriod if enabled else timer.timeEndPeriod)(1) == 0
    except (AttributeError, OSError):
        return False


def _set_precise(enabled: bool) -> None:
    global _precise
    # Windows считает каждую успешную пару вызовов. Повторный показ не должен удерживать таймер в трее.
    if enabled != _precise and _precise_clock(enabled):
        _precise = enabled


def _apply() -> None:
    if not window_wants_priority.is_set() or _crowded:
        target = BACKGROUND_GIL_SWITCH_INTERVAL_SEC
    elif _rush_depth and not _rush_over:
        target = RUSH_GIL_SWITCH_INTERVAL_SEC
    else:
        target = GUI_GIL_SWITCH_INTERVAL_SEC
    try:
        if sys.getswitchinterval() != target:
            sys.setswitchinterval(target)
    except (AttributeError, ValueError):
        pass
    _set_precise(window_wants_priority.is_set())


__all__ = [
    "BACKGROUND_GIL_SWITCH_INTERVAL_SEC",
    "GUI_GIL_SWITCH_INTERVAL_SEC",
    "RUSH_GIL_SWITCH_INTERVAL_SEC",
    "RUSH_LIMIT_S",
    "end_long_rush",
    "rush_number",
    "rush_started",
    "set_gui_gil_priority",
    "set_lock_crowded",
    "window_rush",
    "window_wants_priority",
]
