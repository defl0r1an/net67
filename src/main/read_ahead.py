"""Просить Windows прочитать подключённые модули net67 при холодном запуске."""

from __future__ import annotations

import os
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Iterable

_MB = 1 << 20
# Если памяти мало, загрузка всех библиотек разом вытеснит страницы работающих программ.
MIN_FREE_BYTES = 700 * _MB
POLL_S = 0.1
QUIET_S = 8.0
LONGEST_S = 90.0


@dataclass
class ReadAhead:
    """modules() отдаёт (адрес, размер) подключённых файлов программы, prefetch(адрес, размер) просит их прочитать."""

    modules: Callable[[], Iterable[tuple[int, int]]]
    prefetch: Callable[[int, int], bool]
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    files: int = 0
    total_bytes: int = 0
    spent_s: float = 0.0
    refused: int = 0
    _seen: set[int] = field(default_factory=set)

    def step(self) -> bool:
        """Просит прочитать всё, что подключилось с прошлого раза; True — такое было."""
        fresh = [(start, size) for start, size in self.modules() if start not in self._seen]
        for start, size in fresh:
            self._seen.add(start)
            began = self.clock()
            done = self.prefetch(start, size)
            self.spent_s += self.clock() - began
            if done:
                self.files += 1
                self.total_bytes += size
            else:
                self.refused += 1
        return bool(fresh)

    def run(self) -> None:
        began = last = self.clock()
        while self.clock() - last < QUIET_S and self.clock() - began < LONGEST_S:
            if self.step():
                last = self.clock()
            self.wait()

    def wait(self) -> None:
        self.sleep(POLL_S)


def is_own_file(name: str, folder: str, full_name: Callable[[str], str]) -> bool:
    """Windows называет одну папку то «_internal», то «_INTER~1»."""
    return (full_name(name) if "~" in name else name).lower().startswith(folder.lower())


def _windows_calls():
    """Обе функции для ReadAhead или None (Windows 7: чтения заранее нет)."""
    import ctypes
    from ctypes import wintypes

    class ModuleInfo(ctypes.Structure):
        _fields_ = [("base", ctypes.c_void_p), ("size", wintypes.DWORD), ("entry", ctypes.c_void_p)]

    class MemoryRange(ctypes.Structure):
        _fields_ = [("address", ctypes.c_void_p), ("size", ctypes.c_size_t)]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ask = getattr(kernel32, "PrefetchVirtualMemory", None)
    if ask is None:
        return None
    ask.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, wintypes.ULONG]
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    # Ограничиваем чтение собственным процессом и каталогом установленной программы.
    enum, name_of, info_of = kernel32.K32EnumProcessModules, kernel32.K32GetModuleFileNameExW, kernel32.K32GetModuleInformation
    enum.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    name_of.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.LPWSTR, wintypes.DWORD]
    info_of.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD]
    process = kernel32.GetCurrentProcess()

    def full_name(path: str) -> str:
        text = ctypes.create_unicode_buffer(1024)
        return text.value if 0 < kernel32.GetLongPathNameW(ctypes.c_wchar_p(path), text, len(text)) < len(text) else path

    folder = full_name(os.path.dirname(os.path.abspath(sys.executable))).lower().rstrip(os.sep) + os.sep
    handles, needed, name = (ctypes.c_void_p * 2048)(), wintypes.DWORD(), ctypes.create_unicode_buffer(1024)
    foreign: set[int] = set()
    known: dict[int, int] = {}
    counted = 0

    def modules() -> list[tuple[int, int]]:
        nonlocal counted
        if not enum(process, handles, ctypes.sizeof(handles), ctypes.byref(needed)) or needed.value == counted:
            return []  # ничего не подключилось: список не перебирается, и окну этот поток не мешает
        counted, unnamed = needed.value, False
        for handle in handles[: min(len(handles), needed.value // ctypes.sizeof(ctypes.c_void_p))]:
            if not handle or handle in known or handle in foreign:
                continue
            info = ModuleInfo()
            length = name_of(process, handle, name, len(name))
            if not 0 < length < len(name) or not info_of(process, handle, ctypes.byref(info), ctypes.sizeof(info)):
                unnamed = True
                continue  # файл как раз подключается: в следующий раз
            if is_own_file(name.value, folder, full_name):
                known[handle] = int(info.size)
            else:
                foreign.add(handle)
        if unnamed:
            counted = 0
        return list(known.items())

    def prefetch(start: int, size: int) -> bool:
        return bool(ask(process, 1, ctypes.byref(MemoryRange(start, size)), 0))

    return modules, prefetch


def _work() -> None:
    try:
        from utils.windows_working_set import available_physical_bytes

        free = available_physical_bytes()
        if free is None or free < MIN_FREE_BYTES:
            return
        calls = _windows_calls()
        if calls is None:
            return
        reader = ReadAhead(*calls)
        reader.run()
        if reader.files or reader.refused:
            from log.log import log

            log(
                f"Предварительное чтение библиотек. Windows приняла {reader.files} запросов "
                f"на {reader.total_bytes // _MB} МБ, отклонила {reader.refused}. "
                f"Время запросов {reader.spent_s:.2f} с.",
                "DEBUG",
            )
    except Exception:
        # Необязательная подготовка файлов не должна мешать штатному запуску.
        return


def start_read_ahead() -> None:
    from config.runtime_layout import is_packaged_runtime

    if sys.platform != "win32" or not is_packaged_runtime():
        return
    try:
        threading.Thread(target=_work, name="net67-read-ahead", daemon=True).start()
    except RuntimeError:
        pass
