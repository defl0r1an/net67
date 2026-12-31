from __future__ import annotations

import unittest
from unittest.mock import patch

from dns import runtime, winapi
from dns.adapters import DnsAdapter
from dns.address_migration import migrate_outdated_dns_addresses
from dns.dns_providers import DNS_PROVIDERS, doh_templates
from dns.state import DnsState

ETH = "{00000000-0000-0000-0000-000000000009}"
WIFI = "{00000000-0000-0000-0000-000000000012}"


class _FakeWinApi:
    def __init__(self, *, doh: bool = False, fail: set[str] = frozenset()) -> None:
        self.doh = doh
        self.fail = set(fail)
        self.writes: list[tuple[str, tuple[str, ...], bool, object]] = []
        self.flushes = 0

    def write_dns(self, guid, servers, *, ipv6, doh_templates=None):
        if guid in self.fail:
            raise winapi.DnsWinApiError("SetInterfaceDnsSettings: ошибка Windows 5 — Отказано в доступе.")
        self.writes.append((guid, tuple(servers), ipv6, doh_templates))

    def flush_resolver_cache(self):
        self.flushes += 1
        return True

    def is_doh_supported(self):
        return self.doh

    def patches(self):
        return [
            patch.object(winapi, name, getattr(self, name))
            for name in ("write_dns", "flush_resolver_cache", "is_doh_supported")
        ]


KNOWN = DnsState(
    adapters=(
        DnsAdapter(ETH, "Ethernet", "", "ethernet", True, True),
        DnsAdapter(WIFI, "Беспроводная сеть", "", "wifi", True, False),
    )
)


