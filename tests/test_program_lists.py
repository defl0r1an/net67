"""Списки программ (--applist, zapret2 v1.0.9): объявление в пресете при добавлении профиля и текст условий."""
from __future__ import annotations

from pathlib import Path
import sys
import unittest

PROJECT_SRC = Path(__file__).resolve().parents[1] / "src"
if str(PROJECT_SRC) not in sys.path:
    sys.path.insert(0, str(PROJECT_SRC))

from profile.conditions_text import conditions_summary  # noqa: E402
from profile.parser import parse_preset_text  # noqa: E402
from profile.program_lists import (  # noqa: E402
    declared_program_lists,
    profile_program_lists,
    with_declared_program_lists,
)
from profile.serializer import serialize_preset  # noqa: E402

PRESET = """# Preset: probe
# BuiltinVersion: 1.0

--lua-init=@lua/zapret-lib.lua

--ctrack-disable=0
--ipcache-hostname=1

--blob=zero256:@bin/zero_256.bin

--wf-tcp-out=80,443

--name=Сайт
--filter-tcp=443
--hostlist=lists/probe.txt
--lua-desync=pass
"""

TEMPLATE = """--name=Tanki X UDP
--filter-udp=443-65535
--filter-applist=tankix
"""


class ProgramListTests(unittest.TestCase):
    def test_available_templates_and_two_additions_declare_one_list(self) -> None:
        from core.paths import AppPaths
        from profile.list_interpreter import build_profile_list_sources
        from profile.service import ProfilePresetService
        from profile.template_catalog import load_profile_templates

        paths = AppPaths(PROJECT_SRC, PROJECT_SRC)
        templates = load_profile_templates(paths, "winws2")
        previous = load_profile_templates(paths, "winws1")
        self.assertTrue(previous)
        self.assertFalse(any(profile_program_lists(item) for item in previous.values()))
        self.assertTrue(all(not segment.text.startswith("--name=")
                            for item in previous.values() for segment in item.segments))
        source = (PROJECT_SRC / "presets/builtin/winws2/Стандартный 1.txt").read_text(encoding="utf-8-sig")
        preset = parse_preset_text(source, engine="winws2")
        rows = build_profile_list_sources(tuple(preset.profiles), templates)
        games = [row for row in rows if "tankix" in profile_program_lists(row.profile)]
        self.assertEqual(len(games), 2)
        self.assertTrue(all("по имени программы" in row.resolved_display_name for row in games))
        self.assertTrue(any("QUIC для видео" in row.resolved_display_name for row in rows))
        service = ProfilePresetService.__new__(ProfilePresetService)
        service._engine = "winws2"
        service._load_profile_templates = lambda: templates
        for item in games:
            preset, key = service._append_template_profile_to_preset(preset, item.key)
            self.assertTrue(key)
        text = serialize_preset(preset)
        self.assertEqual(text.count("--applist=tankix:tankix.exe"), 1)
        self.assertEqual(text.count("--filter-applist=tankix"), 2)
        self.assertLess(text.index("--applist=tankix:"), text.index("--filter-applist=tankix"))

    def test_template_profile_brings_its_list_declaration_above_the_profiles(self) -> None:
        preset = parse_preset_text(PRESET, engine="winws2", source_name="probe.txt")
        template = parse_preset_text(TEMPLATE, engine="winws2").profiles[0]
        self.assertEqual(profile_program_lists(template), ("tankix",))

        updated, added = with_declared_program_lists(preset, template)

        self.assertEqual(added, ("--applist=tankix:tankix.exe",))
        lines = updated.preamble_lines
        # Перед фейками: объявление стоит в преамбуле, выше любого профиля, как требует движок.
        self.assertLess(lines.index("--applist=tankix:tankix.exe"), lines.index("--blob=zero256:@bin/zero_256.bin"))
        self.assertIn("--applist=tankix:tankix.exe", serialize_preset(updated))

    def test_declared_list_is_not_added_twice_and_unknown_list_is_not_invented(self) -> None:
        preset = parse_preset_text(PRESET.replace("--ipcache-hostname=1", "--ipcache-hostname=1\n--applist=tankix:other.exe"),
                                   engine="winws2", source_name="probe.txt")
        template = parse_preset_text(TEMPLATE, engine="winws2").profiles[0]
        self.assertEqual(with_declared_program_lists(preset, template)[1], ())
        self.assertEqual(declared_program_lists(preset.preamble_lines), {"tankix": ("other.exe",)})

        # winws2 сравнивает имена списков с учётом регистра (strcmp): «TankiX» — другой список, «tankix» нужен свой.
        other_case = parse_preset_text(PRESET.replace("--ipcache-hostname=1", "--ipcache-hostname=1\n--applist=TankiX:other.exe"),
                                       engine="winws2", source_name="probe.txt")
        self.assertEqual(with_declared_program_lists(other_case, template)[1], ("--applist=tankix:tankix.exe",))

        unknown = parse_preset_text(TEMPLATE.replace("tankix", "mygame"), engine="winws2").profiles[0]
        self.assertEqual(with_declared_program_lists(preset, unknown)[1], ())

    def test_file_list_is_kept_as_file(self) -> None:
        self.assertEqual(declared_program_lists(["--applist=games:@lists/games.txt"]), {"games": ("@lists/games.txt",)})

    def test_conditions_name_the_programs(self) -> None:
        text = conditions_summary(match_lines=("--filter-udp=443-65535", "--filter-applist=tankix"), match_summary="",
                                  filter_value="", in_range="", out_range="")
        self.assertIn("только программы: tankix", text)
        negated = conditions_summary(match_lines=("--filter-tcp=443", "--filter-applist=games", "--filter-applist-neg"),
                                     match_summary="", filter_value="", in_range="", out_range="")
        self.assertIn("кроме программ: games", negated)
