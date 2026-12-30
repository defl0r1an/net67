"""Замена устаревших адресов DNS-провайдеров в настройках сетевых адаптеров.

Пользователь когда-то выбрал провайдера (Xbox DNS, dns.malw.link), и Windows
запомнила его адреса в ручных настройках адаптера. Когда провайдер меняет
адреса, старые перестают работать. При запуске программа находит на
адаптерах только адреса из OUTDATED_DNS_ADDRESS_REPLACEMENTS и меняет их на
новые. Автоматически полученные (DHCP) и любые другие адреса не трогаются.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Mapping

from log.log import log


def _canonical_ip(value: str) -> str:
    text = str(value or "").strip()
    try:
        return ipaddress.ip_address(text).compressed
    except ValueError:
        return text.casefold()


def plan_dns_server_migration(
    servers: list[str],
    replacements: Mapping[str, str],
) -> list[str] | None:
    """Возвращает новый список DNS или None, если менять нечего.

    Порядок и чужие адреса сохраняются, старые адреса заменяются на месте,
    повторы после замены убираются. Пустая замена — адрес убирается: так
    уходят адреса IPv6 закрывшихся серверов, когда у замены нет IPv6.
    Пустой итоговый список значит «вернуть автоматические DNS».
    """
    canonical_replacements = {
        _canonical_ip(old): str(new or "").strip()
        for old, new in dict(replacements or {}).items()
        if str(old or "").strip()
    }
    current = [str(item).strip() for item in (servers or []) if str(item or "").strip()]
    # У прежней пары Comss второй адрес теперь основной. Обычная замена оставила бы адаптер без резерва.
    if current == ["83.220.169.155", "212.109.195.93"] and canonical_replacements.get(current[0]) == current[1]:
        from dns.dns_providers import find_provider_by_address

        provider = find_provider_by_address(current[1])
        if provider and provider[1] == "Comss DNS":
            return list(provider[2]["ipv4"])
    replaced_any = False
    result: list[str] = []
    seen: set[str] = set()
    for server in current:
        replacement = canonical_replacements.get(_canonical_ip(server))
        if replacement is not None:
            replaced_any = True
            if not replacement:
                continue
            server = replacement
        key = _canonical_ip(server)
        if key in seen:
            continue
        seen.add(key)
        result.append(server)
    return result if replaced_any else None


def migrate_outdated_dns_addresses(replacements: Mapping[str, str] | None = None) -> list[str]:
    """Меняет старые адреса провайдеров на адаптерах страницы DNS.

    Трогает только адреса, прописанные вручную; автоматические (DHCP) не
    меняются. Возвращает список изменений в виде строк для лога.
    """
    from dns import runtime, winapi
    from utils.unbroken import ProgramCloses, unbroken

    if replacements is None:
        from dns.dns_providers import OUTDATED_DNS_ADDRESS_REPLACEMENTS

        replacements = OUTDATED_DNS_ADDRESS_REPLACEMENTS

    templates = runtime.write_doh_templates()
    changes: list[str] = []
    for adapter in runtime.adapters_with_static_dns():
        for ipv6, current in ((False, adapter.static_ipv4), (True, adapter.static_ipv6)):
            new_servers = plan_dns_server_migration(list(current), replacements)
            if new_servers is None:
                continue
            family = "IPv6" if ipv6 else "IPv4"
            summary = f"{adapter.name} ({family}): {', '.join(current)} -> {', '.join(new_servers)}"
            try:
                with unbroken("замена адресов DNS"):
                    winapi.write_dns(adapter.guid, new_servers, ipv6=ipv6, doh_templates=templates)
            except ProgramCloses:
                return changes
            except winapi.DnsWinApiError as exc:
                log(f"DNS: не удалось заменить старые адреса провайдера: {summary}: {exc}", "WARNING")
                continue
            log(f"DNS: старые адреса провайдера заменены на новые: {summary}", "INFO")
            changes.append(summary)
    if changes:
        winapi.flush_resolver_cache()
    return changes


__all__ = ["migrate_outdated_dns_addresses", "plan_dns_server_migration"]
