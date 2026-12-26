"""Запасные адреса BlockCheck, без вызова системного hosts и сетевых проб."""

from datetime import datetime, timedelta
from unittest.mock import Mock, patch

import pytest

from hosts import address_fallback_block as temporary
from hosts.hosts_blocks import BLOCK_ADDRESS_FALLBACK, parse_hosts_blocks

NOW = datetime(2026, 12, 24, 10)
HOST = "service.example"
GOOD = "1.1.1.1"
BAD = "8.8.8.8"


@pytest.fixture
def file(monkeypatch):
    data = ["# комментарий\n127.0.0.1 localhost\n\n"]
    monkeypatch.setattr(temporary, "safe_read_hosts_file", lambda: data[-1])
    monkeypatch.setattr(temporary, "safe_write_hosts_file", lambda text: data.append(text) or True)
    monkeypatch.setattr(temporary, "_flush", Mock())
    monkeypatch.setattr("utils.probe_gate.user_run_active", lambda: False)
    return data


def test_expiration_without_network_leaves_other_lines_byte_for_byte(file):
    assert temporary.set_entry(HOST, GOOD, BAD, now=NOW)
    assert any(block.kind == BLOCK_ADDRESS_FALLBACK for block in parse_hosts_blocks(file[-1]))
    probe = Mock(side_effect=AssertionError)
    assert not temporary.refresh(check=False, probe=probe, now=NOW + timedelta(hours=23))
    assert temporary.refresh(check=False, probe=probe, now=NOW + temporary.TTL)
    assert file[0] == file[-1]
    assert temporary._flush.call_count == 2


def test_manual_change_wins_over_the_network_probe(file):
    assert temporary.set_entry(HOST, GOOD, BAD, now=NOW)

    def removed(ip, host):
        file.append(file[0])
        return False

    assert not temporary.refresh(check=True, probe=removed, now=NOW + timedelta(hours=13))
    assert file[-1] == file[0]


def test_extension_and_recovery_only_for_verified_addresses(file):
    assert temporary.set_entry(HOST, GOOD, BAD, now=NOW)
    assert temporary.refresh(check=True, probe=lambda ip, host: ip == GOOD, now=NOW + timedelta(hours=13))
    assert not temporary.refresh(check=False, now=NOW + temporary.TTL)
    assert temporary.refresh(check=True, probe=lambda ip, host: ip == BAD, now=NOW + temporary.TTL)
    assert file[0] == file[-1]


def test_damaged_markers_and_existing_entries_are_never_overwritten(file):
    file.append(file[0] + "0.0.0.0 SERVICE.EXAMPLE.\n")
    assert not temporary.set_entry(HOST, GOOD)
    file.append(file[0] + temporary.FALLBACK_BEGIN + "\n127.0.0.1 user.example\n")
    assert not temporary.set_entry(HOST, GOOD)
    assert not temporary.refresh(check=False)
    assert len(file) == 3


@pytest.mark.parametrize("name,ip", [
    ("bad..name", GOOD), ("1.2.3.4", GOOD), ("a.local", GOOD), ("a.b\ninjected", GOOD),
    (HOST, "127.0.0.1"), (HOST, "::1"), (HOST, "10.1.2.3"), (HOST, "224.1.1.1"), (HOST, "1.1.1.1\n#"),
])
def test_untrusted_input_cannot_insert_lines_or_local_mappings(file, name, ip):
    assert not temporary.set_entry(name, ip)
    assert len(file) == 1


def test_new_service_block_does_not_split_temporary_block(file):
    from hosts import hosts
    file.append("")
    assert temporary.set_entry(HOST, GOOD, BAD, now=NOW)
    manager = hosts.HostsManager()
    with (
        patch.object(manager, "is_hosts_file_accessible", return_value=True),
        patch.object(hosts, "safe_read_hosts_file", temporary.safe_read_hosts_file),
        patch.object(hosts, "safe_write_hosts_file", temporary.safe_write_hosts_file),
        patch.object(hosts, "is_ipv6_available", return_value=True),
    ):
        assert manager.apply_domain_ip_rows([("other.example", "1.0.0.1")])
    assert temporary.refresh(check=False, now=NOW + temporary.TTL)
    assert "other.example" in file[-1]
    assert HOST not in file[-1]


def test_suggestion_rechecks_before_writing(file):
    from blockcheck import hosts_suggestion
    with patch.object(hosts_suggestion, "answers", return_value=False), pytest.raises(ValueError):
        hosts_suggestion.write_working_address(HOST, GOOD, BAD)
    assert len(file) == 1
