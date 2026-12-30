from __future__ import annotations

import json
import os
import threading
import time
from types import SimpleNamespace

import pytest

from orchestra.native_events import EventTail, NativeMonitor, _RelayFeedback, format_event
from orchestra.public import read_status


def _line(kind="lock", **fields):
    return (json.dumps({"ev": kind, "pool": "tls", "host": "example.org", "strategy": "pass", **fields}) + "\n").encode()


@pytest.mark.parametrize(("event", "part"), [
    ({"ev": "tunnel"}, "VPN"),
    ({"ev": "portal"}, "вход в сеть"),
    ({"ev": "line_up", "sec": 17}, "17 с"),
    ({"ev": "rest_over"}, "без обхода"),
    ({"ev": "direct", "half": 1, "after": 225}, "через 225 мс"),
    ({"ev": "unjudged", "why": "unused"}, "без запроса"),
    ({"ev": "lag", "ms": 260, "before": 180}, "предыдущие пакеты 180 мс"),
    ({"ev": "lag", "ms": 55, "copy": 1}, "копий пакетов"),
    ({"ev": "load", "mbit": 220, "errors": 2}, "ошибок отправки 2"),
    ({"ev": "ask_slow", "ms": 70}, "70 мс"),
])
def test_new_engine_notices_only_use_public_fields(event, part):
    line = format_event(dict(event, host="8.8.8.8", app="private.exe", loc="https://private/path", name="private"))
    assert part in line
    assert "private" not in line and "8.8.8.8" not in line


def test_slow_reply_only_names_a_server_delay_with_confirmation():
    line = format_event({"ev": "late", "dur": 700, "said": "held"})
    assert "700 мс" in line and "Сервер получил" in line
    other = format_event({"ev": "late", "dur": float("inf"), "said": ["held"]})
    assert "Сервер получил" not in other and "мс" not in other
    assert "неудача снята" in other


def test_repeated_load_is_limited_and_site_names_are_not_in_the_aggregate_log():
    from orchestra.event_text import EngineNotices

    notices = EngineNotices()
    packet = dict(ev="load", packets=25, host="private.example", app="private.exe")
    assert "private" not in notices.take(packet, 0)
    assert notices.take(packet, 20) is None
    assert "снизилась" in notices.take(dict(packet, over=True), 21)
    assert "25 пак." in notices.take(packet, 31)
    assert notices.take(dict(packet, ev="fail"), 32) is None


def test_event_tail_reads_whole_lines_and_handles_rotation(tmp_path):
    path = tmp_path / "events.jsonl"
    tail = EventTail(path)
    assert tail.read() == []
    path.write_bytes(_line()[:-3])
    assert tail.read() == []
    with path.open("ab") as stream:
        stream.write(_line()[-3:] + b"{bad}\nnull\n[]\n" + _line("unlock"))
    assert [row["ev"] for row in tail.read()] == ["lock", "unlock"]
    assert tail.read() == []
    with path.open("ab") as stream:
        stream.write(b"x" * 10000)
    assert tail.read() == [] and len(tail._rest) <= 4097
    path.write_bytes(_line("reset"))
    assert [row["ev"] for row in tail.read()] == ["reset"]
    replacement = tmp_path / "new.jsonl"
    replacement.write_bytes(_line("faster") + _line("relock"))
    os.replace(replacement, path)
    assert [row["ev"] for row in tail.read()] == ["faster", "relock"]


def test_status_is_bounded_and_shows_only_explicit_channel_results(tmp_path):
    folder = tmp_path / "user/orchestra"
    folder.mkdir(parents=True)
    path = folder / "events.jsonl"
    path.write_bytes(
        b"".join(_line(host=f"user{i}.example.org") for i in range(50))
        + _line("success", why="voice_ok", pool="discord", ip="8.8.8.8")
        + _line("fail", why="chat_late", app="private.exe")
        + _line("success", why="chat_ok")[:-2]
    )
    status = read_status(tmp_path)
    assert status.sites == 0 and len(status.recent) == 12
    assert "Служебный канал" in status.calls and "перестал отвечать" in status.calls
    assert "Голосовой сервер" in status.calls
    assert "8.8.8.8" not in repr(status) and "private.exe" not in repr(status)
    assert "user1.example.org" not in repr(status)
    assert "IPv6" in format_event({"ev": "lock", "host": "example.org#6"})
    assert "<img" not in format_event({"ev": "fail", "host": "<img src=x>"})
    assert format_event({"ev": "unknown"}) is None


