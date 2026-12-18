import base64
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from hosts import catalog_update as feed, commands, proxy_domains as p
from hosts.profile_probe import ProfileProbe
from hosts.state import HostsCommandResult


def test_published_snapshot_matches_sources():
    raw = (ROOT / "catalog/hosts-v1.signed").read_bytes()
    revision, text = feed.verify(raw)
    assert revision == int((ROOT / "json/hosts_revision.txt").read_text())
    assert json.loads(text) == p._load_split_catalog_data(ROOT / "json/hosts_catalog")


class CatalogUpdateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / "json" / "hosts_catalog"
        (self.folder / "dns").mkdir(parents=True)
        (self.folder / "dns_sources.json").write_text('{"dns_sources":[{"id":"test","name":"Test"}]}')
        self.source = self.folder / "dns" / "one.json"
        self.source.write_text('{"name":"Test","domains":[{"host":"example.org","ips":{"test":"1.1.1.1"}}]}')
        self.key = Ed25519PrivateKey.generate()
        self.addCleanup(p.invalidate_hosts_catalog_cache)
        for obj, attr, value in (
            (feed, "PUBLIC_KEY", self.key.public_key().public_bytes_raw()),
            (p, "_get_app_root", lambda: self.root),
            (p, "get_engine_overlay", lambda: {}),
            (p, "_recent_failures", {}),
            (p, "_OVERLAY_REVISION", 0),
        ):
            context = patch.object(obj, attr, value)
            context.start()
            self.addCleanup(context.stop)
        self.fetch = self.enterContext(patch.object(feed, "_fetch"))
        self.refresh = self.enterContext(patch.object(commands, "refresh_applied_selection"))
        self.refresh.return_value = HostsCommandResult(success=True)
        self.fetch.return_value = self.snapshot(2)
        p.invalidate_hosts_catalog_cache()

    def snapshot(self, revision, address="8.8.8.8"):
        data = p._load_split_catalog_data(self.folder)
        data["services"][0]["domains"][0]["ips"]["test"] = address
        raw = json.dumps(dict(format="net67-hosts-v1", revision=revision, catalog=data)).encode()
        return base64.b64encode(self.key.sign(raw)) + b"\n" + raw

    def address(self):
        return p.get_service_domain_ip_rows("Test", "test")[0][1]

    def test_apply_restart_and_replay(self):
        self.assertEqual(self.address(), "1.1.1.1")
        before = p.get_hosts_catalog_signature()
        self.assertTrue(commands.update_catalog().changed)
        self.assertNotEqual(before, p.get_hosts_catalog_signature())
        p.invalidate_hosts_catalog_cache()
        self.assertEqual(self.address(), "8.8.8.8")
        self.fetch.return_value = self.snapshot(1, "9.9.9.9")
        self.assertFalse(commands.update_catalog().changed)
        self.refresh.assert_called_once()
        (self.root / "json" / "hosts_revision.txt").write_text("3")
        p.invalidate_hosts_catalog_cache()
        self.assertEqual(self.address(), "1.1.1.1")

    def test_failure_retains_previous_signed_file(self):
        feed.update()
        old = feed._cache(self.root).read_bytes()
        self.fetch.return_value = self.snapshot(3, "9.9.9.9")
        self.refresh.return_value = HostsCommandResult(success=False, message="read only")
        with self.assertRaisesRegex(ValueError, "read only"):
            feed.update()
        self.assertEqual(old, feed._cache(self.root).read_bytes())
        self.assertEqual(self.address(), "8.8.8.8")
        feed._cache(self.root).write_bytes(b"corrupt")
        p.invalidate_hosts_catalog_cache()
        self.assertEqual(self.address(), "1.1.1.1")

    def test_reject_tampering_private_address_and_size(self):
        for raw in (self.snapshot(2) + b" ", self.snapshot(2, "127.0.0.1"), b"x" * (feed.MAX_BYTES + 1)):
            self.fetch.return_value = raw
            with self.assertRaises((InvalidSignature, ValueError)):
                feed.update()
        self.refresh.assert_not_called()
        self.assertFalse(feed._cache(self.root).exists())

    def test_profile_failure_is_temporary_and_local(self):
        profiles = ["a", "b"]
        results = [ProfileProbe("a", 0, 1, None), ProfileProbe("b", 1, 1, 30)]
        p.remember_profile_probe("Test", results)
        self.assertEqual(p.prefer_measured_profiles("Test", profiles), ["b"])
        self.assertEqual(p.prefer_measured_profiles("Another", profiles), profiles)
        p.remember_profile_probe("Test", [results[0]])
        self.assertEqual(p.prefer_measured_profiles("Test", profiles), ["b"])
        with patch.object(p.time, "monotonic", return_value=1e15):
            self.assertEqual(p.prefer_measured_profiles("Test", profiles), profiles)

    def test_schedule_is_opt_in_and_github_failure_does_not_stop_address_check(self):
        from config import runtime_layout
        from utils.probe_gate import Why
        self.enterContext(patch.object(runtime_layout, "PACKAGED_RUNTIME", True))
        enabled = self.enterContext(patch.object(commands, "smart_addresses_enabled", return_value=False))
        check = self.enterContext(patch.object(commands, "check_addresses", return_value=None))
        commands.smart_check_applied(why=Why.SCHEDULE)
        check.assert_not_called()
        enabled.return_value = True
        commands.smart_check_applied(why=Why.USER)
        self.fetch.assert_not_called()
        self.fetch.side_effect = TimeoutError()
        commands.smart_check_applied(why=Why.SCHEDULE)
        self.fetch.assert_called_once()
        self.assertEqual(check.call_count, 2)
