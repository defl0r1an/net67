"""Проверка DNS-профилей сервиса: через какой из них сайт открывается на деле.

У сервиса в каталоге до семи профилей, и какой из них рабочий именно у
этого человека, по каталогу не понять: замер 30.09.2026 шёл из двух
сетей, а у третьей картина своя. Человек перебирал значки вслепую.

Проверка та же, что в том замере. Для пары «адрес профиля — домен
сервиса»: соединение с адресом, TLS с именем домена и настоящей
проверкой сертификата, запрос страницы и поиск слов «недоступно в вашей
стране» в ответе. В hosts при этом ничего не пишется: адрес берётся
напрямую, поэтому проверить можно и не выбранный профиль.

Модуль без Qt и без каталога: сеть и строки каталога приходят снаружи,
чтобы ранжирование проверялось без сети.
"""

from __future__ import annotations

import math
import socket
import ssl
import statistics
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass

#: Сколько доменов сервиса проверяется через каждый профиль.
#:
#: Всё подряд проверять нельзя: у ChatGPT в каталоге 445 пар «адрес —
#: домен», у JetBrains больше тысячи. Шесть главных доменов дают ответ
#: за секунды, а профили сравниваются честно — на одних и тех же доменах.
SAMPLE_DOMAINS = 6

#: Сервис с таким числом доменов и меньше проверяется целиком.
#:
#: В hosts пишутся все домены сервиса, а проверялись шесть самых коротких:
#: у Claude из двадцати не попадали ни консоль, ни вход, и профиль с
#: молнией мог не открыть то, ради чего человек пришёл. Двадцать доменов
#: через семь профилей — меньше полуминуты.
FULL_CHECK_MAX_DOMAINS = 20

#: Сколько доменов у большого сервиса (ChatGPT — 445 пар, JetBrains —
#: больше тысячи): главные и домены входа и API, без которых сайт
#: открывается, а войти или работать в нём нельзя.
LARGE_SAMPLE_DOMAINS = 14

#: Первое имя домена, по которому видно вход и API.
_KEY_LABELS = frozenset(
    {"api", "auth", "login", "accounts", "account", "oauth", "sso", "id", "signin", "app", "chat", "web", "www"}
)

CONNECT_TIMEOUT = 4.0
IO_TIMEOUT = 5.0
#: После первых байт ответа ждём продолжение недолго: сервер, который не
#: закрыл соединение сам, иначе держал бы проверку до таймаута.
READ_TAIL_TIMEOUT = 1.2
READ_LIMIT = 65536
MAX_WORKERS = 24
#: Не больше стольких соединений на один адрес сразу: это чужой сервер.
#:
#: У прокси профиля на один адрес приходятся все проверяемые домены
#: сервиса. С четырьмя за раз 14 доменов шли в четыре захода, и проверка
#: Claude тянулась 25 с; с шестью — 20 с (замер 04.10.2026).
PER_IP_PARALLEL = 6

VERDICT_OK = "ok"
VERDICT_REGION = "region"
VERDICT_DEAD = "dead"
VERDICT_RESET = "reset"
VERDICT_BADCERT = "badcert"
VERDICT_NOHTTP = "nohttp"
#: Сервер доступен по HTTPS, но ответ не подтверждает открытие страницы.
VERDICT_DENIED = "denied"

#: Коды, которыми сайт отказывает этому соединению.
DENIED_STATUSES = frozenset({403, 421, 429, 451})

#: Признаки проверки Cloudflare «Just a moment». Она тоже приходит с кодом 403,
#: но браузер проходит её сам: через живых посредников chatgpt.com и claude.ai
#: отвечают именно так. Это не отказ.
CHALLENGE_MARKERS = (
    "cf-mitigated: challenge",
    "challenge-platform",
    "just a moment",
)

#: Слова, которыми сервис сам сообщает, что закрыт для страны. Адрес при
#: этом отвечает и сертификат настоящий — но профиль задачу не решает.
REGION_MARKERS = (
    "unsupported_country",
    "unsupported_region",
    "not available in your country",
    "isn't available in your country",
    "not available in your region",
    "is not available in your region",
    "unavailable in your region",
    "not supported in your region",
    "not available in your location",
    "app-unavailable-in-region",
    "unavailable_region",
    "restricted in your region",
    "access denied from your location",
    "sanctioned",
    "your country is not supported",
    "country, region, or territory not supported",
)

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/140.0 Safari/537.36"
)


