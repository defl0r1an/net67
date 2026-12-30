"""После обрыва служебного сокета прокси не слышит даже команду остановки."""

from __future__ import annotations

__all__ = ["is_wakeup_lost", "revive_wakeup"]

_MESSAGE = "Error on reading from the event loop self pipe"
_AGAIN_SECONDS = 1.0


def is_wakeup_lost(context: dict) -> bool:
    return str(context.get("message") or "") == _MESSAGE and isinstance(context.get("exception"), OSError)


def revive_wakeup(loop) -> bool:
    """Завести связь заново. Вызывается из самого цикла; False: не вышло, следующая попытка через секунду."""
    if loop.is_closed() or not hasattr(loop, "_loop_self_reading"):
        return False
    try:
        if loop._ssock is not None:
            loop._close_self_pipe()
        loop._make_self_pipe()
    except OSError:
        loop.call_later(_AGAIN_SECONDS, revive_wakeup, loop)
        return False
    # сразу, а не через call_soon: если связь рвётся снова и снова, об этом придёт новая ошибка с паузой ниже
    loop.call_later(0, loop._loop_self_reading)
    return True
