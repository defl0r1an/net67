"""Свежие адреса профиля hosts — у DNS-сервера самого профиля.

Профиль в «Редакторе hosts» — это ответы одного DNS-сервера (Comss DNS,
GeoHide и других): для сайтов, закрытых для России, сервер отдаёт адрес
своего посредника. Каталог hosts хранит эти ответы на день выпуска, а
серверы переводят имена на новые посредники без предупреждения (Comss
2026-11-01 перевёл 309 имён). Пока каталог не обновлён, профиль пишет в
hosts старые адреса, и сервис не открывается, хотя тот же DNS в системе
работает.

Поэтому программа спрашивает сервер профиля сама, с компьютера
пользователя — так ответ ещё и тот, что сервер даёт именно этой сети
(DNS-AI, например, подменяет адреса только домашним сетям России).
Спрашивает по DoH, а у GeoHide доступен также DNS поверх TLS. Обычный запрос
провайдер может перехватить. Адреса и шаблон DoH берутся из списка
серверов «Настройки DNS» (dns.dns_providers), второй копии здесь нет.

У Zapret DNS отдельный DoH: имя разрешается через эталонный DNS, чтобы
проверка переживала переезд сервера. У XBOX DNS профиль живёт на адресах каталога.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from typing import NamedTuple
from urllib.parse import urlsplit

__all__ = ["PROFILE_SERVERS", "ask_profile", "has_server"]

# Профиль каталога hosts → название сервера в списке «Настройки DNS».
PROFILE_SERVERS: dict[str, str] = {
    "comss_dns": "Comss DNS",
    "geohide": "GeoHide",
    "astracat": "AstraCat",
    "dns_ai": "DNS-AI",
}

TIMEOUT_S = 3.0
# Адрес имени DoH-сервера запоминается на столько: проверка спрашивает десятки имён подряд.
HOST_CACHE_S = 3600.0
_host_cache: dict[str, tuple[float, list[str]]] = {}
_host_lock = threading.Lock()
SERVER_KEPT_S = 60.0
HEAD_START_S = 0.15
_finding = {key: threading.Lock() for key in (*PROFILE_SERVERS, "zapret_dns")}


class _Endpoint(NamedTuple):
    address: str
    dot: bool = False


# Храним только узел и способ запроса, без ответов про сайты пользователя.
_found: dict[str, tuple[float, tuple, _Endpoint | None]] = {}


def _doh_host_addresses(tls_host: str) -> list[str]:
    """Адреса самого имени DoH (dns.dns-ai.ru и т. п.) по шифрованному DNS.

    Шифрованный сервис живёт не всегда там же, где обычный DNS из списка: у DNS-AI
    обычный DNS — 192.144.59.14, а DoH — 194.87.196.13 и 45.151.102.219 (2026-11-02).
    """
    now = time.monotonic()
    with _host_lock:
        cached = _host_cache.get(tls_host)
        if cached is not None and now - cached[0] < (HOST_CACHE_S if cached[1] else SERVER_KEPT_S):
            return list(cached[1])
    from utils.dns_reference import reference_ask
    from utils.dns_wire import TYPE_A
    from utils.socket_cancel import SocketCancel

    try:
        answer = reference_ask(SocketCancel(), timeout_s=TIMEOUT_S)(tls_host, TYPE_A)
        found = [str(item) for item in answer.values(TYPE_A)] if answer is not None else []
    except Exception:
        found = []
    with _host_lock:
        _host_cache[tls_host] = (now, found)
    return found


def has_server(profile_id: str) -> bool:
    return profile_id == "zapret_dns" or str(profile_id or "") in PROFILE_SERVERS


def _server(profile_id: str) -> tuple[list[str], str, int, str, tuple[str, ...]] | None:
    """Адреса IPv4, имя для TLS, порт, путь и запасные узлы DoT того же профиля."""
    if profile_id == "zapret_dns":
        return [], "dns.zapret.moe", 443, "/dns-query", ()

    from dns.dns_providers import iter_providers, provider_ipv4

    wanted = PROFILE_SERVERS.get(str(profile_id or ""))
    if not wanted:
        return None
    for _group, name, data in iter_providers():
        if name != wanted:
            continue
        template = urlsplit(str(data.get("doh") or ""))
        addresses = [str(item) for item in provider_ipv4(data) if str(item or "").strip()]
        if not template.hostname or not addresses:
            return None
        dot = tuple(data.get("spare_ipv4") or ()) if data.get("dot") == template.hostname else ()
        return addresses, template.hostname, template.port or 443, template.path or "/dns-query", dot
    return None


def _first_to_answer(question, listed, own_addresses):
    """У адреса из зашифрованного DNS есть фора. Молчащий узел не задерживает остальные."""
    pool = ThreadPoolExecutor(max_workers=min(6, len(listed) + 3), thread_name_prefix="hosts-profile")
    waiting = {}
    tried = set()

    def submit(addresses):
        for address in addresses:
            if address and address not in tried:
                tried.add(address)
                waiting[pool.submit(question, address)] = address

    try:
        # Поиск самого DoH может быть медленным. Запасной адрес тоже обязан пройти TLS с именем сервера.
        own = pool.submit(own_addresses)
        waiting[own] = ""
        deadline = time.monotonic() + HEAD_START_S
        while waiting or listed:
            remaining = deadline - time.monotonic()
            if listed and (remaining <= 0 or not waiting):
                submit(listed)
                listed = ()
            if not waiting:
                break
            done, _ = wait(waiting, timeout=remaining if listed else None, return_when=FIRST_COMPLETED)
            for future in done:
                address = waiting.pop(future)
                try:
                    result = future.result()
                except Exception:
                    continue
                if future is own:
                    submit(result or ())
                elif result is not None:
                    return address, result
        return "", None
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def ask_profile(
    profile_id: str, host: str, want_ipv6: bool = False, *, query=None, host_addresses=None
) -> list[str] | None:
    """None — ответа нет. Пустой список — сервер ответил, но адресов у имени нет."""
    from utils.dns_wire import RCODE_NXDOMAIN, RCODE_OK, TYPE_A, TYPE_AAAA, query_doh, query_dot

    server = _server(profile_id)
    if server is None:
        return None
    listed, tls_host, port, path, dot = server
    ask = query or query_doh
    resolve = host_addresses or _doh_host_addresses
    if query is not None:
        dot = ()
    key = (tuple(listed), tls_host, port, path, ask, resolve, dot, query_dot)
    refused = threading.Event()

    def question(endpoint: _Endpoint, rtype: int = TYPE_A):
        try:
            if endpoint.dot:
                answer = query_dot(endpoint.address, host, rtype, tls_host=tls_host, timeout_s=TIMEOUT_S)
            else:
                answer = ask(endpoint.address, host, rtype, tls_host=tls_host, port=port, path=path, timeout_s=TIMEOUT_S)
            if not answer.answered:
                return None
            # SERVFAIL, отказ и обрезанный пакет ничего не говорят об адресах имени.
            if getattr(answer, "truncated", False) or getattr(answer, "rcode", RCODE_OK) not in (RCODE_OK, RCODE_NXDOMAIN):
                refused.set()
                return None
            return answer
        except Exception:
            return None

    def choose(previous=None):
        # Только один поток ищет доступный узел. Следующие имена идут к нему параллельно.
        with _finding[profile_id]:
            cached = _found.get(profile_id)
            if (cached is not None and cached is not previous and cached[1] == key
                    and time.monotonic() - cached[0] < SERVER_KEPT_S):
                return cached, None
            address, result = _first_to_answer(lambda ip: question(_Endpoint(ip)), listed, lambda: resolve(tls_host))
            endpoint = _Endpoint(address) if address else None
            if not endpoint and dot:
                # Для hosts нельзя доверять открытому DNS. При отказе HTTPS
                # второй путь тоже проверяет сертификат имени выбранного профиля.
                address, result = _first_to_answer(lambda ip: question(_Endpoint(ip, True)), dot, lambda: ())
                if address:
                    endpoint = _Endpoint(address, True)
            entry = (time.monotonic(), key, endpoint)
            # Отказ для одного имени не делает весь профиль недоступным для других.
            if endpoint or not refused.is_set():
                _found[profile_id] = entry
            return entry, result

    entry, answer = choose()
    if not entry[2]:
        return None
    if answer is None:
        answer = question(entry[2])
        if answer is None:
            # Если сервер пропал в середине проверки, один поток повторно ищет запасной адрес.
            entry, answer = choose(previous=entry)
            if answer is None and entry[2]:
                answer = question(entry[2])
    if answer is None:
        return None
    values = list(answer.values(TYPE_A))
    if want_ipv6:
        extra = question(entry[2], TYPE_AAAA)
        if extra is None:
            extra = question(entry[2], TYPE_AAAA)
        if extra is not None:
            values.extend(extra.values(TYPE_AAAA))
        elif not values:
            return None
    return list(dict.fromkeys(str(value).strip().lower() for value in values))