@dataclass(frozen=True, slots=True)
class ProfileProbe:
    """Итог одного профиля: сколько доменов открылось и как быстро."""

    profile_id: str
    ok: int
    total: int
    latency_ms: int | None
    #: Почему не открылось (самая частая причина); пусто, если открылось всё.
    reason: str = ""
    #: Открылся ли главный сайт сервиса; None — главный сайт в каталоге не указан.
    main_ok: bool | None = None

    @property
    def works(self) -> bool:
        # Главный сайт обязателен. У Gemini через XBOX DNS открывались 8 доменов
        # из 14 — те, где в каталоге стоят настоящие адреса Google, а не прокси:
        # они открываются и без обхода страны, а сам gemini.google.com молчал.
        if self.main_ok is False:
            return False
        # Половины хватает: среди доменов каталога попадаются служебные,
        # которые и у рабочего профиля отвечают через раз.
        return self.ok > 0 and self.ok * 2 >= self.total


@dataclass(frozen=True, slots=True)
class ServiceProbe:
    """Итог проверки сервиса: профили в порядке каталога и лучший из них."""

    service: str
    profiles: tuple[ProfileProbe, ...]
    best: str | None
    domains: tuple[str, ...] = ()
    #: Сколько всего доменов у сервиса в каталоге: проверено len(domains) из стольких.
    domain_total: int = 0

    @property
    def checked_all(self) -> bool:
        return len(self.domains) >= self.domain_total

    def result_for(self, profile_id: str) -> ProfileProbe | None:
        for item in self.profiles:
            if item.profile_id == profile_id:
                return item
        return None


def pick_sample_domains(domains: Iterable[str], limit: int = SAMPLE_DOMAINS) -> list[str]:
    """Главные домены сервиса — те, что короче: x.ai раньше accounts.x.ai."""
    unique = list(dict.fromkeys(str(domain or "").strip().lower() for domain in domains))
    unique = [domain for domain in unique if domain]
    unique.sort(key=lambda domain: (domain.count("."), len(domain), domain))
    return unique[: max(1, int(limit))]


def pick_probe_domains(domains: Iterable[str], main: Iterable[str] = ()) -> list[str]:
    """Какие домены сервиса проверять: все у небольшого, у большого — выборку.

    Главные сайты из каталога (``main``) идут первыми всегда. Дальше выборка —
    самые короткие домены, за ними домены входа и API (api., auth., login.,
    accounts.…), остаток добирается короткими. Одних коротких мало: у Gemini
    labs.google и opal.google короче gemini.google.com, и он в выборку не попадал.
    """
    ordered = pick_sample_domains(domains, limit=1_000_000)
    present = set(ordered)
    first = [domain for domain in dict.fromkeys(str(d or "").strip().lower() for d in main) if domain in present]
    if len(ordered) <= FULL_CHECK_MAX_DOMAINS:
        return first + [domain for domain in ordered if domain not in first]
    others = [domain for domain in ordered if domain not in first]
    short = others[:SAMPLE_DOMAINS]
    key = [domain for domain in others[SAMPLE_DOMAINS:] if domain.split(".", 1)[0] in _KEY_LABELS]
    rest = [domain for domain in others[SAMPLE_DOMAINS:] if domain not in key]
    return (first + short + key + rest)[: max(LARGE_SAMPLE_DOMAINS, len(first))]


def reach_ip(ip: str, *, timeout: float = CONNECT_TIMEOUT) -> bool:
    """Один потерянный запрос к общему IP не должен отключать проверку всех имён профиля."""
    for limit in (timeout, min(timeout, 1.0)):
        try:
            with socket.create_connection((ip, 443), timeout=limit):
                return True
        except TimeoutError:
            continue
        except OSError:
            return False
    return False


def _read_response(tls) -> bytes:
    data = b""
    deadline = time.monotonic() + IO_TIMEOUT
    while len(data) < READ_LIMIT and time.monotonic() < deadline:
        try:
            chunk = tls.recv(16384)
        except (TimeoutError, OSError):
            break
        if not chunk:
            break
        data += chunk
        tls.settimeout(READ_TAIL_TIMEOUT)
    return data


def probe_pair(ip: str, host: str, *, context: ssl.SSLContext | None = None) -> tuple[str, int | None]:
    """Открывается ли host через адрес ip: (вердикт, время рукопожатия в мс)."""
    context = context or _default_context()
    started = time.perf_counter()
    try:
        sock = socket.create_connection((ip, 443), timeout=CONNECT_TIMEOUT)
    except OSError:
        return VERDICT_DEAD, None
    try:
        sock.settimeout(IO_TIMEOUT)
        try:
            tls = context.wrap_socket(sock, server_hostname=host)
        except ssl.SSLCertVerificationError:
            return VERDICT_BADCERT, None
        except OSError:
            # Сброс, таймаут рукопожатия и прочие ошибки TLS: соединение
            # не доживает до сайта — так выглядит и блокировка по имени.
            return VERDICT_RESET, None
        latency = int((time.perf_counter() - started) * 1000)
        try:
            request = (
                f"GET / HTTP/1.1\r\nHost: {host}\r\nUser-Agent: {_USER_AGENT}\r\n"
                "Accept: */*\r\nConnection: close\r\n\r\n"
            )
            tls.sendall(request.encode("ascii", "ignore"))
            data = _read_response(tls)
        except OSError:
            data = b""
        finally:
            try:
                tls.close()
            except OSError:
                pass
        return classify_response(data), latency
    finally:
        try:
            sock.close()
        except OSError:
            pass


