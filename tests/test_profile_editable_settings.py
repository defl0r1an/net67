import unittest


class ProfileEditableSettingsTests(unittest.TestCase):
    def test_ranges_without_list_file_survive_editor_round_trip(self) -> None:
        from dataclasses import replace
        from profile.editable_settings import (
            read_editable_profile_settings, with_editable_profile_settings, new_profile_insert_index,
        )
        from profile.parser import parse_preset_text
        from profile.serializer import serialize_preset

        for condition in ("--filter-applist=tankix", "--hostlist-domains=test.example", ""):
            with self.subTest(condition=condition):
                source = (
                    "--wf-tcp-out=443\n--applist=tankix:tankix.exe\n"
                    f"--name=Тест\n--filter-tcp=443\n{condition}\n--out-range=-d8\n--lua-desync=pass\n"
                )
                preset = parse_preset_text(source, engine="winws2", source_name="test.txt")
                self.assertEqual(new_profile_insert_index(preset), int(bool(condition)))
                original = read_editable_profile_settings(preset.profiles[0])
                self.assertFalse(original.filter_editable)
                updated = with_editable_profile_settings(preset, 0, replace(original, out_range="-d4"))
                text = serialize_preset(updated)
                self.assertIn("--out-range=-d4", text)
                self.assertIn(condition, text)
                self.assertIn("--applist=tankix:tankix.exe", text)

    def test_ipset_filter_preserves_explicit_file_name(self) -> None:
        from profile.editable_settings import normalize_filter_value

        self.assertEqual(
            normalize_filter_value("lists/cloudflare-ipset.txt", "ipset"),
            "lists/cloudflare-ipset.txt",
        )
        self.assertEqual(
            normalize_filter_value("lists/youtube.txt", "ipset"),
            "lists/youtube.txt",
        )

    def test_hostlist_filter_preserves_explicit_ipset_prefixed_file_name(self) -> None:
        from profile.editable_settings import normalize_filter_value

        self.assertEqual(
            normalize_filter_value("lists/ipset-youtube.txt", "hostlist"),
            "lists/ipset-youtube.txt",
        )
        self.assertEqual(
            normalize_filter_value("lists/ipset-all.txt", "hostlist"),
            "lists/ipset-all.txt",
        )

    def test_ipset_filter_preserves_explicit_other_file_name(self) -> None:
        from profile.editable_settings import normalize_filter_value

        self.assertEqual(
            normalize_filter_value("lists/other.txt", "ipset"),
            "lists/other.txt",
        )

    def test_exclude_filter_preserves_explicit_file_names(self) -> None:
        from profile.editable_settings import normalize_filter_value

        self.assertEqual(
            normalize_filter_value("lists/netrogat.txt", "ipset", filter_role="exclude"),
            "lists/netrogat.txt",
        )
        self.assertEqual(
            normalize_filter_value("lists/custom-exclude.txt", "hostlist", filter_role="exclude"),
            "lists/custom-exclude.txt",
        )
        self.assertEqual(
            normalize_filter_value(
                "lists/ipset-ru.txt,lists/ipset-dns.txt,lists/ipset-exclude.txt",
                "hostlist",
                filter_role="exclude",
            ),
            "lists/ipset-ru.txt,lists/ipset-dns.txt,lists/ipset-exclude.txt",
        )

    def test_file_filter_value_rejects_domain_without_list_extension(self) -> None:
        from profile.editable_settings import filter_value_is_file_reference

        self.assertTrue(filter_value_is_file_reference("lists/ipset-discord.txt"))
        self.assertTrue(filter_value_is_file_reference("ipset-discord.txt"))
        self.assertFalse(filter_value_is_file_reference("discord.com"))


if __name__ == "__main__":
    unittest.main()
