"""Автоподбор компилируется из поставляемых каталогов в отдельную папку, без запуска рабочего обхода."""

from __future__ import annotations

import re
import shlex
import shutil
from dataclasses import dataclass
from pathlib import Path

import pytest

from orchestra.native_pool import (
    DNS_FORGED_DROP_LINES, build_native_config, catalog_pool, lua_arg_value, program_rule_lines,
)
from orchestra.public import MARKER, build_config, is_native_config
from profile.preset_blob_declarations import declared_blobs
from profile.winws2_preset_source import WINWS2_LUA_INIT_LINES
from winws_runtime.runners.preset_runner_support import launch_args_from_preset_text

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Entry:
    strategy_id: str
    args: str
    label: str = ""
    is_composite: bool = False


@pytest.fixture
def installation(tmp_path):
    root = tmp_path / "Путь с пробелами и запятыми, апострофом '"
    for name in ("lua/circular-config.txt", "json/fakes_catalog.sqlite3", "lists/ipset-ru-white.txt"):
        output = root / name
        output.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(ROOT / name, output)
    shutil.copytree(ROOT / "src/profile/strategy_catalogs/winws2", root / "profile/strategy_catalogs/winws2")
    (root / "lists/discord.txt").write_text("discord.com # имя\nDiscord.com.\n192.168.10.1\n# лишнее\n", "utf-8")
    return root


def test_catalog_priority_and_duplicates():
    pool, skipped = catalog_pool("tls", [
        Entry("exp", "--lua-desync=multisplit:pos=3", "experimental"),
        Entry("low", "--lua-desync=multisplit:pos=2", "stock"),
        Entry("high", "--lua-desync=multisplit:pos=2", "recommended"),
        Entry("danger", "--lua-desync=fake:blob=x", "caution"),
        Entry("many", "--payload=tls_client_hello\n--lua-desync=fake\n--payload=http_req", is_composite=True),
        Entry("stock", "--lua-desync=multisplit:pos=4"),
        Entry("stable", "--lua-desync=multisplit:pos=1", "stable"),
        Entry("empty", "--lua-desync=fake:repeats=3"),
    ], lambda _: "")
    assert [(s.strategy_id, s.tier) for s in pool] == [("high", "r"), ("stable", "s"), ("stock", "k"), ("exp", "e")]
    reasons = {s.strategy_id: s.reason for s in skipped}
    assert reasons["danger"] == "caution"
    assert reasons["low"] == "повтор high"
    assert reasons["many"].startswith("составная")
    assert "blob" in reasons["empty"]


def test_multiple_instances_use_the_same_stable_id():
    pool, _ = catalog_pool("tls", [Entry(
        "syn", "--lua-desync=send:repeats=2:strategy=7 --lua-desync=syndata:blob=tls7:stier=s", "recommended",
    )], lambda _: "")
    assert pool[0].line() == (
        "--lua-desync=send:repeats=2:strategy=syn:stier=r --lua-desync=syndata:blob=tls7:strategy=syn:stier=r"
    )


def test_order_of_template_entries_does_not_change_learned_ids():
    header = "--filter-udp=443\n--lua-desync=circular_quality:key=unknown\n"
    a, b = "--lua-desync=send:repeats=2\n", "--lua-desync=send:repeats=3\n"
    first = build_native_config(header + a + b, {}, None).pools["unknown"]
    second = build_native_config(header + b + a, {}, None).pools["unknown"]
    assert len(first) == 2 and first == second[::-1]


@pytest.mark.parametrize("value", ["C:/a,b.sqlite", "C:/it's.sqlite"])
def test_invalid_lua_argument(value):
    with pytest.raises(ValueError):
        lua_arg_value(value)


def test_lua_argument_survives_spaces_and_colon():
    arg = lua_arg_value(r'C:\Тест 1\файл.sqlite')
    assert shlex.split(f"--lua-desync=orchestra:key=tls:db={arg}") == [
        r"--lua-desync=orchestra:key=tls:db=C\:/Тест 1/файл.sqlite",
    ]


