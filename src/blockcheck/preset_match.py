"""Какой профиль пресета движок возьмёт для сайта — первый подходящий сверху.

Когда проба через пресет сайт не открыла, хотя в подборе стратегия работала,
причина обычно в порядке: выше стоит профиль, который ловит сайт раньше
профиля сайта. Догадка «скорее всего» не нужна — правило движка известно, и
пресет можно пройти так же, как он (``dp_match`` в nfq2/desync.c, zapret2):

1. ``--filter-l7`` пропускает TLS (нет фильтра — пропускает всё);
2. порт TCP 443 подходит под ``--filter-tcp``; без фильтров портов — любой порт;
   профиль только с ``--filter-udp`` соединение TCP не берёт;
3. есть списки адресов (``--ipset``, ``--ipset-ip``) — адрес сайта в них
   и не в ``--ipset-exclude``;
4. есть ``--hostlist-auto`` — профиль берёт соединение, когда имя известно;
5. нет списков доменов — профиль берёт всё, что прошло шаги 1–3;
6. иначе имя сайта в списках доменов и не исключено ``--hostlist-exclude``.

Списки читаются так, как их читает движок: итоговый файл ``lists/<имя>``
(свои записи сверху встроенных), домен — ``HostlistIndex`` с «!» и «^».
Выключенные (``--skip``) профили пропускаются. Здесь нет сети и нет окна.
"""

from __future__ import annotations

import ipaddress
import os
from dataclasses import dataclass

from profile.match_filters import is_program_scoped

__all__ = ["ProfileHit", "first_profile_for", "https_profile_matches"]


@dataclass(frozen=True, slots=True)
class ProfileHit:
    # Номер профиля сверху (с 1) и его имя для человека.
    number: int
    title: str
    # Почему этот профиль берёт сайт — словами.
    reason: str
    # Это профиль самого сайта, созданный «Применить».
    own: bool = False


def _values(lines, option: str) -> list[str]:
    prefix = option.lower() + "="
    found = []
    for line in lines or ():
        text = str(line or "").strip()
        if text.lower().startswith(prefix):
            found += [part.strip().strip('"').strip("'") for part in text.split("=", 1)[1].split(",") if part.strip()]
    return found


def _port_ok(filter_lines, port: int, *, udp: bool = False) -> bool:
    ports = _values(filter_lines, "--filter-udp" if udp else "--filter-tcp")
    if not ports:
        return not _values(filter_lines, "--filter-tcp" if udp else "--filter-udp")
    for token in ports:
        low, _sep, high = token.partition("-")
        try:
            if int(low) <= port <= int(high or low):
                return True
        except ValueError:
            continue
    return False


def _l7_ok(filter_lines, protocol: str) -> bool:
    names = {name.lower() for name in _values(filter_lines, "--filter-l7")}
    return not names or bool(names & {protocol, "all", "known"})


class _Lists:
    """Файлы списков одного прохода: каждый читается один раз."""

    def __init__(self, lists_dir: str, *, strict: bool = False) -> None:
        self._dir = lists_dir
        self._strict = strict
        self._texts: dict[str, str] = {}
        self._hosts: dict[str, object] = {}
        self._nets: dict[str, list] = {}

    def _read(self, name: str) -> str:
        if name in self._texts:
            return self._texts[name]
        name_path = name.replace("\\", "/")
        if self._strict:
            root = os.path.abspath(self._dir)
            path = os.path.abspath(os.path.join(os.path.dirname(root), name_path))
            try:
                local = os.path.normcase(os.path.commonpath((root, path))) == os.path.normcase(root)
            except ValueError:
                local = False
            if not local or path.lower().endswith(".gz"):
                raise OSError("Список вне каталога программы или хранится в архиве")
        else:
            path = os.path.join(self._dir, os.path.basename(name_path))
        try:
            with open(path, encoding="utf-8", errors="replace") as source:
                value = source.read(8_388_609) if self._strict else source.read()
                if self._strict and len(value) > 8_388_608:
                    raise OSError("Список слишком большой для проверки профиля")
        except OSError:
            if self._strict:
                raise
            value = ""
        self._texts[name] = value
        return value

    def hosts(self, name: str):
        from lists.core.hostlist_syntax import HostlistIndex

        if name not in self._hosts:
            self._hosts[name] = HostlistIndex.from_texts((name, self._read(name)))
        return self._hosts[name]

    def nets(self, name: str) -> list:
        if name not in self._nets:
            self._nets[name] = _networks(self._read(name).splitlines())
        return self._nets[name]


def _networks(items) -> list:
    nets = []
    for item in items:
        text = str(item or "").split("#", 1)[0].strip()
        if not text:
            continue
        try:
            nets.append(ipaddress.ip_network(text, strict=False))
        except ValueError:
            continue
    return nets


def _in(address, nets) -> bool:
    return any(address.version == net.version and address in net for net in nets)


def _host_found(index, host: str):
    found = index.lookup(host)
    return found is not None and not found.entry.exception


