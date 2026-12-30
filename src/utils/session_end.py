"""Windows при завершении сеанса закрывает и движок.
Обычная реакция на его падение в этот момент запустила бы его снова.
"""

from __future__ import annotations

import threading

_ending = threading.Event()

# код выхода процесса, который закрыла система или другая программа (DBG_TERMINATE_PROCESS)
TERMINATED_BY_SYSTEM = 0x40010004


def mark_ending() -> None:
    _ending.set()


def is_ending(wait_s: float = 0.0) -> bool:
    """wait_s — сколько подождать отметки: движок Windows закрывает раньше, чем сообщает программе о конце сеанса."""
    return _ending.wait(wait_s) if wait_s > 0 else _ending.is_set()


__all__ = ["TERMINATED_BY_SYSTEM", "is_ending", "mark_ending"]
