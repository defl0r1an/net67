"""Подписи событий winws2. В общий журнал попадают только показатели движка и смена состояния сети."""

from __future__ import annotations

import math

_NETWORK = {
    "line_down": "Задержки сразу в нескольких сетях. Движок приостановил учёт неудач",
    "line_up": "Линия снова отвечает",
    "portal": "Вместо разных сайтов открывается одна страница. Проверьте вход в сеть",
    "portal_over": "Общая переадресация сайтов прекратилась",
    "tunnel": "Обнаружен VPN. Соединения в туннеле исключены из обучения",
    "tunnel_over": "Движок больше не видит VPN-туннель",
}
_SITE = {
    "server": "Один сервер не отвечает, другие серверы этого сайта доступны",
    "addr_fallback": "Завершён поиск другого адреса сайта",
    "dns_stub": "На месте сайта обнаружена страница-заглушка",
    "dns_forged": "Обнаружены противоречивые ответы DNS",
    "srv_refuses": "Сервер отклонил соединение",
    "browser_refuses": "Приложение отклонило соединение",
    "refused": "Соединение отклонено",
    "rest": "Адрес не ответил ни на одну стратегию. Подбор приостановлен",
    "rest_over": "Адрес ответил без обхода",
    "part": "Для части сайта начат отдельный подбор",
    "hung": "Передача данных приостановилась",
    "resumed": "Передача данных возобновилась",
    "direct_over": "Передача в обход движка завершена",
    "direct_slow": "Windows задержала применение правила прямой передачи",
    "direct_off": "Windows не приняла правило прямой передачи",
    "storm": "Много соединений с одним адресом",
    "peers": "Обнаружен обмен данными с несколькими узлами",
    "torrent": "Обнаружен обмен данными по BitTorrent",
}
_SAID = {
    "held": "Сервер получил запрос и задержал ответ",
    "lost": "Сервер отправил ответ, но он не дошёл",
    "unheard": "До сервера дошёл не весь запрос",
}
_UNJUDGED = {
    "unused": "Соединение открыто без запроса",
    "gave_up": "Приложение закрыло соединение до ответа",
    "left": "Приложение закрыло соединение до конца ответа",
    "short": "Недостаточно данных для оценки ответа",
    "tunnel": "Соединение оборвалось при смене VPN",
    "refused": "Сервер отказал ещё до запроса",
    "server_held": "Сервер задержал ответ",
}
_TECHNICAL = frozenset({"lag", "load", "ask_slow"})


def _number(event: dict, key: str) -> int | None:
    value = event.get(key)
    if type(value) in (float, int) and 0 <= value <= 2**53 and math.isfinite(value):
        return int(value)
    return None


def _with_ms(text: str, value: int | None) -> str:
    return f"{text} · {value} мс" if value is not None else text


def _delay(event: dict) -> str:
    wait = _number(event, "ms")
    if event.get("copy") in (True, 1):
        # При приёме копий пакетов задержку видит анализатор, сами данные уже переданы.
        return _with_ms("Задержка копий пакетов для анализа", wait)
    parts = [_with_ms("Ожидание обработки пакетов", wait)]
    for key, label in (
        ("before", "предыдущие пакеты"), ("names", "поиск программы"),
        ("send", "отправка"), ("files", "проверка списков"), ("net", "запрос об адаптерах"),
    ):
        duration = _number(event, key)
        if duration:
            parts.append(f"{label} {duration} мс")
    return " · ".join(parts)


def describe(event: dict) -> str | None:
    kind = event.get("ev")
    if not isinstance(kind, str):
        return None
    if kind in _NETWORK:
        seconds = _number(event, "sec")
        return _NETWORK[kind] + (f" · {seconds} с" if seconds and kind.endswith(("_over", "_up")) else "")
    if kind == "late":
        parts = [_with_ms("Ответ получен с опозданием, неудача снята", _number(event, "dur"))]
        if reason := _SAID.get(str(event.get("said"))):
            parts.append(reason)
        return " · ".join(parts)
    if kind == "unjudged":
        return _UNJUDGED.get(str(event.get("why")), "Недостаточно данных для оценки стратегии")
    if kind == "direct":
        what = "Входящие пакеты идут напрямую" if event.get("half") else "Передача идёт напрямую"
        return what + (f" · через {delay} мс" if (delay := _number(event, "after")) is not None else "")
    if kind == "direct_no":
        reason = " · занято ядро сетевой карты" if event.get("why") == "busy" else ""
        return "Передача осталась в движке" + reason
    if kind == "lag":
        return _delay(event)
    if kind == "ask_slow":
        return _with_ms("Windows задержала определение программы", _number(event, "ms"))
    if kind == "load":
        parts = ["Нагрузка снизилась" if event.get("over") else "Нагрузка на движок"]
        for key, unit in (("mbit", "Мбит/с"), ("packets", "пак./с"), ("ms", "мс ожидания")):
            if (value := _number(event, key)) is not None:
                parts.append(f"{value} {unit}")
        if errors := _number(event, "errors"):
            parts.append(f"ошибок отправки {errors}")
        return " · ".join(parts)
    return _SITE.get(kind)


class EngineNotices:
    """События нагрузки повторяются часто. Их не нужно дублировать на каждой строке в общем журнале."""

    def __init__(self) -> None:
        self._last: dict[str, float] = {}

    def take(self, event: dict, now: float) -> str | None:
        kind = event.get("ev")
        if not isinstance(kind, str) or (kind not in _NETWORK and kind not in _TECHNICAL):
            return None
        if kind in _TECHNICAL and not event.get("over"):
            if now - self._last.get(kind, -60.0) < 30:
                return None
            self._last[kind] = now
        return describe(event)
