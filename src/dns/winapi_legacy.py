"""В Windows до версии 2004 настройки читаются из реестра, а меняются через netsh."""

from __future__ import annotations

import subprocess

from dns.winapi import DnsWinApiError, StaticDns, split_name_servers

_KEYS = {False: "Tcpip", True: "Tcpip6"}
_TIMEOUT_S = 20.0


def read_name_server(guid: str, *, ipv6: bool) -> str:
    """Строка NameServer адаптера; пусто — DNS выдаёт сеть или настроек этого протокола нет."""
    import winreg

    path = rf"SYSTEM\CurrentControlSet\Services\{_KEYS[ipv6]}\Parameters\Interfaces\{guid}"
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
            return str(winreg.QueryValueEx(key, "NameServer")[0] or "")
    except FileNotFoundError:
        return ""
    except OSError as exc:
        raise DnsWinApiError(f"DNS адаптера не читается из реестра: {exc}") from exc


def read_static_dns(guid: str) -> StaticDns:
    return StaticDns(ipv4=split_name_servers(read_name_server(guid, ipv6=False)),
                     ipv6=split_name_servers(read_name_server(guid, ipv6=True)))


def write_commands(index: int, servers: tuple[str, ...], *, ipv6: bool) -> list[list[str]]:
    """Команды netsh: первый сервер ставится вместо прежних, остальные добавляются; пусто — DNS снова выдаёт сеть."""
    base = ["interface", "ipv6" if ipv6 else "ipv4"]
    if not servers:
        return [[*base, "set", "dnsservers", f"name={index}", "source=dhcp"]]
    commands = [[*base, "set", "dnsservers", f"name={index}", "source=static", f"address={servers[0]}",
                 "register=primary", "validate=no"]]
    for place, server in enumerate(servers[1:], start=2):
        commands.append([*base, "add", "dnsservers", f"name={index}", f"address={server}", f"index={place}", "validate=no"])
    return commands


def _netsh(arguments: list[str]) -> None:
    from utils.subproc import get_system_exe

    try:
        done = subprocess.run(
            [get_system_exe("netsh.exe"), *arguments], stdin=subprocess.DEVNULL, capture_output=True, timeout=_TIMEOUT_S,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DnsWinApiError(f"netsh не ответил: {exc}") from exc
    if done.returncode != 0:
        said = " ".join((done.stdout or done.stderr or b"").decode("oem" if subprocess._mswindows else "utf-8", "replace").split())
        raise DnsWinApiError(f"netsh: {said or f'код {done.returncode}'}")


def write_dns(index: int, servers: tuple[str, ...], *, ipv6: bool, run=_netsh) -> None:
    if index <= 0:
        if ipv6:
            return  # IPv6 у адаптера выключен: ставить некуда, а DNS для IPv4 уже записан
        raise DnsWinApiError("адаптер не найден — он отключён или удалён")
    for command in write_commands(index, servers, ipv6=ipv6):
        run(command)


__all__ = ["read_name_server", "read_static_dns", "write_commands", "write_dns"]
