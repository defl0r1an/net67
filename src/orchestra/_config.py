"""Автоподбор компилируется перед запуском из тех же каталогов, что и обычный пресет."""

from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path

from orchestra._paths import DATABASE, DATA_DIR, EVENTS, SYSTEM_NAMES, TRY_PASS_LAST, data_dir, write_lines
from orchestra.native_pool import CATALOG_BY_POOL, NativeConfig, build_native_config

MARKER = "# net67:native-selection:v1"
_CONFIG_RE = re.compile(r"^--lua-desync=orchestra:key=[a-z_]+(?=:|\r?$)", re.MULTILINE)
_HOST = re.compile(r"[a-z0-9][a-z0-9.-]{0,251}[a-z0-9]")

# Та же таблица, что у remote_is_local в winws2. Сеть 198.18.0.0/15 используют локальные туннели.
# Пустой профиль срабатывает до фильтров протоколов, в том числе для IPv6 и DNS домашнего роутера.
_LOCAL_NETWORKS = (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16",
    "172.16.0.0/12", "192.168.0.0/16", "198.18.0.0/15", "224.0.0.0/4", "255.255.255.255/32",
    "::1/128", "fc00::/7", "fe80::/10", "ff00::/8",
)

# Шифрованную раздачу движок узнаёт по программе. Соединения с трекером по имени по-прежнему проверяются.
_TORRENT_APPS = (
    "qbittorrent.exe", "utorrent.exe", "bittorrent.exe", "btweb.exe", "bitcomet.exe", "biglybt.exe", "azureus.exe",
    "transmission-qt.exe", "transmission-daemon.exe", "deluge.exe", "deluged.exe", "deluge-gtk.exe", "tixati.exe",
    "ktorrent.exe", "picotorrent.exe", "webtorrent.exe", "mediaget.exe", "zona.exe", "aria2c.exe",
    "torrserver.exe", "torrserver-windows-amd64.exe", "torrserver-windows-386.exe", "ace_engine.exe", "stremio-runtime.exe",
)

# Для этих сервисов движок пробует прямое соединение в конце. На другой сети оно всё же может сработать.
_KNOWN_LISTS = (
    "discord.txt", "russia-discord.txt", "youtube.txt", "youtube_v2.txt", "youtubeQ.txt", "russia-youtube.txt",
    "russia-youtubeQ.txt", "google.txt", "google-backend.txt", "i-ytimg.txt", "instagram.txt", "facebook.txt",
    "faceinsta.txt", "twitter.txt", "twimg.txt", "twitch.txt", "tiktok.txt", "whatsapp.txt", "static-whatsapp-net.txt",
    "telegram.txt", "rutracker.txt", "rutor.txt", "linkedin.txt", "signal.txt", "soundcloud.txt", "ntcparty.txt",
)


def is_native_config(text: str) -> bool:
    source = str(text or "").lstrip("\ufeff")
    return source.partition("\n")[0].rstrip() == MARKER and _CONFIG_RE.search(source) is not None


def _skip_pass_names(folder: Path) -> set[str]:
    names: set[str] = set()
    for file in _KNOWN_LISTS:
        try:
            with (folder / file).open(encoding="utf-8-sig", errors="replace") as stream:
                for raw in stream:
                    name = raw.partition("#")[0].strip().lower().rstrip(".")
                    if "." in name and _HOST.fullmatch(name) and not name[-1].isdigit():
                        names.add(name)
        except FileNotFoundError:
            continue
    return names


def _system_names() -> set[str]:
    # Telegram Proxy обслуживает свои узлы отдельно. Весь web.telegram.org исключать из автоподбора нельзя.
    from telegram_proxy.telegram_hosts import TELEGRAM_DOMAINS

    return {"localhost", "127.0.0.1", *(name for name in TELEGRAM_DOMAINS if name.endswith(".web.telegram.org"))}


def _config(
    root: str | Path,
    *,
    program_rule: tuple[str, tuple[str, ...]] | None = None,
) -> NativeConfig:
    """Вызывать в рабочем потоке. Относительные пути рассчитаны на запуск winws2 из корня установки."""
    from config.runtime_layout import ApplicationPaths
    from core.paths import AppPaths
    from fakes.catalog_repository import read_fakes_catalog
    from profile.strategy_catalog import load_strategy_catalogs

    paths = ApplicationPaths.from_root(root)
    template = (paths.lua_dir / "circular-config.txt").read_text(encoding="utf-8-sig")
    # В исходниках каталог лежит под src/, установщик копирует его в profile/ рядом с exe/.
    local = paths.root if (paths.profile_dir / "strategy_catalogs/winws2").is_dir() else paths.root / "src"
    catalogs = load_strategy_catalogs(AppPaths(user_root=local, local_root=local), "winws2")
    template = template.replace("--hostlist-exclude=user/lua/whitelist.txt",
                                f"--hostlist-exclude={DATA_DIR}/{SYSTEM_NAMES}")
    config = build_native_config(
        template, catalogs, lambda: read_fakes_catalog(paths.fakes_catalog_database),
        events=f"{DATA_DIR}/{EVENTS}", db=f"{DATA_DIR}/{DATABASE}",
        extra_args={
            "nld": "2",
            "lock_successes": "3",
            "unlock_fails": "3",
            # Пробы посредников из редактора hosts не должны портить оценку рабочей стратегии браузера.
            "quiet_apps": "net67.exe",
            "torrent_apps": "+".join(_TORRENT_APPS),
            "home_ipset": "lists/ipset-ru-white.txt",
            "skip_pass": f"{DATA_DIR}/{TRY_PASS_LAST}",
        },
        program_rule=program_rule,
    )
    missing = [pool for pool in CATALOG_BY_POOL if not config.pools.get(pool)]
    if missing:
        raise ValueError(f"В каталоге автоподбора нет стратегий для {', '.join(missing)}")
    lines = config.text.splitlines()
    first_profile = next(i for i, line in enumerate(lines) if line.startswith(("--name=", "--filter-")))
    lines[first_profile:first_profile] = ["--ipset-ip=" + ",".join(_LOCAL_NETWORKS), "--new"]
    lines[:0] = [MARKER, f"--writable={DATA_DIR}"]

    return replace(config, text="\n".join(lines) + "\n")


def build_config(
    root: str | Path,
    *,
    program_rule: tuple[str, tuple[str, ...]] | None = None,
) -> NativeConfig:
    """Создаёт в user/orchestra только списки автоподбора. Базу и журнал ведёт сам движок."""
    config = _config(root, program_rule=program_rule)
    prepare_data(root)
    return config


def prepare_data(root: str | Path) -> None:
    """Сохранённый пресет может пережить переустановку программы или замену списков."""
    if not (Path(root) / "lists/ipset-ru-white.txt").is_file():
        raise FileNotFoundError("Не найден список сетей lists/ipset-ru-white.txt")
    folder = data_dir(root, create=True)
    write_lines(folder / SYSTEM_NAMES, _system_names())
    write_lines(folder / TRY_PASS_LAST, _skip_pass_names(Path(root) / "lists"))


def has_strategy(root: str | Path, pool: str, strategy: str) -> bool:
    # Старые строки SQLite остаются при замене каталога. Закрепление удалённого варианта никак не сработало бы.
    choices = _config(root).pools
    return any(item.strategy_id == strategy for item in choices.get(pool, ()))