class DnsRuntimeTests(unittest.TestCase):
    def _run(self, fake: _FakeWinApi, func, *args, custom_servers=(), reach=None):
        patchers = [
            *fake.patches(),
            patch.object(runtime, "check_servers", return_value=reach or runtime.check_servers([], [], None)),
            patch.object(runtime, "load_state", return_value=KNOWN),
            patch.object(runtime, "load_custom_servers", return_value=list(custom_servers)),
        ]
        for item in patchers:
            item.start()
            self.addCleanup(item.stop)
        return func(*args)

    def test_unreachable_server_does_not_change_adapters(self) -> None:
        from dns.reachability import ServerReach

        fake = _FakeWinApi()
        result = self._run(fake, runtime.apply_dns, [ETH], ["1.1.1.1"], [], reach=ServerReach(blocked="DNS не изменён"))
        self.assertFalse(result.success)
        self.assertEqual((fake.writes, fake.flushes), ([], 0))
        self.assertEqual(result.message, "DNS не изменён")

    def test_missing_doh_is_reported_after_plain_dns_is_applied(self) -> None:
        from dns.reachability import ServerReach

        fake = _FakeWinApi(doh=True)
        result = self._run(fake, runtime.apply_dns, [ETH], ["1.1.1.1"], [], reach=ServerReach(doh_closed=True))
        self.assertTrue(result.success)
        self.assertTrue(fake.writes)
        self.assertIn("без шифрования", result.warning)

    def test_geohide_worker_applies_only_reachable_addresses_from_its_own_tile(self) -> None:
        from unittest.mock import Mock

        from dns import commands, reachability
        from dns.dns_providers import find_provider_by_address, provider_ipv4
        from dns.page_plans import find_provider_for_dns
        from dns.page_workers import DnsApplyWorker
        from dns.state import DnsCommandResult

        fake = _FakeWinApi(doh=True)
        for item in fake.patches():
            item.start()
            self.addCleanup(item.stop)
        for name in ("GeoHide", "GeoHide EU", "GeoHide US"):
            data = DNS_PROVIDERS["Для ИИ"][name]
            backup = data["spare_ipv4"][0]
            start = Mock(return_value=DnsCommandResult(success=True))
            worker = DnsApplyWorker(
                1, action="provider", adapters=[ETH], name=name, data=data,
                apply_dns=commands.apply_dns, reset_to_auto=Mock(), load_state=lambda: KNOWN,
                start_local_proxy=start, stop_local_proxy_if_unused=Mock(),
            )
            answers = {ip: reachability._Answers(ip == backup, ip == backup) for ip in provider_ipv4(data)}
            with (
                self.subTest(provider=name),
                patch.object(runtime, "load_state", return_value=KNOWN),
                patch.object(runtime, "load_custom_servers", return_value=[]),
                patch.object(runtime, "_remember_dns_before_local_proxy"),
                patch.object(reachability, "_answers", side_effect=lambda ip, _: answers[ip]),
            ):
                fake.writes.clear()
                self.assertEqual(worker._run_apply()["plan"].success_count, 1)
                self.assertEqual(fake.writes[0][1], (backup,))
                self.assertEqual(fake.writes[0][3][backup], data["doh"])
                self.assertEqual(find_provider_by_address(backup)[1], name)
                self.assertEqual(find_provider_for_dns(DNS_PROVIDERS, (backup,), ()), name)
                answers[backup] = reachability._Answers(False, False)
                fake.writes.clear()
                self.assertEqual(worker._run_apply()["plan"].success_count, 0)
                self.assertEqual(fake.writes, [])
                worker._proxy_mode = "doh"
                start.return_value = DnsCommandResult(success=False, message="нет ответа")
                failed = worker._run_apply()["plan"]
                self.assertEqual(failed.success_count, 0)
                self.assertNotIn("поставлен обычным адресом", failed.warning)
                self.assertEqual(fake.writes, [])
                start.return_value = DnsCommandResult(success=True)
                self.assertEqual(worker._run_apply()["plan"].success_count, 1)
                self.assertEqual(fake.writes[0][1], ("127.0.0.1",))
                self.assertEqual(len(start.call_args.kwargs["upstreams"]), len(answers))

    def test_apply_writes_both_families_then_flushes_cache(self) -> None:
        fake = _FakeWinApi()

        result = self._run(fake, runtime.apply_dns, [ETH, WIFI, ETH], ["1.1.1.1", "1.0.0.1"], [])

        self.assertEqual(
            fake.writes,
            [
                (ETH, ("1.1.1.1", "1.0.0.1"), False, None),
                (ETH, (), True, None),
                (WIFI, ("1.1.1.1", "1.0.0.1"), False, None),
                (WIFI, (), True, None),
            ],
        )
        self.assertEqual(fake.flushes, 1)
        self.assertTrue(result.success)
        self.assertEqual((result.affected_count, result.total_count), (2, 2))

    def test_windows_11_gets_doh_templates_for_known_servers(self) -> None:
        fake = _FakeWinApi(doh=True)

        self._run(fake, runtime.reset_to_auto, [ETH])

        self.assertEqual([write[1] for write in fake.writes], [(), ()])
        self.assertEqual(fake.writes[0][3], doh_templates())

    def test_custom_server_addresses_get_their_own_doh_template(self) -> None:
        fake = _FakeWinApi(doh=True)
        custom = [
            {"id": "a", "name": "Мой", "ipv4": ["203.0.113.5"], "ipv6": ["2001:db8::5"], "doh": "https://dns.example.com/dns-query"},
            {"id": "b", "name": "Без шифрования", "ipv4": ["203.0.113.9"], "ipv6": [], "doh": ""},
            # Свой сервер с адресом сервера программы шаблон программы не перебивает.
            {"id": "c", "name": "Подмена", "ipv4": ["1.1.1.1"], "ipv6": [], "doh": "https://other.example/dns-query"},
        ]

        self._run(fake, runtime.apply_dns, [ETH], ["203.0.113.5"], ["2001:db8::5"], custom_servers=custom)

        templates = fake.writes[0][3]
        self.assertEqual(templates["203.0.113.5"], "https://dns.example.com/dns-query")
        self.assertEqual(templates["2001:db8::5"], "https://dns.example.com/dns-query")
        self.assertNotIn("203.0.113.9", templates)
        self.assertEqual(templates["1.1.1.1"], doh_templates()["1.1.1.1"])
        self.assertEqual(fake.writes[1][3], templates)

    def test_windows_without_doh_gets_no_templates_even_for_custom_servers(self) -> None:
        fake = _FakeWinApi(doh=False)
        custom = [{"id": "a", "name": "Мой", "ipv4": ["203.0.113.5"], "ipv6": [], "doh": "https://dns.example.com/dns-query"}]

        self._run(fake, runtime.apply_dns, [ETH], ["203.0.113.5"], [], custom_servers=custom)

        self.assertIsNone(fake.writes[0][3])

    def test_state_carries_custom_servers_from_settings(self) -> None:
        custom = [{"id": "a", "name": "Мой", "ipv4": ["203.0.113.5"], "ipv6": [], "doh": ""}]
        route = type("Route", (), {"has_ipv6": False})()
        with patch.object(winapi, "list_interfaces", return_value=[]), patch.object(
            winapi, "internet_route", return_value=route
        ), patch.object(winapi, "is_doh_supported", return_value=True), patch(
            "settings.store.get_custom_dns_servers", return_value=custom
        ):
            state = runtime.load_state()

        self.assertEqual(state.custom_servers, tuple(custom))

    def test_unreadable_settings_give_no_custom_servers(self) -> None:
        with patch("settings.store.get_custom_dns_servers", side_effect=OSError("файл настроек занят")), patch.object(
            runtime, "log"
        ):
            self.assertEqual(runtime.load_custom_servers(), [])

    def test_failed_adapter_is_reported_by_name(self) -> None:
        fake = _FakeWinApi(fail={WIFI})

        result = self._run(fake, runtime.apply_dns, [ETH, WIFI], ["9.9.9.9"], ["2620:fe::fe"])

        self.assertFalse(result.success)
        self.assertEqual((result.affected_count, result.total_count), (1, 2))
        self.assertIn("«Беспроводная сеть»: SetInterfaceDnsSettings: ошибка Windows 5", result.message)

    def test_unknown_adapter_is_never_written(self) -> None:
        # Windows молча принимает любой GUID и заводит под него ветку реестра.
        fake = _FakeWinApi()
        ghost = "{00000000-0000-0000-0000-000000000000}"

        result = self._run(fake, runtime.apply_dns, [ghost], ["1.1.1.1"], [])

        self.assertEqual(fake.writes, [])
        self.assertEqual(fake.flushes, 0)
        self.assertFalse(result.success)
        self.assertIn("не найден", result.message)

    def test_warmed_state_is_given_out_once(self) -> None:
        state = DnsState()
        with patch.object(runtime, "load_state", return_value=state):
            runtime.warm_state()

        self.assertIs(runtime.consume_warmed_state(), state)
        self.assertIsNone(runtime.consume_warmed_state())

    def test_migration_replaces_only_outdated_static_addresses(self) -> None:
        fake = _FakeWinApi()
        adapters = (
            DnsAdapter(ETH, "Ethernet", "", "ethernet", True, True, static_ipv4=("84.21.189.133", "64.188.98.242"), static_ipv6=("2a12:bec4:1460:d5::2",)),
            DnsAdapter(WIFI, "Wi-Fi", "", "wifi", True, False, static_ipv4=("1.1.1.1",)),
        )

        with patch.object(runtime, "adapters_with_static_dns", return_value=adapters):
            changes = self._run(fake, migrate_outdated_dns_addresses)

        # dns.malw.link не отвечает: IPv4 ведёт на GeoHide, у которого нет IPv6,
        # поэтому IPv6 убирается — пустой список значит «автоматические DNS».
        self.assertEqual(
            fake.writes,
            [
                (ETH, ("193.233.112.67", "193.233.112.68"), False, None),
                (ETH, (), True, None),
            ],
        )
        self.assertEqual(len(changes), 2)
        self.assertEqual(fake.flushes, 1)


