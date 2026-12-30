from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable

from ui.performance_metrics import log_ui_timing_since


def create_domain_hosts_worker(request_id: int, domain: str, ip: str):
    from hosts.call_worker import HostsCallWorker

    return HostsCallWorker(request_id, lambda: add_domain_to_hosts(domain, ip), name="domain_entry")


@dataclass(frozen=True, slots=True)
class HostsFeature:
    refresh_applied_selection: Callable
    warm_page_data_cache: Callable
    peek_page_snapshot: Callable
    get_hosts_path_str: Callable
    create_snapshot_worker: Callable
    create_apply_worker: Callable
    create_services_enable_worker: Callable
    create_services_disable_worker: Callable
    create_open_hosts_file_worker: Callable
    create_permission_restore_worker: Callable
    create_file_text_worker: Callable
    create_file_save_worker: Callable
    create_address_check_worker: Callable
    create_profile_probe_worker: Callable
    create_smart_addresses_load_worker: Callable
    create_smart_addresses_save_worker: Callable
    create_smart_recheck_worker: Callable
    smart_check_applied: Callable
    smart_addresses_enabled: Callable
    load_geo_sites: Callable
    load_geo_services_for_site_list: Callable
    load_geo_services_for_name: Callable
    create_catalog_update_worker: Callable | None = None
    refresh_temporary_addresses: Callable | None = None