def test_installed_config_uses_real_registry_and_catalogs(installation):
    config = build_config(installation)
    assert is_native_config(config.text)
    assert config.problems() == ()
    assert not any(name in config.text for name in ("hints=", "combined-detector", "circular_quality", "--debug="))
    lines = config.text.splitlines()
    assert [line for line in lines if line.startswith("--lua-init=")] == [
        *WINWS2_LUA_INIT_LINES, "--lua-init=orchestra=function()end",
    ]
    assert "--writable=user/orchestra" in lines and "user/lua/" not in config.text
    assert "--hostlist-exclude=user/orchestra/whitelist.txt" in lines
    assert all((ROOT / line.partition("@")[2]).is_file() for line in lines if line.startswith("--wf-raw-part=@"))
    for value in declared_blobs(config.text).values():
        if ":@" in value:
            assert (ROOT / value.partition(":@")[2]).is_file()
    assert config.pools["stun"] == config.pools["discord"]
    for key in ("tls", "http", "quic", "stun", "discord"):
        entries = config.pools[key]
        assert len(entries) > 10
        assert len(set(e.strategy_id for e in entries)) == len(entries)
        assert all(len(e.strategy_id.encode()) < 96 for e in entries)
        tiers = [e.tier for e in entries]
        assert tiers == sorted(tiers, key="rske".index)
    native = [line for line in lines if line.startswith("--lua-desync=orchestra:")]
    assert len(native) == len(config.pools)
    for line in native:
        for key in ("events=user/orchestra/events.jsonl", "db=user/orchestra/orchestra.sqlite", "quiet_apps=net67.exe",
                    "torrent_apps=qbittorrent.exe", "home_ipset=lists/ipset-ru-white.txt", "skip_pass=user/orchestra/skip-pass.txt",
                    "nld=2", "lock_successes=3", "unlock_fails=3"):
            assert key in line
    folder = installation / "user/orchestra"
    assert set(p.name for p in folder.iterdir()) == {"skip-pass.txt", "whitelist.txt"}
    assert (folder / "skip-pass.txt").read_text("utf-8").splitlines() == ["discord.com"]
    excluded = (folder / "whitelist.txt").read_text("utf-8").splitlines()
    assert "localhost" in excluded and "vesta.web.telegram.org" in excluded and "web.telegram.org" not in excluded
    before = (folder / "skip-pass.txt").stat().st_mtime_ns
    assert build_config(installation).text == config.text
    assert (folder / "skip-pass.txt").stat().st_mtime_ns == before


def test_safety_and_voice_profiles(installation):
    config = build_config(installation)
    sections = config.text.split("\n--new\n")
    assert "--ipset-ip=" in sections[0] and "192.168.0.0/16" in sections[0] and "fc00::/7" in sections[0]
    assert "--lua-desync=" not in sections[0]
    for ports in re.findall(r"--wf-udp-(?:out|in)=(.+)", sections[0]):
        for interval in ports.split(","):
            start, end = int(interval.split("-")[0]), int(interval.split("-")[-1])
            assert not any(start <= port <= end for port in (67, 68, 137, 138, 546, 547, 1900, 5353, 5355))
    for key in ("discord", "stun"):
        section = next(s for s in sections if f"--filter-l7={key}\n" in s)
        assert "--filter-udp=" not in section and f":key={key}:" in section
    dns = next(s for s in sections if "--filter-l7=dns" in s)
    assert dns.splitlines()[-2:] == list(DNS_FORGED_DROP_LINES)


@pytest.mark.parametrize("mode", ["only", "skip"])
def test_program_rule_before_native_profiles(installation, mode):
    config = build_config(installation, program_rule=(mode, ("Steam.exe", "Мой браузер.exe")))
    args = launch_args_from_preset_text(config.text)
    declaration = args.index(f"--applist=net67_{mode}:Steam.exe,Мой браузер.exe")
    rule = args.index(f"--filter-applist=net67_{mode}")
    local = next(i for i, arg in enumerate(args) if arg.startswith("--ipset-ip="))
    assert declaration < local < rule < args.index("--filter-tcp=443")
    assert ("--filter-applist-neg" in args) == (mode == "only")
    assert ("--filter-app-status=unknown" in args) == (mode == "only")


@pytest.mark.parametrize("mode,names", [
    ("only", []), ("unknown", ["steam.exe"]), ("only", ["a,b.exe"]), ("skip", ["../tmp.exe"]),
    ("skip", ["a.exe --filter.exe"]), ("skip", ["a\n--new.exe"]), ("only", "steam.exe"),
])
def test_bad_program_rule_never_widens_scope(mode, names):
    with pytest.raises(ValueError):
        program_rule_lines(mode, names)


def test_broken_catalog_does_not_silently_enable_an_empty_pool(installation):
    (installation / "profile/strategy_catalogs/winws2/voice.txt").unlink()
    with pytest.raises(ValueError, match="discord"):
        build_config(installation)
    assert not (installation / "user").exists()