def classify_response(data: bytes) -> str:
    """Вердикт по ответу сайта: открылся, закрыт для страны или отказал."""
    if not data:
        return VERDICT_NOHTTP
    text = data.decode("utf-8", "replace").lower()
    if any(marker in text for marker in REGION_MARKERS):
        return VERDICT_REGION
    status = _status_code(text)
    if status is None:
        return VERDICT_NOHTTP
    if 300 <= status < 400 and any(
        line.startswith("location:") and line[9:].strip().startswith("https://www.google.com/sorry/")
        for line in text.partition("\r\n\r\n")[0].splitlines()[1:]
    ):
        return VERDICT_DENIED
    if status == 403 and any(marker in text for marker in CHALLENGE_MARKERS):
        return VERDICT_OK
    if status in DENIED_STATUSES or 500 <= status < 600:
        return VERDICT_DENIED
    return VERDICT_OK


def _status_code(text: str) -> int | None:
    """Код из строки состояния ответа («http/1.1 403 forbidden» → 403)."""
    head = text[:32].split(" ", 2)
    if len(head) >= 2 and head[0].startswith("http/") and head[1].isdigit():
        return int(head[1])
    return None


_context_lock = threading.Lock()
_context: ssl.SSLContext | None = None


def _default_context() -> ssl.SSLContext:
    global _context
    with _context_lock:
        if _context is None:
            context = ssl.create_default_context()
            context.set_alpn_protocols(["http/1.1"])
            _context = context
        return _context


def rank_profiles(results: Iterable[ProfileProbe]) -> str | None:
    """Лучший профиль: больше открывшихся доменов, при равенстве — быстрее."""
    working = [item for item in results if item.works]
    if not working:
        return None
    working.sort(key=lambda item: (-item.ok, item.latency_ms if item.latency_ms is not None else math.inf))
    return working[0].profile_id


def _summarize(
    profile_id: str,
    verdicts: dict[str, list[tuple[str, int | None]]],
    live: set[str],
    main: tuple[str, ...] = (),
) -> ProfileProbe:
    """Домен открылся, если открылся первый его адрес в профиле.

    В hosts адреса имени стоят строками по порядку каталога, и браузер идёт
    на первый. Мёртвый первый адрес — это ожидание до таймаута соединения,
    то есть «сайт не открывается», даже если запасной жив. Раньше домен
    засчитывался по любому живому адресу: у DNS-AI первый адрес ChatGPT
    (13.140.94.151) молчал на Билайне, второй отвечал — и плитка называла
    DNS-AI лучшим, а ChatGPT в браузере не открывался.

    ``main`` — главные сайты, которые есть в выборке: профиль рабочий, только
    если хоть один из них открылся через него.
    """
    main_ok: bool | None = None
    if main:
        main_ok = any(
            verdict == VERDICT_OK for domain in main for verdict, _ms in (verdicts.get(domain) or [])[:1]
        )
    ok = 0
    latencies: list[int] = []
    reasons: list[str] = []
    for domain in live:
        outcomes = (verdicts.get(domain) or [])[:1]
        good = [ms for verdict, ms in outcomes if verdict == VERDICT_OK]
        if good:
            ok += 1
            latencies.extend(ms for ms in good if ms is not None)
        else:
            reasons.extend(verdict for verdict, _ms in outcomes)
    reason = ""
    if ok < len(live):
        reason = statistics.mode(reasons) if reasons else VERDICT_DEAD
    latency = int(statistics.median(latencies)) if latencies else None
    if main_ok is False and not reason:
        reason = VERDICT_DEAD
    return ProfileProbe(profile_id, ok, len(live), latency, reason, main_ok)


