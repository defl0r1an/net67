"""Не даёт завершившимся позже сетевым запросам обращаться к удалённому объекту Qt.

Проверка флага и отправка сигнала защищены одним замком, чтобы после close()
не осталось выполняющихся вызовов signal.emit.
"""

from __future__ import annotations

import threading
from collections.abc import Callable

__all__ = ["SignalGate"]


class SignalGate:
    def __init__(self, on_late: Callable[[], None] | None = None) -> None:
        # Повторный вход: получатель в том же потоке может сам что-то сообщить.
        self._lock = threading.RLock()
        self._open = True
        self._on_late = on_late

    def wrap(self, send: Callable[..., object]) -> Callable[..., None]:
        """Тот же вызов, но после ``close()`` он ничего не делает."""

        def through(*args) -> None:
            with self._lock:
                if self._open:
                    send(*args)
                    return
                on_late, self._on_late = self._on_late, None
            # О первом опоздавшем сообщаем один раз: по этой строке в журнале видно, что потоки пережили проверку.
            if on_late is not None:
                on_late()

        return through

    def close(self) -> None:
        with self._lock:
            self._open = False
