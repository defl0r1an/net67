# single_instance.py
#
# Single-instance подсистема: именованный мьютекс определяет повторный запуск,
# именованное auto-reset событие доставляет команду «показать окно» уже
# запущенному экземпляру. Событие создаётся сразу после захвата мьютекса —
# до инициализации Qt, поэтому сигнал второго экземпляра не теряется, даже
# если первый ещё грузится (auto-reset событие остаётся сигнальным, пока его
# не потребит ожидание).

from __future__ import annotations

import ctypes
import threading
from functools import lru_cache
from typing import Callable

ERROR_ALREADY_EXISTS = 183
ERROR_ACCESS_DENIED = 5
EVENT_MODIFY_STATE = 0x0002
WAIT_OBJECT_0 = 0
_INFINITE = 0xFFFFFFFF

SHOW_EVENT_NAME = "net67_ShowWindowEvent"

_show_event_handle: int | None = None


@lru_cache(maxsize=1)
def _kernel32():
    from ctypes import wintypes as w

    # Код ошибки нужен сразу после CreateMutexW. Общая windll может потерять
    # его при поиске следующей функции и обрезать 64-битный дескриптор.
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [w.LPVOID, w.BOOL, w.LPCWSTR]
    kernel32.CreateEventW.argtypes = [w.LPVOID, w.BOOL, w.BOOL, w.LPCWSTR]
    for fn in (kernel32.OpenMutexW, kernel32.OpenEventW):
        fn.argtypes = [w.DWORD, w.BOOL, w.LPCWSTR]
    for fn in (kernel32.CreateMutexW, kernel32.OpenMutexW, kernel32.CreateEventW, kernel32.OpenEventW):
        fn.restype = w.HANDLE
    kernel32.GetCurrentProcessId.restype = w.DWORD
    kernel32.ProcessIdToSessionId.argtypes = [w.DWORD, ctypes.POINTER(w.DWORD)]
    kernel32.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
    kernel32.WaitForSingleObject.restype = w.DWORD
    kernel32.SetEvent.argtypes = [w.HANDLE]
    kernel32.CloseHandle.argtypes = [w.HANDLE]
    return kernel32


def _mutex_names(name: str, kernel32) -> tuple[str, ...]:
    if name.startswith(("Global\\", "Local\\")):
        return (name,)
    # Движок и драйвер общие для всех сеансов Windows. Имя без префикса
    # оставляем для старых версий. В сеансе служб оно уже глобальное.
    from ctypes import wintypes

    session = wintypes.DWORD()
    known = kernel32.ProcessIdToSessionId(kernel32.GetCurrentProcessId(), ctypes.byref(session))
    global_name = "Global\\" + name
    return (global_name,) if known and session.value == 0 else (global_name, name)


def create_mutex(name: str) -> tuple[tuple[int, ...], bool]:
    kernel32 = _kernel32()
    handles = []
    try:
        for full_name in _mutex_names(name, kernel32):
            ctypes.set_last_error(0)
            handle = kernel32.CreateMutexW(None, False, full_name)
            error = ctypes.get_last_error()
            if handle:
                handles.append(handle)
            # Не удерживаем чужую копию во время ожидания перезапуска.
            if (handle and error == ERROR_ALREADY_EXISTS) or (not handle and error == ERROR_ACCESS_DENIED):
                release_mutex(handles)
                return (), True
        return tuple(handles), False
    except Exception:
        release_mutex(handles)
        raise


#: Мьютекс, который держит установщик net67 всё время работы
#: (SetupMutex в installer/net67.iss). Global\ — для другого сеанса.
SETUP_MUTEX_NAMES = ("net67SetupRunning", "Global\\net67SetupRunning")

#: Аргумент, с которым установщик сам открывает net67 после обновления.
AFTER_UPDATE_ARG = "--after-update"

_SYNCHRONIZE = 0x00100000


def setup_is_running(names=SETUP_MUTEX_NAMES) -> bool:
    """Идёт ли сейчас установка net67 (держит ли кто-то мьютекс установщика)."""
    kernel32 = _kernel32()
    for name in names:
        handle = kernel32.OpenMutexW(_SYNCHRONIZE, False, name)
        if handle:
            kernel32.CloseHandle(handle)
            return True
    return False


def wait_for_setup_to_finish(*, timeout_s: float = 90.0, poll_s: float = 0.25, is_running=setup_is_running) -> bool:
    """Ждёт, пока установщик закончит. True — закончил, False — не дождались."""
    import time

    deadline = time.monotonic() + max(0.0, float(timeout_s))
    while is_running():
        if time.monotonic() >= deadline:
            return False
        time.sleep(poll_s)
    return True


def release_mutex(handles):
    # При создании мы не запрашиваем владение, достаточно закрыть дескрипторы.
    if handles:
        for handle in reversed(handles):
            _kernel32().CloseHandle(handle)


def create_show_event(name: str = SHOW_EVENT_NAME) -> int | None:
    """Создаёт auto-reset событие «показать окно» для этого экземпляра.

    Хэндл живёт до конца процесса и закрывается ОС при выходе: явный
    CloseHandle при живом WaitForSingleObject в потоке-наблюдателе даёт
    undefined behavior, а поток-наблюдатель — daemon и умирает с процессом.
    """
    global _show_event_handle
    if _show_event_handle:
        return _show_event_handle
    handle = _kernel32().CreateEventW(None, False, False, name)
    _show_event_handle = int(handle) if handle else None
    return _show_event_handle


def signal_show_event(name: str = SHOW_EVENT_NAME) -> bool:
    """Сигналит событие уже запущенного экземпляра.

    False — событие не существует (первый экземпляр — старая версия без
    события) или SetEvent не прошёл.
    """
    kernel32 = _kernel32()
    handle = kernel32.OpenEventW(EVENT_MODIFY_STATE, False, name)
    if not handle:
        return False
    try:
        return bool(kernel32.SetEvent(handle))
    finally:
        kernel32.CloseHandle(handle)


def start_show_event_watcher(
    callback: Callable[[], None],
    *,
    wait_fn: Callable[[], int] | None = None,
) -> threading.Thread | None:
    """Запускает daemon-поток, вызывающий callback() на каждый сигнал события.

    Поток крутится, пока ожидание возвращает WAIT_OBJECT_0; любой другой
    результат завершает цикл. wait_fn — тестовый шов вместо
    WaitForSingleObject.
    """
    if wait_fn is None:
        handle = _show_event_handle
        if not handle:
            return None
        kernel32 = _kernel32()

        def wait_fn() -> int:
            return kernel32.WaitForSingleObject(handle, _INFINITE)

    def _watch() -> None:
        while wait_fn() == WAIT_OBJECT_0:
            callback()

    thread = threading.Thread(target=_watch, daemon=True, name="show-event-watcher")
    thread.start()
    return thread
