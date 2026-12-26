"""Итоги сетевых проверок звонков по событиям работающего winws2.

Голосовые пакеты и служебное соединение Discord могут оборваться независимо.
Обычный ответ HTTPS или STUN не подтверждает, что хоть один из этих каналов
продолжал работать во время разговора. Из журнала берём только явные оценки
движка. В краткий текст не попадают имена узлов, адреса и названия программ.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

__all__ = ["format_call_event", "summarize_calls"]

_CHAT = "Служебный канал"
_VOICE = "Голосовой сервер"

# Событие закрытия может нести прежнее поле why. Оценивать его как обрыв нельзя.
_RESULTS = {
    ("success", "chat_ok"): (_CHAT, "отвечал и через 30 с"),
    ("fail", "chat_cut"): (_CHAT, "перестал отвечать в начале звонка"),
    ("fail", "chat_late"): (_CHAT, "перестал отвечать во время разговора"),
    ("success", "voice_ok"): (_VOICE, "продолжал отвечать"),
    ("fail", "voice_cut"): (_VOICE, "ответил только на первые пакеты"),
    ("fail", "voice_lost"): (_VOICE, "перестал отвечать на пинги во время разговора"),
    ("fail", "udp_stalled_late"): (_VOICE, "перестал отвечать во время разговора"),
}


def _result(event: Mapping) -> tuple[str, str] | None:
    if not isinstance(event, Mapping):
        return None
    kind, why = event.get("ev"), event.get("why")
    if kind == "chat_end":
        return _CHAT, "закрыт без оценки"
    if not isinstance(kind, str) or not isinstance(why, str):
        return None
    if why == "udp_stalled_late" and event.get("pool") != "discord":
        return None
    return _RESULTS.get((kind, why))


def _number(event: Mapping, key: str) -> int | None:
    # Журнал может кончиться неполной записью. Пропущенную величину нельзя
    # выдавать за измеренный ноль, особенно при отсутствии ответа на пинг.
    value = event.get(key)
    if type(value) in (int, float) and 0 <= value <= 0xFFFFFFFF:
        return int(value)
    return None


def _seconds(ms: int) -> str:
    return "<1 с" if 0 < ms < 1000 else f"{ms / 1000:.0f} с"


def _closed(event: Mapping) -> str:
    who = {
        "client": "Приложение закрыло служебный канал",
        "server": "Сервер закрыл служебный канал",
        "reset": "Служебное соединение сброшено",
    }.get(str(event.get("by")), "Служебный канал закрыт")
    duration = _number(event, "dur")
    wait = _number(event, "wait")
    resent = _number(event, "resent")
    if duration is not None:
        who += f" через {_seconds(duration)}"
    if wait and wait >= 1000:
        who += f". Ожидание ответа {_seconds(wait)}"
        if resent:
            who += f", повторов {resent}"
    return f"{who}. Недостаточно данных для оценки стратегии"


def format_call_event(event: Mapping) -> str | None:
    """Строка для журнала, только если движок наблюдал канал звонка."""
    result = _result(event)
    if result is None:
        return None
    channel, verdict = result
    if event.get("ev") == "chat_end":
        return f"Discord · {_closed(event)}"
    parts = ["Discord", f"{channel} {verdict}"]
    if channel == _VOICE:
        sent, received, ping = (_number(event, key) for key in ("pings", "pongs", "ping"))
        if sent and received is not None and received <= sent:
            if received and ping is not None:
                parts.append(f"пинг {ping} мс")
            parts.append(f"ответов {received} из {sent}")
        silent = _number(event, "silent")
        if silent and event.get("ev") == "fail":
            parts.append(f"без ответа {_seconds(silent)}")
    return " · ".join(parts)


def summarize_calls(events: Iterable[Mapping]) -> str | None:
    """Последнее наблюдение по каждому каналу в порядке записи событий."""
    last = {}
    for event in events:
        result = _result(event)
        if result is not None:
            channel, verdict = result
            last[channel] = verdict
    if not last:
        return None
    channels = [f"{channel} {last[channel]}" for channel in (_CHAT, _VOICE) if channel in last]
    return "Discord · " + " · ".join(channels)
