"""Показания Windows помогают отличить спящий компьютер от зависания окна.

Библиотеки и описания структур готовим один раз, иначе каждый такт наблюдателя
сам нагружает загрузчик. Приватные WinDLL не меняют типы аргументов у других
пользователей тех же функций.
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from functools import cache


class _Memory(ctypes.Structure):
    _fields_ = [("length", wintypes.DWORD), ("load", wintypes.DWORD), ("rest", ctypes.c_ulonglong * 7)]


@cache
def _kernel():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetTickCount64.restype = ctypes.c_ulonglong
    return kernel


def slept_seconds() -> float | None:
    """Разница часов с учётом сна и без него, если доступна."""
    if sys.platform != "win32":
        return None
    try:
        kernel = _kernel()
        awake = ctypes.c_ulonglong()
        if not kernel.QueryUnbiasedInterruptTime(ctypes.byref(awake)):
            return None
        return max(0.0, kernel.GetTickCount64() / 1000.0 - awake.value / 1e7)
    except (AttributeError, OSError):
        return None


def system_load() -> dict:
    if sys.platform != "win32":
        return {}
    try:
        from utils.windows_working_set import process_page_faults

        system = _kernel()
        idle, kernel, user = ctypes.c_ulonglong(), ctypes.c_ulonglong(), ctypes.c_ulonglong()
        if not system.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            return {}
        memory = _Memory(length=ctypes.sizeof(_Memory))
        # Счётчик времени ядра у Windows включает и время простоя.
        return {
            "system_idle": idle.value / 1e7,
            "system_total": (kernel.value + user.value) / 1e7,
            "memory_percent": int(memory.load) if system.GlobalMemoryStatusEx(ctypes.byref(memory)) else None,
            "page_faults": process_page_faults(),
        }
    except (AttributeError, OSError):
        return {}


_TRY_ONLY = 0x2
_ACQUIRED = 1


@cache
def _loader():
    ntdll = ctypes.WinDLL("ntdll")
    lock, unlock = ntdll.LdrLockLoaderLock, ntdll.LdrUnlockLoaderLock
    lock.argtypes = [ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_size_t)]
    lock.restype = ctypes.c_long
    unlock.argtypes = [ctypes.c_ulong, ctypes.c_size_t]
    unlock.restype = ctypes.c_long
    return lock, unlock


def loader_is_free() -> bool:
    """Только проба без ожидания. При недоступной функции работает обычный таймер."""
    if sys.platform != "win32":
        return True
    try:
        lock, unlock = _loader()
        state, cookie = ctypes.c_ulong(), ctypes.c_size_t()
        if lock(_TRY_ONLY, ctypes.byref(state), ctypes.byref(cookie)) != 0:
            return True
        if state.value != _ACQUIRED:
            return False
        unlock(0, cookie)
        return True
    except (AttributeError, OSError):
        return True
