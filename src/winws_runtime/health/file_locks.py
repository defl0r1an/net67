"""Какая программа держит файл движка при ошибке совместного доступа Windows."""

from __future__ import annotations

import ctypes
from ctypes import wintypes


def lock_holders(path: str) -> list[str]:
    class _UniqueProcess(ctypes.Structure):
        _fields_ = [("dwProcessId", wintypes.DWORD), ("ProcessStartTime", wintypes.FILETIME)]

    class _ProcessInfo(ctypes.Structure):
        _fields_ = [
            ("Process", _UniqueProcess),
            ("strAppName", wintypes.WCHAR * 256),
            ("strServiceShortName", wintypes.WCHAR * 64),
            ("ApplicationType", ctypes.c_int),
            ("AppStatus", wintypes.ULONG),
            ("TSSessionId", wintypes.DWORD),
            ("bRestartable", wintypes.BOOL),
        ]

    manager = ctypes.WinDLL("rstrtmgr.dll", winmode=0x800)
    session = wintypes.DWORD(0)
    session_key = ctypes.create_unicode_buffer(33)
    if manager.RmStartSession(ctypes.byref(session), 0, session_key) != 0:
        return []
    try:
        files = (wintypes.LPCWSTR * 1)(str(path))
        if manager.RmRegisterResources(session, 1, files, 0, None, 0, None) != 0:
            return []
        needed = wintypes.UINT(0)
        count = wintypes.UINT(16)
        info = (_ProcessInfo * 16)()
        reasons = wintypes.DWORD(0)
        result = manager.RmGetList(
            session, ctypes.byref(needed), ctypes.byref(count), info, ctypes.byref(reasons)
        )
        if result == 234 and 16 < needed.value <= 256:
            count.value = needed.value
            info = (_ProcessInfo * count.value)()
            result = manager.RmGetList(
                session, ctypes.byref(needed), ctypes.byref(count), info, ctypes.byref(reasons)
            )
        if result:
            return []
        names = []
        for item in info[:count.value]:
            name = str(item.strAppName or item.strServiceShortName or "").strip()
            if name and name not in names and name.lower().removesuffix(".exe") not in {"winws", "winws2"}:
                names.append(name)
        return names
    finally:
        manager.RmEndSession(session)