def test_runtime_marker_requires_the_real_profile():
    line = "--lua-desync=orchestra:key=tls"
    assert is_native_config(f"\ufeff{MARKER}\r\n{line}\n")
    assert not is_native_config(f"# preset\n{line}\n")
    assert not is_native_config(f"{MARKER}\n# {line}\n")
    assert not is_native_config(f"{MARKER}\n--lua-desync=circular:key=tls\n")


def test_missing_service_lists_are_restored_even_when_the_preset_was_already_created(installation):
    from orchestra.public import prepare_data

    build_config(installation)
    folder = installation / "user/orchestra"
    (folder / "whitelist.txt").unlink()
    (installation / "lists/discord.txt").write_text("another.test\n", "utf-8")
    (folder / "events.jsonl").write_text("{}", "utf-8")
    prepare_data(installation)
    assert "localhost" in (folder / "whitelist.txt").read_text("utf-8")
    assert (folder / "skip-pass.txt").read_text("utf-8") == "another.test\n"
    assert (folder / "events.jsonl").read_text("utf-8") == "{}"


def test_invalid_catalog_tags_never_turn_into_arguments():
    entries = [Entry(name, "--lua-desync=send") for name in ("bad:id", "x" * 96, "x --new", "")]
    pool, skipped = catalog_pool("tls", entries, lambda _: "")
    assert not pool and len(skipped) == len(entries)


def test_local_ipset_preserves_tunnel_addresses_and_leaves_public_sites_to_the_engine(installation):
    import ipaddress

    config = build_config(installation)
    rule = next(line for line in config.text.splitlines() if line.startswith("--ipset-ip="))
    networks = [ipaddress.ip_network(text) for text in rule.partition("=")[2].split(",")]
    for ip in ("127.0.0.1", "192.168.10.2", "100.127.255.255", "198.18.0.1", "198.19.255.255", "fc00::1", "fe80::a"):
        assert any(ipaddress.ip_address(ip) in subnet for subnet in networks)
    for ip in ("1.1.1.1", "100.128.0.1", "198.20.0.1", "2001:4860:4860::8888"):
        assert not any(ipaddress.ip_address(ip) in subnet for subnet in networks)


def test_all_handlers_of_the_shipped_pool_are_declared(installation):
    config = build_config(installation)
    names = set(re.findall(r"--lua-desync=([A-Za-z0-9_]+)", config.text))
    lua = "\n".join((ROOT / path).read_text("utf-8") for path in re.findall(r"--lua-init=@(lua/\S+)", config.text))
    lua += "\n" + "\n".join(re.findall(r"--lua-init=([^@\n]+)", config.text))
    missing = {name for name in names if not re.search(rf"(?:function\s+{name}\s*\(|\b{name}\s*=)", lua)}
    assert not missing


def test_selection_survives_startup_migration_and_presets_reopening(installation, monkeypatch):
    from app.feature_facades.presets import PresetsFeature
    from config import runtime_layout
    from core.paths import AppPaths
    from settings.mode import ENGINE_WINWS2, ZAPRET2_MODE

    monkeypatch.setattr(runtime_layout, "APPLICATION_PATHS", runtime_layout.ApplicationPaths.from_root(installation))
    paths = AppPaths(user_root=installation, local_root=installation)
    dirs = paths.engine_paths(ENGINE_WINWS2).ensure_directories()
    dirs.builtin_presets_dir.mkdir(exist_ok=True, parents=True)
    (dirs.builtin_presets_dir / "base.txt").write_text("--wf-tcp-out=443\n", encoding="utf-8")
    first = PresetsFeature.create(paths)
    first.activate_preset_file(ZAPRET2_MODE, "base.txt")
    args = dict(mode="only", programs=("Клиент.exe", "Chrome.exe"))
    name = first.prepare_native_preset(**args)
    assert first.get_selected_source_preset_file_name(ZAPRET2_MODE) == "base.txt"
    first.activate_preset_file(ZAPRET2_MODE, name)

    again = PresetsFeature.create(paths)
    result = again.migrate_user_presets_to_save_contract(ZAPRET2_MODE)
    assert not result.failed and not result.migrated
    assert again.get_selected_source_preset_file_name(ZAPRET2_MODE) == name
    assert again.prepare_native_preset(**args) == name
    assert len(list(paths.engine_paths(ENGINE_WINWS2).user_presets_dir.glob("*.txt"))) == 1