class DnsProviderCatalogTests(unittest.TestCase):
    def test_every_provider_with_doh_has_templates_for_all_addresses(self) -> None:
        templates = doh_templates()
        for group in DNS_PROVIDERS.values():
            for name, data in group.items():
                for address in (*data["ipv4"], *data["ipv6"]):
                    with self.subTest(provider=name, address=address):
                        if data.get("doh"):
                            self.assertEqual(templates[address], data["doh"])
                        else:
                            # У сервера без DoH шаблона нет: Windows не шифрует запросы к нему.
                            self.assertNotIn(address, templates)

    def test_hosts_dns_services_are_available_as_dns_servers(self) -> None:
        ai = DNS_PROVIDERS["Для ИИ"]

        self.assertEqual(ai["AstraCat"]["ipv4"], ["135.106.217.200", "135.106.197.22"])
        self.assertEqual(ai["GeoHide"]["ipv4"], ["193.233.112.67", "193.233.112.68"])
        # Узлы GeoHide и вернувшийся Malw.link (проверено с win10 2026-10-20).
        self.assertEqual(ai["GeoHide EU"]["ipv4"], ["5.175.161.3", "5.175.161.40"])
        self.assertEqual(ai["GeoHide US"]["ipv4"], ["192.255.159.241"])
        self.assertEqual(ai["GeoHide US"]["spare_ipv4"], ["107.175.76.134"])
        self.assertEqual(ai["Malw.link"]["ipv4"], ["179.254.166.171", "164.5.224.81"])
        self.assertEqual(ai["Bezmezhau"]["doh"], "https://dns.bezmezhau.com/dns-query")
        # Серверы, которые перестали отвечать, из списка убраны.
        self.assertNotIn("Xbox DNS (old)", ai)
        # Xbox DNS закрыл сервисы ИИ и отвечает на них пустым адресом.
        self.assertNotIn("Xbox DNS", ai)
        self.assertNotIn("Xbox DNS v2", ai)
        self.assertNotIn("dns.malw.link", ai)


if __name__ == "__main__":
    unittest.main()