def test_monitor_ignores_old_events_and_stops_cleanly(tmp_path, monkeypatch):
    folder = tmp_path / "user/orchestra"
    folder.mkdir(parents=True)
    path = folder / "events.jsonl"
    path.write_bytes(_line("unreach"))
    monitor = NativeMonitor(tmp_path)
    seen, event = [], threading.Event()

    def handle(self, item):
        seen.append((item["ev"], threading.current_thread()))
        event.set()

    monkeypatch.setattr(_RelayFeedback, "handle", handle)
    monitor.start()
    worker = monitor._thread
    try:
        assert read_status(tmp_path).recent == ()
        with path.open("ab") as stream:
            stream.write(_line("lock"))
        assert event.wait(3.0)
        assert seen == [("lock", worker)] and worker is not threading.current_thread()
        assert "закреплена" in read_status(tmp_path).recent[0]
    finally:
        monitor.stop()
        worker.join(timeout=3.0)
    assert not worker.is_alive()


@pytest.mark.parametrize("recover", [True, False])
def test_line_warning_pauses_address_checks_until_recovery_or_stop(tmp_path, monkeypatch, recover):
    from orchestra.provider_watch import DOWN, UP

    class Watch:
        warning = False

        def note(self, item):
            self.warning = item["ev"] == "fail"
            return DOWN if self.warning else UP

    def wait_for_warning(expected):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if (DOWN in read_status(tmp_path).recent) == expected:
                return
            time.sleep(0.02)
        pytest.fail("Состояние общего сбоя не обновилось")

    seen = []
    monkeypatch.setattr("orchestra.provider_watch.from_installation", lambda _root: Watch())
    monkeypatch.setattr(_RelayFeedback, "handle", lambda self, item: seen.append(item["ev"]))
    path = tmp_path / "user/orchestra/events.jsonl"
    monitor = NativeMonitor(tmp_path)
    monitor.start()
    worker = monitor._thread
    try:
        path.write_bytes(_line("fail"))
        wait_for_warning(True)
        assert not seen and read_status(tmp_path).recent[-1] == DOWN
        if recover:
            with path.open("ab") as stream:
                stream.write(_line("success"))
            wait_for_warning(False)
            assert seen == ["success"]
    finally:
        monitor.stop()
        worker.join(timeout=3)
    assert not worker.is_alive() and DOWN not in read_status(tmp_path).recent


def test_corrupt_line_history_does_not_disable_address_checks(tmp_path, monkeypatch):
    def fail(_root):
        raise RuntimeError("Нечитаемая статистика")

    handled = threading.Event()
    monkeypatch.setattr("orchestra.provider_watch.from_installation", fail)
    monkeypatch.setattr(_RelayFeedback, "handle", lambda self, item: handled.set())
    monitor = NativeMonitor(tmp_path)
    monitor.start()
    worker = monitor._thread
    try:
        (tmp_path / "user/orchestra/events.jsonl").write_bytes(_line("lock"))
        assert handled.wait(timeout=3)
    finally:
        monitor.stop()
        worker.join(timeout=3)
    assert not worker.is_alive()


@pytest.fixture
def relay(monkeypatch, tmp_path):
    from hosts import commands, engine_verdicts, proxy_domains, relay_check
    from utils import probe_gate

    state = SimpleNamespace(
        ip="1.1.1.1", host="example.org", smart=True, busy=False, known=True, internet=True, dead=True,
        entries=["example.org"], calls=[], condemned=[], probes=[], stop=threading.Event(),
    )

    def probe(rows, known):
        state.probes.append((rows, known))
        return [state.ip] if state.dead else []

    monkeypatch.setattr(commands, "smart_addresses_enabled", lambda: state.smart)
    monkeypatch.setattr(probe_gate, "user_run_active", lambda: state.busy)
    monkeypatch.setattr(commands, "names_on_address", lambda address: state.entries)
    monkeypatch.setattr(proxy_domains, "get_relay_addresses", lambda: {state.ip} if state.known else set())
    monkeypatch.setattr(relay_check, "unreachable_relays", probe)
    monkeypatch.setattr(relay_check, "internet_reachable", lambda: state.internet)
    monkeypatch.setattr(engine_verdicts, "condemn", lambda ip, host: state.condemned.append((ip, host)))
    monkeypatch.setattr(commands, "recheck_after_unreachable", lambda ip, *, host="": state.calls.append((ip, host)))
    state.event = {"ev": "addr_blocked", "pool": "tls", "host": state.host, "port": 443, "ip": state.ip, "n": 8}
    state.folder = tmp_path
    state.listener = _RelayFeedback(state.stop, state.folder)
    return state


