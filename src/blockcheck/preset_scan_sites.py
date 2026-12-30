"""Список из глубокой диагностики и одинаковые HTTPS-пробы для каждого пресета."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from ipaddress import ip_address
from math import ceil

from blockcheck.preset_scan import Coverage, ScanError, ScanStopped, Sites
from diagnostics import net_access, video_nodes
from diagnostics.run_context import Run
from diagnostics.services import SCOPE_FULL, Target, build_services
from diagnostics.verdict import ReachState, judge_reach

_PARALLEL = 12


@dataclass(frozen=True, slots=True)
class Endpoint:
    target: Target
    host: str
    address: str


@dataclass(frozen=True, slots=True)
class PreparedSites:
    sites: Sites
    endpoints: tuple[Endpoint, ...]


def _endpoint(run: Run, target: Target) -> Endpoint | None:
    if run.dns_cancelled():
        return None
    host = target.host
    if target.discover_googlevideo:
        # Сам redirector не отдаёт видео. Узел выбирается один раз для всех пресетов.
        nodes = video_nodes.discover(run)
        if not nodes.hosts:
            return None
        host = nodes.hosts[0]
    try:
        # Проверяем тот путь, который будет у человека после выбора пресета.
        # Подстановка адреса из эталонного DNS могла бы скрыть ошибку местного DNS.
        addresses = net_access.hosts_ipv4(host) or net_access.system_ipv4(run, host).ips
        if not addresses:
            return None
        ip = ip_address(addresses[0])
        if not ip.is_global or ip.is_multicast:
            return None
        return Endpoint(target, host, str(ip))
    except (OSError, ValueError):
        return None


def _responds(run: Run, endpoint: Endpoint) -> bool:
    if run.dns_cancelled():
        return False
    target = endpoint.target
    try:
        response = net_access.fetch(
            run, endpoint.host, endpoint.address, target.path,
            read_limit=32 * 1024 if target.read_body else 0,
        )
    except OSError:
        return False
    if judge_reach(response) != ReachState.OK:
        return False
    status = response.status or 0
    # Корень API или адрес картинок без ключа может штатно требовать вход
    # или имя файла. Для основной страницы такой ответ успехом не считаем.
    return 200 <= status < 400 or (not target.main and status in (401, 403, 404, 405, 426))


def _batch(items, probe, stopped: Callable[[], bool]):
    if stopped():
        raise ScanStopped
    # На каждом этапе свой срок и набор сокетов. Все потоки заканчивают работу
    # до смены пресета, иначе запоздалый ответ попал бы в чужой замер.
    run = Run(stopped, workers=_PARALLEL, deadline=15 + 10 * ceil(len(items) / _PARALLEL))
    try:
        with ThreadPoolExecutor(max_workers=_PARALLEL, thread_name_prefix="preset-sites") as pool:
            result = tuple(pool.map(lambda item: probe(run, item), items))
        if stopped():
            raise ScanStopped
        if run.expired():
            raise ScanError("Не успели проверить весь список. Повторите подбор при стабильной связи.")
        return result
    finally:
        run.close()


def prepare_sites(stopped: Callable[[], bool]) -> PreparedSites:
    from blockcheck.targets import load_user_domains

    services = tuple(build_services(SCOPE_FULL, load_user_domains()).values())
    targets = tuple(target for service in services for target in service.targets)
    results = _batch(targets, _endpoint, stopped)
    unresolved = frozenset(target.host for target, result in zip(targets, results) if result is None)
    if not any(s.control and any(t.host not in unresolved for t in s.targets) for s in services):
        raise ScanError("Не удалось узнать адреса контрольных сайтов. Проверьте DNS.")
    if not any(not s.control and any(t.host not in unresolved for t in s.targets) for s in services):
        raise ScanError("Получены адреса только контрольных сайтов. Проверьте DNS.")
    return PreparedSites(Sites(services, unresolved), tuple(item for item in results if item is not None))


def measure_sites(prepared: PreparedSites, stopped: Callable[[], bool]) -> Coverage:
    answers = _batch(prepared.endpoints, _responds, stopped)
    return prepared.sites.coverage(
        entry.target.host for entry, answered in zip(prepared.endpoints, answers) if answered
    )
