"""Голосовые звонки: доходит ли UDP до STUN-серверов.

Discord и Telegram звонят по UDP. STUN-сервер — самый простой способ узнать,
проходит ли UDP: отправляем короткий запрос и ждём любой ответ.

Раньше «ответ пришёл, но разобрать не удалось» записывалось как «заблокирован».
Даже необычный ответ от проверяемого узла подтверждает обмен по UDP.
Пакет от другого отправителя или к другому запросу исключается из оценки.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass

from diagnostics.verdict import Level
from utils.socket_cancel import SocketCancel

__all__ = ["VoiceReport", "VoiceServer", "check_voice", "summarize_voice"]

GROUP_TELEGRAM = "telegram"


@dataclass(frozen=True, slots=True)
class VoiceServer:
    name: str
    host: str
    answered: bool
    text: str
    # Проверка состоялась: сервер ответил или промолчал. False — до него не дошло
    # дело (не узнали адрес, ошибка самой проверки): это не говорит ничего о UDP.
    decided: bool = True
    # Чьи это звонки (``STUN_TARGETS[...]["group"]``): "telegram" или "general".
    group: str = "general"


@dataclass(frozen=True, slots=True)
class VoiceReport:
    level: Level
    headline: str
    servers: tuple[VoiceServer, ...]
    advice: tuple[str, ...] = ()


def _parse_target(value: str) -> tuple[str, int]:
    raw = str(value or "")
    if raw.upper().startswith("STUN:"):
        raw = raw[5:]
    host, _, port = raw.rpartition(":")
    try:
        return host, int(port)
    except ValueError:
        return raw, 3478


def _describe(result) -> tuple[bool, str, bool]:
    """(ответил ли, пояснение, состоялась ли проверка)."""
    status = str(getattr(getattr(result, "status", None), "value", getattr(result, "status", "")) or "").lower()
    code = str(getattr(result, "error_code", "") or "")
    if status == "ok":
        return True, "отвечает", True
    if code == "PARSE_ERR":
        return True, "отвечает (ответ необычный, но UDP проходит)", True
    if code == "TIMEOUT":
        return False, "не ответил за отведённое время", True
    if code == "DNS_ERR":
        return False, "не удалось узнать адрес сервера — проверить его не вышло", False
    if code == "RESET":
        return False, "сервер отклонил запрос (порт закрыт)", True
    if code == "CANCELLED":
        return False, "проверку сняли", False
    if code == "UNREACHABLE":
        # Нет маршрута (часто — нет IPv6 или сети вовсе): о закрытом UDP это ничего не говорит.
        return False, "до адреса сервера нет дороги — проверить его не вышло", False
    if code == "UNRELATED":
        return False, "пришёл ответ на другой запрос", False
    if code == "NOT_SENT":
        return False, "не хватило времени на проверку UDP", False
    return False, "не удалось выполнить проверку", False


def check_voice(
    submit: Callable[..., Future], wait: Callable[[Future], object], *, cancel: SocketCancel | None = None
) -> tuple[VoiceServer, ...]:
    """Опрашивает все STUN-серверы параллельно. ``submit``/``wait``/``cancel`` — от прогона."""
    from blockcheck.data_lists import STUN_TARGETS
    from blockcheck.stun_tester import test_stun

    planned = []
    for target in STUN_TARGETS:
        if cancel is not None and cancel.cancelled:
            break
        host, port = _parse_target(target["value"])
        planned.append((target["name"], host, target.get("group", "general"), submit(test_stun, host, port, cancel=cancel)))

    servers: list[VoiceServer] = []
    for name, host, group, future in planned:
        try:
            answered, text, decided = _describe(wait(future))
        except Exception:  # отдельный сервер не должен ронять отчёт
            answered, text, decided = False, "не удалось выполнить проверку", False
        servers.append(VoiceServer(name=name, host=host, answered=answered, text=text, decided=decided, group=group))
    return tuple(servers)


def summarize_voice(servers: tuple[VoiceServer, ...]) -> VoiceReport:
    """Молчание только серверов Telegram не переносим на остальные приложения."""
    if not servers:
        return VoiceReport(Level.UNKNOWN, "Голосовые серверы не проверялись", servers)
    # Судим только по серверам, проверка которых состоялась: «не узнали адрес» — не «UDP закрыт».
    decided = [item for item in servers if item.decided]
    if not decided:
        return VoiceReport(
            Level.UNKNOWN,
            "Не удалось проверить доступность голосовых серверов",
            servers,
            ("Повторите проверку. Если не удаётся узнать адреса серверов, проверьте настройки DNS.",),
        )
    telegram = [item for item in decided if item.group == GROUP_TELEGRAM]
    general = [item for item in decided if item not in telegram]
    general_ok = any(item.answered for item in general) if general else True
    telegram_ok = any(item.answered for item in telegram) if telegram else True
    strategy_advice = (
        "Нажмите «Подобрать стратегию для звонков» — нужный пункт «Голосовые звонки» выберется сам.",
    )
    if not general_ok:
        return VoiceReport(
            Level.FAIL,
            "Голосовые звонки могут не работать: проверочные серверы (STUN) не отвечают по UDP",
            servers,
            strategy_advice,
        )
    if not telegram_ok:
        return VoiceReport(
            Level.WARN,
            "Звонки в Telegram могут не работать: его проверочные серверы (STUN) не отвечают по UDP",
            servers,
            strategy_advice,
        )
    answered = sum(1 for item in servers if item.answered)
    # Ответ на один запрос — это «UDP доходит», а не «звонок пройдёт»: приложения режут и по содержимому пакетов.
    return VoiceReport(Level.OK, f"Проверочные серверы звонков отвечают по UDP ({answered} из {len(servers)})", servers)
