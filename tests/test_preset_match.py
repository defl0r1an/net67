"""Какой профиль движок берёт для сайта: пресет проходится по правилу dp_match из nfq2/desync.c."""

from __future__ import annotations

import os
import tempfile
import unittest

from blockcheck.preset_match import first_profile_for


def _lists(**files: str) -> str:
    root = tempfile.mkdtemp()
    for name, text in files.items():
        with open(os.path.join(root, name.replace("__", ".")), "w", encoding="utf-8") as target:
            target.write(text)
    return root


PRESET = """--wf-tcp-out=80,443
--new
--name=Исключения айпи (RU сайты)
--filter-tcp=80,443-65535
--ipset=lists/ipset-ru.txt
--lua-desync=pass
--new
--name=Общий
--filter-tcp=443
--hostlist=lists/general.txt
--lua-desync=fake:blob=fake_default_tls
--new
--filter-tcp=443
--hostlist-domains=castingcall.club
--lua-desync=multisplit
--new
--name=Все сайты (айпи)
--filter-tcp=80,443-65535
--ipset-exclude=lists/ipset-ru.txt
--lua-desync=fake
"""


class PresetMatchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.lists = _lists(**{"ipset-ru__txt": "77.88.0.0/18\n", "general__txt": "club\n!example.club\n"})

    def test_profile_above_that_catches_the_site_is_named_with_the_reason(self) -> None:
        hit = first_profile_for(PRESET, "www.castingcall.club", ["104.21.32.151"], lists_dir=self.lists)
        self.assertEqual((hit.number, hit.title, hit.own), (2, "Общий", False))
        self.assertIn("www.castingcall.club есть в его списке general.txt", hit.reason)

    def test_program_filter_does_not_claim_a_browser_or_blockcheck_request(self) -> None:
        from blockcheck.preset_match import https_profile_matches
        from profile.parser import parse_preset_text

        for condition in ("--filter-applist=tankix", "--filter-app-status=unknown"):
            with self.subTest(condition=condition):
                source = (
                    "--wf-tcp-out=443\n--applist=tankix:tankix.exe\n"
                    f"--name=Игра\n--filter-tcp=80,443-65535\n{condition}\n--lua-desync=pass\n--new\n"
                    "--name=Сайт\n--filter-tcp=443\n--hostlist-domains=test.club\n--lua-desync=fake\n"
                )
                hit = first_profile_for(source, "test.club", ["192.0.2.1"], lists_dir=self.lists)
                self.assertEqual(hit.title, "Сайт")
                preset = parse_preset_text(source, engine="winws2", source_name="test.txt")
                [match] = https_profile_matches(preset, [("test.club", "192.0.2.1")], lists_dir=self.lists)
                self.assertEqual(match[0].display_name, "Сайт")

    def test_inverted_program_list_is_not_limited_to_the_named_program(self) -> None:
        from profile.match_filters import is_program_scoped

        self.assertFalse(is_program_scoped(["--filter-applist=games", "--filter-applist-neg"]))
        self.assertTrue(is_program_scoped(["--filter-applist=games", "--filter-applist-neg=0"]))

    def test_exception_in_the_list_lets_the_site_reach_its_own_profile(self) -> None:
        lists = _lists(**{"ipset-ru__txt": "77.88.0.0/18\n", "general__txt": "club\n!castingcall.club\n"})
        hit = first_profile_for(PRESET, "www.castingcall.club", ["104.21.32.151"], lists_dir=lists)
        self.assertEqual(hit.number, 3)
        self.assertTrue(hit.own)

    def test_address_lists_include_and_exclude(self) -> None:
        # Российский адрес — в первом профиле по списку адресов; «Все сайты (айпи)» его исключает.
        hit = first_profile_for(PRESET, "ya.ru", ["77.88.21.3"], lists_dir=self.lists)
        self.assertEqual((hit.number, hit.reason), (1, "адрес 77.88.21.3 есть в его списке адресов"))
        hit = first_profile_for(PRESET.replace("--ipset=lists/ipset-ru.txt", "--ipset=lists/none.txt"), "ya.ru", ["77.88.21.3"], lists_dir=self.lists)
        self.assertIsNone(hit)

    def test_profile_without_lists_takes_everything_except_its_exclusions(self) -> None:
        hit = first_profile_for(PRESET, "discord.com", ["162.159.137.232"], lists_dir=self.lists)
        self.assertEqual(hit.number, 4)
        self.assertIn("кроме адресов из своих исключений", hit.reason)

    def test_disabled_udp_and_l7_profiles_are_skipped(self) -> None:
        preset = """--new
--name=Выключен
--skip
--filter-tcp=443
--lua-desync=fake
--new
--name=QUIC
--filter-udp=443
--lua-desync=fake
--new
--name=Только QUIC по L7
--filter-l7=quic
--lua-desync=fake
--new
--name=Последний
--lua-desync=fake
"""
        hit = first_profile_for(preset, "x.com", ["1.1.1.1"], lists_dir=self.lists)
        self.assertEqual((hit.number, hit.title), (4, "Последний"))

    def test_auto_hostlist_takes_the_site_once_the_name_is_known(self) -> None:
        preset = "--new\n--name=Авто\n--filter-tcp=443\n--hostlist-auto=lists/autohostlist.txt\n--lua-desync=fake\n"
        hit = first_profile_for(preset, "x.com", [], lists_dir=self.lists)
        self.assertIn("автосписок", hit.reason)

    def test_protocol_and_port_follow_the_actual_search(self) -> None:
        preset = "--new\n--name=HTTPS\n--filter-tcp=443\n--filter-l7=tls\n--lua-desync=fake\n"
        preset += "--new\n--name=HTTP\n--filter-tcp=80\n--filter-l7=http\n--lua-desync=fake\n"
        preset += "--new\n--name=QUIC\n--filter-udp=443\n--filter-l7=quic\n--lua-desync=fake\n"
        for protocol, port, number in (("tls", 443, 1), ("http", 80, 2), ("quic", 443, 3)):
            with self.subTest(protocol=protocol):
                hit = first_profile_for(preset, "x.com", [], lists_dir=self.lists, port=port, protocol=protocol)
                self.assertEqual(hit.number, number)


if __name__ == "__main__":
    unittest.main()