def _check(profile, host: str, addresses, lists: _Lists, port: int, protocol: str) -> str:
    """Почему профиль берёт сайт; пусто — не берёт."""
    match = profile.match
    filters = match.filter_lines
    if is_program_scoped(filters):
        return ""
    if not _l7_ok(filters, protocol) or not _port_ok(filters, port, udp=protocol == "quic"):
        return ""
    ipset_files = _values(match.ipset_lines, "--ipset")
    inline_nets = _networks(_values(match.inline_ipset_lines, "--ipset-ip"))
    exclude_files = _values(match.ipset_exclude_lines, "--ipset-exclude")
    excluded = _networks(_values(match.ipset_exclude_lines, "--ipset-exclude-ip")) + [net for name in exclude_files for net in lists.nets(name)]
    by_address = ""
    # Исключения адресов действуют и без списка адресов: «все, кроме этих» (IpsetCheck в движке).
    candidates = [address for address in addresses if not _in(address, excluded)]
    if excluded and addresses and not candidates:
        return ""
    if ipset_files or inline_nets:
        nets = inline_nets + [net for name in ipset_files for net in lists.nets(name)]
        hit = next((address for address in candidates if _in(address, nets)), None)
        if hit is None:
            return ""
        by_address = f"адрес {hit} есть в его списке адресов"
    from lists.core.hostlist_syntax import HostlistIndex

    exclude_index = HostlistIndex.from_texts(
        ("exclude-domains", "\n".join(_values(match.hostlist_exclude_lines, "--hostlist-exclude-domains"))),
        *((name, lists._read(name)) for name in _values(match.hostlist_exclude_lines, "--hostlist-exclude")),
    )
    if _host_found(exclude_index, host):
        return ""
    if match.hostlist_auto_lines:
        return "у него автосписок доменов: такой профиль берёт любое соединение, когда имя сайта известно"
    hostlist_files = _values(match.hostlist_lines, "--hostlist")
    inline_domains = _values(match.hostlist_domains_lines, "--hostlist-domains")
    if not hostlist_files and not inline_domains:
        if by_address:
            return by_address
        if excluded:
            return f"у него нет списка сайтов — он берёт все сайты на порту {port}, кроме адресов из своих исключений"
        return f"у него нет списков сайтов и адресов — он берёт все сайты на порту {port}"
    if inline_domains and _host_found(HostlistIndex.from_texts(("domains", "\n".join(inline_domains))), host):
        return by_address or f"{host} записан прямо в нём"
    for name in hostlist_files:
        if _host_found(lists.hosts(name), host):
            return by_address or f"{host} есть в его списке {os.path.basename(name)}"
    return ""


def _port_bounds(token: str) -> tuple[int, int] | None:
    bounds = token.split("-", 1)
    if not all(bound.isascii() and bound.isdecimal() and len(bound) <= 5 for bound in bounds):
        return None
    return int(bounds[0]), int(bounds[-1])


def https_profile_matches(preset, requests, *, lists_dir: str):
    """По одному результату на пробу; списки читаются один раз за отчёт."""
    ports = [_port_bounds(token) for token in _values(preset.preamble_lines, "--wf-tcp-out")]
    # При полном фильтре WinDivert списки портов уже не определяют его работу.
    names = {line.strip().lower().partition("=")[0] for line in preset.preamble_lines}
    if {"--wf-raw", "--wf-raw-filter"} & names or not any(
        bounds is not None and bounds[0] <= 443 <= bounds[1] for bounds in ports
    ):
        return [None for _ in requests]
    lists = _Lists(lists_dir, strict=True)
    return [_profile_for_https(preset, host, address, lists) for host, address in requests]


def _profile_for_https(preset, host: str, address: str, lists: _Lists):
    """(Профиль, причина), (None, "") — нет профиля, None — отбор не удалось воспроизвести."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return None
    for profile in preset.profiles:
        if not profile.enabled:
            continue
        filters = profile.match.filter_lines
        if is_program_scoped(filters):
            continue
        ports = _values(filters, "--filter-tcp")
        if any(_port_bounds(token) is None for token in ports):
            return None
        if not _port_ok(filters, 443) or not _l7_ok(filters, "tls"):
            continue
        l3 = {item.lower() for item in _values(filters, "--filter-l3")}
        if not l3 <= {"ipv4", "ipv6"}:
            return None
        if l3 and f"ipv{ip.version}" not in l3:
            continue
        supported = ("--filter-tcp=", "--filter-udp=", "--filter-l7=", "--filter-l3=")
        if any(not line.lower().strip().startswith(supported) for line in filters):
            return None
        if profile.match.hostlist_auto_lines:
            # Содержимое автосписка и состояние Lua меняются прямо в процессе.
            return None
        try:
            reason = _check(profile, host.lower(), [ip], lists, 443, "tls")
        except OSError:
            return None
        if reason:
            return profile, reason
    return None, ""


def first_profile_for(preset_text: str, host: str, addresses=(), *, lists_dir: str, port: int = 443, protocol: str = "tls") -> ProfileHit | None:
    """Первый профиль для ``host:port`` и выбранного протокола; None — ни один."""
    from profile.parser import infer_profile_display_name, parse_preset_text

    from blockcheck.strategy_scan_apply import _is_targets_own_profile
    from settings.mode import ENGINE_WINWS2

    preset = parse_preset_text(preset_text, engine=ENGINE_WINWS2, source_name="")
    parsed = []
    for address in addresses:
        try:
            parsed.append(ipaddress.ip_address(address))
        except ValueError:
            continue
    lists = _Lists(lists_dir)
    for number, profile in enumerate(preset.profiles, start=1):
        if not getattr(profile, "enabled", True):
            continue
        reason = _check(profile, host.lower(), parsed, lists, port, protocol)
        if reason:
            title = str(getattr(profile, "name", "") or "") or infer_profile_display_name(profile.match, profile.index)
            return ProfileHit(number, title, reason, _is_targets_own_profile(profile, host, port))
    return None
