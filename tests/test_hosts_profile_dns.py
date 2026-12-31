"""Свежие посредники профиля hosts — у DNS-сервера самого профиля (hosts.profile_dns)."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from hosts import profile_dns
from utils.dns_wire import TYPE_A


def _answer(values=(), answered=True):
    return SimpleNamespace(answered=answered, values=lambda _rtype: list(values))


class ProfileDnsTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        self.start_patch = patch.object(profile_dns, "_found", {})
        self.start_patch.start()
        self.addCleanup(self.start_patch.stop)

    def test_one_search_per_silent_provider_even_during_a_parallel_refresh(self):
        from concurrent.futures import ThreadPoolExecutor
        from unittest.mock import Mock, patch
        query = Mock(return_value=_answer(answered=False))
        dns = Mock(return_value=["1.1.1.1"])

        def lookup(n):
            return profile_dns.ask_profile("zapret_dns", f"site{n}.example", query=query, host_addresses=dns)

        with ThreadPoolExecutor(max_workers=8) as pool:
            self.assertEqual(list(pool.map(lookup, range(55))), [None] * 55)
        self.assertEqual(query.call_count, 1)
        self.assertEqual(dns.call_count, 1)
        query.return_value = _answer(["9.9.9.9"])
        with patch.object(profile_dns, "SERVER_KEPT_S", -1):
            self.assertEqual(lookup(56), ["9.9.9.9"])
        self.assertEqual(query.call_count, 2)

    def test_endpoint_cache_never_shares_name_answers_and_handles_endpoint_loss(self):
        addresses = ["1.1.1.1"]
        calls = []

        def dns(_name):
            return list(addresses)

        def query(address, host, rtype, **kwargs):
            calls.append((address, host))
            if address not in addresses:
                raise TimeoutError
            return _answer([address] if host != "empty.example" else [])

        def lookup(host):
            return profile_dns.ask_profile("zapret_dns", host, query=query, host_addresses=dns)

        self.assertEqual(lookup("first.example"), ["1.1.1.1"])
        self.assertEqual(lookup("empty.example"), [])
        addresses[:] = ["8.8.8.8"]
        self.assertEqual(lookup("other.example"), ["8.8.8.8"])
        self.assertEqual(len(calls), 4)

    def test_dns_error_does_not_release_a_relay_or_silence_a_different_host(self):
        from utils.dns_wire import DnsQueryResult

        def lookup(host):
            return profile_dns.ask_profile("zapret_dns", host, query=query, host_addresses=endpoints)

        def endpoints(_host):
            return ["1.1.1.1"]

        def query(address, host, rtype, **kwargs):
            if host == "next.example":
                return _answer(["9.9.9.9"])
            return failure

        for failure in (DnsQueryResult("error", rcode=2), DnsQueryResult("error", rcode=5),
                        DnsQueryResult("ok", rcode=0, truncated=True)):
            with self.subTest(failure=failure):
                self.assertIsNone(lookup("error.example"))
                self.assertEqual(lookup("next.example"), ["9.9.9.9"])

    def test_empty_a_answer_does_not_prove_a_missing_ipv6_address(self):
        reply = profile_dns.ask_profile(
            "zapret_dns", "example.com", True, host_addresses=lambda _name: ["1.1.1.1"],
            query=lambda _address, _host, rtype, **kwargs: _answer(answered=rtype == TYPE_A),
        )
        self.assertIsNone(reply)

    def test_every_profile_server_is_in_the_dns_list_with_a_doh_template(self) -> None:
        for profile_id in profile_dns.PROFILE_SERVERS:
            with self.subTest(profile=profile_id):
                self.assertIsNotNone(profile_dns._server(profile_id))

    def test_profile_without_a_server_is_not_asked(self) -> None:
        self.assertIsNone(profile_dns.ask_profile("xbox_dns", "chatgpt.com", query=lambda *a, **k: self.fail("спрашивать некого")))
        self.assertFalse(profile_dns.has_server("xbox_dns"))
        self.assertTrue(profile_dns.has_server("comss_dns"))

    def test_doh_name_address_is_asked_first_with_the_doh_name_for_tls(self) -> None:
        asked: list[tuple] = []

        def query(address, host, rtype, *, tls_host, port, path, timeout_s):
            asked.append((address, host, rtype, tls_host, path))
            return _answer(["157.22.178.170", "206.223.246.75"])

        found = profile_dns.ask_profile("comss_dns", "chatgpt.com", query=query, host_addresses=lambda _name: ["195.133.25.16"])

        self.assertEqual(found, ["157.22.178.170", "206.223.246.75"])
        self.assertEqual(asked, [("195.133.25.16", "chatgpt.com", TYPE_A, "dns.comss.one", "/dns-query")])

    def test_next_address_is_tried_when_one_is_silent(self) -> None:
        def query(address, host, rtype, **_kwargs):
            if address == "10.0.0.1":
                raise OSError("timed out")
            return _answer(["7.7.7.1"])

        found = profile_dns.ask_profile("geohide", "gemini.google.com", query=query, host_addresses=lambda _name: ["10.0.0.1"])

        self.assertEqual(found, ["7.7.7.1"])

    def test_geohide_can_reach_its_spare_without_a_system_dns_answer(self) -> None:
        from dns.dns_providers import DNS_PROVIDERS

        backup = DNS_PROVIDERS["Для ИИ"]["GeoHide"]["spare_ipv4"][0]

        def query(address, host, rtype, *, tls_host, port, path, timeout_s):
            if address == backup and (tls_host, port, path) == ("geohide.ru", 443, "/dns-query"):
                return _answer(["7.7.7.1"])
            raise TimeoutError

        answer = profile_dns.ask_profile("geohide", "example.com", query=query, host_addresses=lambda _: [])
        self.assertEqual(answer, ["7.7.7.1"])

    def test_geohide_reuses_authenticated_dot_endpoint_but_not_its_answers(self) -> None:
        from unittest.mock import Mock, patch

        from dns.dns_providers import DNS_PROVIDERS
        from utils.dns_wire import TYPE_AAAA

        backups = DNS_PROVIDERS["Для ИИ"]["GeoHide"]["spare_ipv4"]
        resolve = Mock(return_value=[])

        def secure(address, host, rtype, **kwargs):
            if rtype == TYPE_AAAA:
                return _answer(["2001:db8::1"])
            return _answer(["7.7.7.1" if host == "first.example" else "7.7.7.2"])

        with (
            patch("utils.dns_wire.query_doh", return_value=_answer(answered=False)) as doh,
            patch("utils.dns_wire.query_dot", side_effect=secure) as dot,
            patch("utils.dns_wire.query_udp") as plain,
        ):
            first = profile_dns.ask_profile("geohide", "first.example", True, host_addresses=resolve)
            self.assertEqual(first, ["7.7.7.1", "2001:db8::1"])
            attempts = doh.call_count
            self.assertGreater(attempts, 0)
            second = profile_dns.ask_profile("geohide", "second.example", host_addresses=resolve)
            self.assertEqual(second, ["7.7.7.2"])
            self.assertEqual(doh.call_count, attempts)
            resolve.assert_called_once_with("geohide.ru")
            for attempt in dot.call_args_list:
                self.assertIn(attempt.args[0], backups)
                self.assertEqual(attempt.kwargs["tls_host"], "geohide.ru")
            plain.assert_not_called()

    def test_valid_negative_answer_does_not_trigger_another_transport(self) -> None:
        from unittest.mock import patch

        from utils.dns_wire import DnsQueryResult, RCODE_NXDOMAIN

        with (
            patch("utils.dns_wire.query_doh", return_value=DnsQueryResult("ok", rcode=RCODE_NXDOMAIN)),
            patch("utils.dns_wire.query_dot") as dot,
        ):
            self.assertEqual(profile_dns.ask_profile("geohide", "missing.example", host_addresses=lambda _: []), [])
            dot.assert_not_called()

    def test_zapret_profile_queries_the_current_doh_address(self) -> None:
        def query(address, host, rtype, *, tls_host, port, path, timeout_s):
            self.assertEqual((address, tls_host, port, path), ("192.0.2.1", "dns.zapret.moe", 443, "/dns-query"))
            return _answer(["192.0.2.2"])

        self.assertTrue(profile_dns.has_server("zapret_dns"))
        self.assertEqual(
            profile_dns.ask_profile("zapret_dns", "example.com", query=query, host_addresses=lambda _name: ["192.0.2.1"]),
            ["192.0.2.2"],
        )

    def test_silent_server_gives_no_answer_rather_than_an_empty_one(self) -> None:
        found = profile_dns.ask_profile(
            "dns_ai", "chatgpt.com", query=lambda *a, **k: _answer(answered=False), host_addresses=lambda _name: []
        )
        self.assertIsNone(found)


if __name__ == "__main__":
    unittest.main()