@pytest.mark.parametrize("how", ["off", "busy", "unknown", "unmapped", "stopped", "unrelated", "badport", "local", "ipv6", "syn"])
def test_irrelevant_events_do_not_touch_hosts_or_start_probes(relay, how):
    if how == "off":
        relay.smart = False
    if how == "busy":
        relay.busy = True
    if how == "unknown":
        relay.known = False
    if how == "unmapped":
        relay.entries = ["other.example.org"]
    if how == "stopped":
        relay.stop.set()
    if how == "unrelated":
        relay.event["ev"] = "fail"
    if how == "badport":
        relay.event["port"] = 8443
    if how in ("local", "ipv6"):
        relay.ip = relay.event["ip"] = "192.168.10.2" if how == "local" else "fe80::1"
    if how == "syn":
        relay.listener.handle({**relay.event, "ev": "syn_broken"})
        relay.event["ev"] = "unreach"
    relay.listener.handle(relay.event)
    assert not relay.probes and not relay.calls and not relay.condemned


@pytest.mark.parametrize("how", ["live", "offline", "disconnect", "dead"])
def test_relay_verdict_requires_independent_confirmation_and_is_debounced(relay, how):
    if how == "live":
        relay.dead = False
    if how == "offline":
        relay.internet = False
    if how == "disconnect":
        relay.event.update(ev="unreach", host="")
    relay.listener.handle(relay.event)
    relay.listener.handle(relay.event)
    assert relay.calls == [(relay.ip, relay.event["host"])]
    assert relay.condemned == ([(relay.ip, relay.host)] if how == "dead" else [])
    assert len(relay.probes) == 1


def test_unconfirmed_connection_failure_does_not_recheck_every_service_on_a_relay(relay):
    relay.dead = False
    relay.listener.handle({**relay.event, "ev": "unreach", "host": ""})
    assert len(relay.probes) == 1
    assert not relay.calls


def test_nameless_tls_failure_does_not_trigger_a_global_check(relay):
    relay.listener.handle({**relay.event, "host": ""})
    assert not relay.calls and not relay.probes


def test_failure_of_one_name_does_not_silence_a_different_service_on_the_same_ip(relay):
    relay.entries.append("second.example")
    relay.listener.handle(relay.event)
    relay.listener.handle({**relay.event, "sni": "SECOND.example."})
    relay.listener.handle({**relay.event, "host": "second.example"})
    assert relay.calls == [(relay.ip, relay.host), (relay.ip, "second.example")]
    assert relay.condemned == relay.calls
    assert len(relay.probes) == 2


def test_ipv6_family_suffix_is_not_passed_to_the_dns_probe(relay):
    relay.ip = relay.event["ip"] = "2606:4700:4700::1111"
    relay.listener.handle({**relay.event, "host": relay.host + "#6"})
    assert relay.calls == [(relay.ip, relay.host)]
    assert relay.condemned == relay.calls


def test_repeated_problem_after_restarting_the_monitor_does_not_queue_another_probe(relay, monkeypatch):
    from orchestra import native_events

    now = [9000.0]
    monkeypatch.setattr(native_events, "time", SimpleNamespace(monotonic=lambda: now[0]))
    relay.listener.handle(relay.event)
    relay.stop.set()
    replacement = _RelayFeedback(threading.Event(), relay.folder)
    for _ in range(500):
        replacement.handle(relay.event)
    assert relay.calls == [(relay.ip, relay.host)] and len(relay.probes) == 1
    now[0] += 1801
    replacement.handle(relay.event)
    assert relay.calls == [(relay.ip, relay.host)] * 2 and len(relay.probes) == 2


def test_recheck_is_abandoned_if_monitor_exits_during_the_probe(relay, monkeypatch):
    from hosts import relay_check

    def stop_during_probe(*_args):
        relay.stop.set()
        return [relay.ip]

    monkeypatch.setattr(relay_check, "unreachable_relays", stop_during_probe)
    relay.listener.handle(relay.event)
    assert not relay.calls and not relay.condemned


def test_deferred_relay_can_retry_after_other_background_check(relay):
    from utils import probe_gate

    with probe_gate.try_background(probe_gate.HOSTS_TEMPORARY, last_run=lambda _: 0,
                                    store_last_run=lambda *_: None):
        relay.listener.handle(relay.event)
        assert not relay.probes and not relay.calls
    relay.listener.handle(relay.event)
    assert relay.calls == [(relay.ip, relay.host)] and len(relay.probes) == 1
