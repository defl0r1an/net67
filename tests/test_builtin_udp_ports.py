"""Широкий захват UDP не должен мешать продлению адреса и поиску устройств в локальной сети."""

from pathlib import Path
import re


def test_builtin_udp_filters_keep_local_protocols_out():
    from blockcheck.strategy_search.probe_profile import VOICE_PORT_FILTER

    root = Path(__file__).resolve().parents[1]
    presets = list((root / "src/presets/builtin/winws2").glob("*.txt"))
    assert presets
    filters = [("Подбор для звонков", VOICE_PORT_FILTER)]
    for path in [*presets, root / "lua/circular-config.txt"]:
        for line in path.read_text("utf-8-sig").splitlines():
            if match := re.fullmatch(r"--wf-udp(?:-in|-out)?=(.+)", line.strip()):
                filters.append((path.name, match[1]))
    for name, ports in filters:
        for term in ports.split(","):
            bounds = [int(value) for value in term.split("-")]
            for local in (67, 68, 137, 138, 546, 547, 1900, 5353, 5355):
                assert not bounds[0] <= local <= bounds[-1], (name, term, local)
