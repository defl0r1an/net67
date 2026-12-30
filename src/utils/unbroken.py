"""При выходе дожидаемся уже начатой записи. Новую после запроса на выход не начинаем."""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager

CLOSE_TIMEOUT_S = 8.0

_changed = threading.Condition()
_running: list[str] = []
_closed = False


class ProgramCloses(RuntimeError):
    """Изменения запрещены, программа уже закрывается."""


@contextmanager
def unbroken(what: str):
    with _changed:
        if _closed:
            raise ProgramCloses(f"программа закрывается, {what} не началась")
        _running.append(what)
    try:
        yield
    finally:
        with _changed:
            _running.remove(what)
            _changed.notify_all()


def close(timeout_s: float = CLOSE_TIMEOUT_S) -> tuple[list[str], float]:
    """Запрещает новые записи и ограничивает ожидание уже начатых операций."""
    global _closed
    started = time.monotonic()
    with _changed:
        _closed = True
        _changed.wait_for(lambda: not _running, timeout=max(0.0, float(timeout_s)))
        return list(_running), time.monotonic() - started


__all__ = ["CLOSE_TIMEOUT_S", "ProgramCloses", "close", "unbroken"]
