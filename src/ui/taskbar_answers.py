"""Для расчёта рамки окна используем последний ответ Проводника. Новый ответ запрашиваем в фоне."""

from __future__ import annotations

import threading
import time
from typing import Callable

from log.log import log

FRESH_S = 2.0
LONG_WAIT_S = 1.0


class TaskbarAnswers:
    """Обновляем рамку, если от Проводника пришла другая сторона скрытой панели."""

    def __init__(self, ask_hidden: Callable[[], bool], ask_edge: Callable[[int], int], redo_frame: Callable[[int], object],
                 no_edge: int) -> None:
        self._ask_hidden, self._ask_edge, self._redo_frame, self._no_edge = ask_hidden, ask_edge, redo_frame, no_edge
        self._known: tuple[bool, int] = (False, no_edge)
        self._window = 0
        self._asked_at = -FRESH_S
        self._wake = threading.Event()
        self._told = False

    def start(self) -> None:
        self._wake.set()
        threading.Thread(target=self._work, name="taskbar-answers", daemon=True).start()

    def hidden(self) -> bool:
        if time.monotonic() - self._asked_at >= FRESH_S:
            self._wake.set()
        return self._known[0]

    def edge(self, window) -> int:
        self.note_window(window)
        return self._known[1]

    def note_window(self, window) -> None:
        try:
            self._window = int(window or 0)
        except (TypeError, ValueError):
            pass

    def _work(self) -> None:
        while True:
            self._wake.wait()
            self._wake.clear()
            self._refresh()

    def _refresh(self) -> None:
        began = self._asked_at = time.monotonic()
        try:
            hidden = bool(self._ask_hidden())
            fresh = (hidden, self._ask_edge(self._window) if hidden else self._no_edge)
        except Exception as exc:
            log(f"Панель задач не сказала, скрывается ли она: {type(exc).__name__}: {exc}", "INFO")
            return
        waited, self._asked_at = time.monotonic() - began, time.monotonic()
        if waited >= LONG_WAIT_S and not self._told:
            self._told = True
            log(f"Проводник Windows ответил о панели задач через {waited:.1f} с, окно его не ждало", "INFO")
        changed, self._known = fresh != self._known, fresh
        if changed and self._window:
            self._redo_frame(self._window)


def _redo_frame(window: int) -> None:
    import ctypes
    from ctypes import wintypes


    import os

    # За время ожидания Windows могла отдать прежний дескриптор другой программе.
    owner = wintypes.DWORD()
    ctypes.windll.user32.GetWindowThreadProcessId(wintypes.HWND(window), ctypes.byref(owner))
    if owner.value != os.getpid():
        return
    ctypes.windll.user32.SetWindowPos(wintypes.HWND(window), None, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020 | 0x4000)


def answer_for_taskbar(win32_utils) -> TaskbarAnswers | None:
    """Если версия библиотеки другая, оставляем штатные методы."""
    taskbar = getattr(win32_utils, "Taskbar", None)
    ask_hidden, ask_edge = getattr(taskbar, "isAutoHide", None), getattr(taskbar, "getPosition", None)
    if not callable(ask_hidden) or not callable(ask_edge):
        return None
    known = getattr(ask_hidden, "__self__", None)
    if isinstance(known, TaskbarAnswers):
        return known
    answers = TaskbarAnswers(ask_hidden, ask_edge, _redo_frame, taskbar.NO_POSITION)
    taskbar.isAutoHide = staticmethod(answers.hidden)
    taskbar.getPosition = staticmethod(answers.edge)
    answers.start()
    return answers


__all__ = ["TaskbarAnswers", "answer_for_taskbar"]
