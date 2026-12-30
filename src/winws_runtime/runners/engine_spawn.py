"""Запуск и проверка могут совпасть по времени с заменой файла движка."""

from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Callable
from typing import TypeVar

from log.log import log

# ERROR_ACCESS_DENIED, ERROR_SHARING_VIOLATION
_REFUSED = frozenset({5, 32})
RETRY_PAUSES_S = (0.3, 1.0)
_T = TypeVar("_T")


def spawn_engine(cmd: list[str], **options) -> subprocess.Popen:
    return _patiently(cmd[0], lambda: subprocess.Popen(cmd, **options))


def run_engine_check(cmd: list[str], **options) -> subprocess.CompletedProcess:
    return _patiently(cmd[0], lambda: subprocess.run(cmd, **options))


def _patiently(exe: str, start: Callable[[], _T]) -> _T:
    name = os.path.basename(exe)
    refusals = 0
    while True:
        try:
            result = start()
        except OSError as exc:
            code = getattr(exc, "winerror", None)
            if code not in _REFUSED or refusals >= len(RETRY_PAUSES_S):
                raise
            log(f"Windows не дала запустить {name} (код {code}: {exc.strerror}), "
                f"пробуем ещё раз через {RETRY_PAUSES_S[refusals]} с", "INFO")
            time.sleep(RETRY_PAUSES_S[refusals])
            refusals += 1
            continue
        if refusals:
            log(f"Windows дала запустить {name} с попытки {refusals + 1}", "INFO")
        return result


__all__ = ["RETRY_PAUSES_S", "run_engine_check", "spawn_engine"]