def probe_service(
    service_name: str,
    profiles: Iterable[str],
    rows_for: Callable[[str], list[tuple[str, str]]],
    *,
    prober: Callable[[str, str], tuple[str, int | None]] = probe_pair,
    reacher: Callable[[str], bool] = reach_ip,
    progress: Callable[[int, int], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
    main_domains: Iterable[str] = (),
) -> ServiceProbe:
    """Проверяет профили сервиса на одних и тех же главных доменах.

    rows_for(профиль) отдаёт пары (домен, адрес) из каталога. Домен,
    который не открылся ни через один профиль, из счёта выпадает: он
    говорит о самом домене, а не о профилях. Если не открылся ни один —
    счёт остаётся, и рабочего профиля нет.
    """
    profile_ids = [str(profile) for profile in profiles]
    rows = {profile: list(rows_for(profile) or ()) for profile in profile_ids}
    all_domains = pick_sample_domains((domain for items in rows.values() for domain, _ip in items), limit=1_000_000)
    # Список главных сайтов может прийти как одноразовый итератор. Он нужен и для оценки результата.
    main_domains = tuple(main_domains)
    sample = pick_probe_domains(all_domains, main=main_domains)
    wanted = set(sample)
    main = tuple(domain for domain in dict.fromkeys(str(d or "").strip().lower() for d in main_domains) if domain in wanted)

    # (профиль, домен, адрес). IPv6 пропускаем: без IPv6 в сети это не отказ
    # профиля, а с ним такие сервисы на плитке и так недоступны.
    tasks: list[tuple[str, str, str]] = []
    for profile in profile_ids:
        for domain, ip in rows[profile]:
            domain = str(domain or "").strip().lower()
            ip = str(ip or "").strip()
            if domain in wanted and ip and ":" not in ip:
                tasks.append((profile, domain, ip))

    def is_cancelled() -> bool:
        return bool(cancelled is not None and cancelled())

    ips = sorted({ip for _profile, _domain, ip in tasks})
    pairs = sorted({(ip, domain) for _profile, domain, ip in tasks})
    total = len(ips) + len(pairs)
    done = 0
    done_lock = threading.Lock()

    def step() -> None:
        nonlocal done
        with done_lock:
            done += 1
            current = done
        if progress is not None:
            progress(current, total)

    alive: dict[str, bool] = {}
    outcomes: dict[tuple[str, str], tuple[str, int | None]] = {}
    per_ip: dict[str, threading.Semaphore] = {ip: threading.Semaphore(PER_IP_PARALLEL) for ip in ips}

    def check_ip(ip: str) -> tuple[str, bool]:
        ok = False if is_cancelled() else bool(reacher(ip))
        step()
        return ip, ok

    def check_pair(pair: tuple[str, str]) -> tuple[tuple[str, str], tuple[str, int | None]]:
        ip, domain = pair
        result: tuple[str, int | None] = (VERDICT_DEAD, None)
        if alive.get(ip):
            # Один случайный обрыв на главном сайте перечёркивает весь профиль.
            # Отказ сайта и ошибку сертификата повторным запросом не исправить.
            for _ in range(2 if domain in main else 1):
                if is_cancelled():
                    break
                with per_ip[ip]:
                    if is_cancelled():
                        break
                    result = prober(ip, domain)
                if result[0] not in (VERDICT_RESET, VERDICT_NOHTTP):
                    break
        step()
        return pair, result

    if tasks:
        with ThreadPoolExecutor(max_workers=MAX_WORKERS, thread_name_prefix="hosts-probe") as pool:
            for future in as_completed([pool.submit(check_ip, ip) for ip in ips]):
                ip, ok = future.result()
                alive[ip] = ok
            for future in as_completed([pool.submit(check_pair, pair) for pair in pairs]):
                pair, result = future.result()
                outcomes[pair] = result

    by_profile: dict[str, dict[str, list[tuple[str, int | None]]]] = {profile: {} for profile in profile_ids}
    for profile, domain, ip in tasks:
        by_profile[profile].setdefault(domain, []).append(outcomes.get((ip, domain), (VERDICT_DEAD, None)))

    opened = {
        domain
        for verdicts in by_profile.values()
        for domain, items in verdicts.items()
        if any(verdict == VERDICT_OK for verdict, _ms in items)
    }
    live = opened or wanted
    results = tuple(_summarize(profile, by_profile[profile], live, main) for profile in profile_ids)
    if not is_cancelled():
        from hosts.proxy_domains import remember_profile_probe
        remember_profile_probe(str(service_name), results)
    return ServiceProbe(str(service_name), results, rank_profiles(results), tuple(sample), len(all_domains))


__all__ = [
    "REGION_MARKERS",
    "FULL_CHECK_MAX_DOMAINS",
    "LARGE_SAMPLE_DOMAINS",
    "SAMPLE_DOMAINS",
    "VERDICT_BADCERT",
    "VERDICT_DEAD",
    "VERDICT_NOHTTP",
    "VERDICT_OK",
    "VERDICT_DENIED",
    "classify_response",
    "VERDICT_REGION",
    "VERDICT_RESET",
    "ProfileProbe",
    "ServiceProbe",
    "pick_probe_domains",
    "pick_sample_domains",
    "probe_pair",
    "probe_service",
    "rank_profiles",
    "reach_ip",
]