def build_hosts_feature() -> HostsFeature:
    def _public():
        from hosts import public as hosts_public

        return hosts_public

    def _warm_page_data_cache() -> bool:
        # Разогревает кэши каталога и hosts: первое открытие страницы
        # получит снимок за миллисекунды. Сам снимок не хранится.
        started_at = time.perf_counter()
        _public().load_page_snapshot()
        log_ui_timing_since("warmup", "hosts", "hosts_warmup.snapshot", started_at, important=True)
        return True

    def _peek_page_snapshot():
        from hosts.page_snapshot import peek_page_snapshot

        return peek_page_snapshot()

    def _call_worker(request_id: int, call: Callable[[], object], *, name: str, parent=None):
        from hosts.call_worker import HostsCallWorker

        return HostsCallWorker(request_id, call, name=name, parent=parent)

    def _create_snapshot_worker(request_id: int, parent=None):
        return _call_worker(
            request_id,
            lambda: _public().load_page_snapshot(),
            name="snapshot",
            parent=parent,
        )

    def _create_apply_worker(request_id: int, changes: dict[str, str | None], adobe: bool | None, parent=None, *, clear=False):
        changes = dict(changes)
        return _call_worker(
            request_id,
            lambda: _public().apply_hosts_changes(changes, adobe, clear=clear),
            name="apply",
            parent=parent,
        )

    def _create_open_hosts_file_worker(request_id: int, parent=None):
        return _call_worker(
            request_id,
            lambda: _public().open_hosts_file(),
            name="open",
            parent=parent,
        )

    def _create_services_enable_worker(request_id: int, service_names: tuple[str, ...], parent=None):
        return _call_worker(request_id, lambda: _public().enable_hosts_services(service_names),
                            name="enable_services", parent=parent)

    def _create_services_disable_worker(request_id: int, service_names: tuple[str, ...], parent=None):
        return _call_worker(request_id, lambda: _public().disable_hosts_services(service_names),
                            name="disable_services", parent=parent)

    def _create_permission_restore_worker(request_id: int, parent=None):
        return _call_worker(
            request_id,
            lambda: _public().restore_hosts_permissions(),
            name="restore_permissions",
            parent=parent,
        )

    def _create_file_text_worker(request_id: int, parent=None):
        return _call_worker(
            request_id,
            lambda: _public().load_hosts_text(),
            name="file_text",
            parent=parent,
        )

    def _create_file_save_worker(request_id: int, text: str, parent=None):
        text = str(text or "")
        return _call_worker(
            request_id,
            lambda: _public().save_hosts_text(text),
            name="file_save",
            parent=parent,
        )

    def _create_profile_probe_worker(request_id: int, service_name: str, rows_by_profile, parent=None):
        """rows_by_profile: профиль -> строки (домен, адрес) из снимка страницы —
        проверяется ровно то, что будет записано в hosts."""
        from hosts.probe_worker import HostsProfileProbeWorker
        from hosts.profile_probe import probe_service

        service_name = str(service_name or "")
        rows = {str(profile): tuple(items or ()) for profile, items in dict(rows_by_profile or {}).items()}

        def _probe(*, progress, cancelled):
            # Главный сайт — из каталога: по нему решается, рабочий ли профиль.
            try:
                main_domains = _public().get_service_main_domains(service_name)
            except Exception:
                main_domains = ()
            return probe_service(
                service_name,
                tuple(rows),
                lambda profile: list(rows.get(profile, ())),
                progress=progress,
                cancelled=cancelled,
                main_domains=main_domains,
            )

        return HostsProfileProbeWorker(request_id, _probe, parent=parent)

    def _create_smart_addresses_load_worker(request_id: int, parent=None):
        return _call_worker(request_id, lambda: _public().smart_addresses_enabled(), name="smart_load", parent=parent)

    def _create_smart_addresses_save_worker(request_id: int, enabled: bool, parent=None):
        return _call_worker(
            request_id,
            lambda: _public().set_smart_addresses_enabled(bool(enabled)),
            name="smart_save",
            parent=parent,
        )

    def _create_smart_recheck_worker(request_id: int, names, parent=None):
        from utils.probe_gate import Why

        names = tuple(names or ())
        return _call_worker(
            request_id,
            lambda: _public().smart_check_applied(why=Why.USER, recheck=names),
            name="smart_recheck",
            parent=parent,
        )

    def _create_address_check_worker(request_id: int, parent=None):
        from hosts.address_worker import HostsAddressCheckWorker

        return HostsAddressCheckWorker(request_id, parent=parent)

    return HostsFeature(
        refresh_applied_selection=lambda *args, **kwargs: _public().refresh_applied_selection(*args, **kwargs),
        warm_page_data_cache=_warm_page_data_cache,
        # Только память, без чтения файлов: безопасно звать из UI-потока.
        peek_page_snapshot=lambda: _peek_page_snapshot(),
        get_hosts_path_str=lambda *args, **kwargs: _public().get_hosts_path_str(*args, **kwargs),
        create_snapshot_worker=_create_snapshot_worker,
        create_apply_worker=_create_apply_worker,
        create_services_enable_worker=_create_services_enable_worker,
        create_services_disable_worker=_create_services_disable_worker,
        create_open_hosts_file_worker=_create_open_hosts_file_worker,
        create_permission_restore_worker=_create_permission_restore_worker,
        create_file_text_worker=_create_file_text_worker,
        create_file_save_worker=_create_file_save_worker,
        create_address_check_worker=_create_address_check_worker,
        create_catalog_update_worker=lambda request_id, parent=None: _call_worker(
            request_id, _public().update_catalog, name="catalog_update", parent=parent
        ),
        create_profile_probe_worker=_create_profile_probe_worker,
        create_smart_addresses_load_worker=_create_smart_addresses_load_worker,
        create_smart_addresses_save_worker=_create_smart_addresses_save_worker,
        create_smart_recheck_worker=_create_smart_recheck_worker,
        # Ходит в сеть и пишет hosts: звать только из фонового потока.
        smart_check_applied=lambda **kwargs: _public().smart_check_applied(**kwargs),
        refresh_temporary_addresses=lambda **kwargs: _public().refresh_temporary_addresses(**kwargs),
        # Читает файл настроек: звать только из фонового потока.
        smart_addresses_enabled=lambda: _public().smart_addresses_enabled(),
        # Читает каталог hosts с диска: звать только из фонового потока.
        load_geo_sites=lambda: _public().load_geo_sites(),
        # Гео-сервисы, которым посвящён список сайтов. Тоже читает каталог с диска.
        load_geo_services_for_site_list=lambda text: _public().load_geo_services_for_site_list(text),
        # Гео-сервисы, на которые похоже название профиля («gemini»). Тоже читает каталог с диска.
        load_geo_services_for_name=lambda name: _public().load_geo_services_for_name(name),
    )


def add_domain_to_hosts(domain: str, ip: str):
    """Шлюз фичи hosts для добавления чистой пары домен-IP."""
    from hosts.public import add_domain_ip_entry, create_hosts_runtime

    manager = create_hosts_runtime()
    return add_domain_ip_entry(manager, domain, ip)

