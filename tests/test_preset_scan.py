"""Полный список BlockCheck, рейтинг и повторная проверка без реального перехвата."""

from types import SimpleNamespace as NS

import pytest

from blockcheck.preset_scan import (
    QUICK_PRESETS, Candidate, ScanError, ScanStopped, Sites, compare_presets, ordered_builtins,
)
from blockcheck import preset_scan_sites as network
from diagnostics.services import SCOPE_FULL, Service, Target, build_services
from diagnostics.tls_probe import KIND_OK, KIND_TLS, ProbeResult


def _site(key, *, control=False):
    return Service(key, key, (Target(key, "сайт", main=True),), control=control)


SITES = Sites((_site("control", control=True), _site("a"), _site("b"), _site("c")))
A = Candidate("a.txt", "А", "one", "first")
B = Candidate("b.txt", "Б", "two", "second")


def _ok(*hosts):
    return SITES.coverage(("control", *hosts))


def _compare(direct, attempts, *, current=None, current_repeat=None, sites=SITES):
    pending = {None: list(direct), **{item: list(series) for item, series in attempts.items()}}
    calls = []

    def measure(item):
        calls.append(item)
        return pending[item].pop(0)

    report = compare_presets(
        sites=sites, candidates=list(attempts), current=current, current_repeat=current_repeat, measure=measure,
        progress=lambda *args: None,
    )
    return report, calls


def test_comparison_uses_all_candidates_and_confirms_winner():
    report, calls = _compare(
        [_ok("a"), _ok("a")],
        {A: [_ok("a", "b")], B: [_ok("a", "b", "c")] * 2},
    )
    assert calls == [None, A, B, None, B]
    assert report.attempts == 2 and report.failed == 0
    assert report.winner.candidate == B
    assert report.gained == {"b", "c"}


def test_late_recovery_without_preset_is_not_a_gain():
    report, calls = _compare([_ok("a"), _ok("a", "b")], {A: [_ok("a", "b")]})
    assert report.winner is None
    assert calls == [None, A, None]


def test_candidate_can_combine_sites_from_direct_and_running_preset():
    report, _ = _compare(
        [_ok("a")] * 2,
        {A: [_ok("a", "b")] * 2, B: [_ok("b")]},
        current=_ok("b"),
    )
    assert report.winner.candidate == A
    assert report.gained == {"a"}


def test_current_already_covers_every_site():
    report, calls = _compare([], {A: []}, current=_ok("a", "b", "c"))
    assert not calls and not report.winner and report.direct is None
    assert "текущим" in report.message


@pytest.mark.parametrize("first,second", [(_ok("a", "b"), _ok("a")), (_ok("a"), _ok("a", "b"))])
def test_intermittent_site_is_neither_a_mandatory_hit_nor_an_improvement(first, second):
    report, calls = _compare(
        [_ok("a")] * 2, {A: [_ok("a", "b")], B: [_ok("a", "c")] * 2},
        current=first, current_repeat=second,
    )
    assert calls == [None, A, B, None, B]
    assert report.current == _ok("a") and report.winner.candidate == B
    assert report.gained == {"c"}


def test_direct_comparison_only_displays_confirmed_hits():
    report, _ = _compare([_ok("a", "b"), _ok("a")], {A: [_ok("a", "c")] * 2})
    assert report.direct == _ok("a") and report.gained == {"c"}


def test_controls_must_respond_with_presets_too():
    with pytest.raises(ScanError, match="контрольные"):
        _compare([_ok("a")], {A: [SITES.coverage(["a", "b", "c"])]})


def test_unstable_winner_must_give_way_to_confirmed_coverage():
    report, calls = _compare(
        [_ok("a")] * 2,
        {A: [_ok("a", "b", "c"), _ok("a")], B: [_ok("a", "b")] * 2},
    )
    assert calls[-2:] == [A, B]
    assert report.winner.candidate == B
    assert report.gained == {"b"}


@pytest.mark.parametrize("current", [None, _ok("a")])
def test_one_more_reply_does_not_excuse_losing_working_address(current):
    direct = _ok() if current else _ok("a")
    report, _ = _compare([direct, direct], {A: [_ok("b", "c")]}, current=current)
    assert report.winner is None


def test_only_control_sites_improve_or_no_living_controls():
    sites = Sites((_site("c1", control=True), _site("c2", control=True), _site("a")))
    report, calls = _compare(
        [sites.coverage(["c1"])],
        {A: [sites.coverage(["c1", "c2"])], B: [sites.coverage(["a"])]}, sites=sites,
    )
    assert not report.winner and calls == [None, A, B]
    with pytest.raises(ScanError, match="контрольных"):
        _compare([SITES.coverage([])], {A: []})


def test_perfect_baseline_avoids_restarts_and_does_not_invent_a_winner():
    report, calls = _compare([_ok("a", "b", "c")], {A: []})
    assert calls == [None] and report.attempts == 0 and not report.winner
    assert "без обхода" in report.message


def test_engine_failure_is_not_a_failed_site():
    report, _ = _compare([_ok("a")] * 2, {A: [None], B: [_ok("a", "b")] * 2})
    assert report.failed == 1 and report.winner.candidate == B
    with pytest.raises(ScanError, match="не запустился"):
        _compare([_ok()], {A: [None]})


def test_partial_service_is_not_counted_as_a_complete_one():
    site = Service("video", "Видео", (Target("main", "сайт", main=True), Target("cdn", "видео")))
    sites = Sites((site, _site("single")))
    assert sites.coverage(["main", "single"]).services == {"single"}
    assert sites.coverage(["main", "cdn"]).services == {"video"}
    assert sites.labels(frozenset({"main", "cdn"})) == ("Видео",)
    assert not sites.improvements(sites.coverage(["cdn"]), frozenset())
    assert sites.improvements(sites.coverage(["main", "cdn"]), frozenset({"main"})) == {"cdn"}


def test_pick_highest_confirmed_score_when_initial_leader_loses_replies():
    report, calls = _compare(
        [_ok()] * 2,
        {A: [_ok("a", "b", "c"), _ok("a")], B: [_ok("b", "c")] * 2},
    )
    assert calls[-2:] == [A, B]
    assert report.winner.candidate == B
    assert report.gained == {"b", "c"}


def test_shortlist_matches_shipped_files_and_never_uses_imported_copies():
    from pathlib import Path

    files = (Path(__file__).resolve().parents[1] / "src/presets/builtin/winws2").glob("*.txt")
    entries = [NS(file_name=p.name, storage_scope="builtin") for p in files]
    entries.append(NS(file_name="Личная ссылка.txt", storage_scope="user"))
    ordered = ordered_builtins(entries, "Личная ссылка.txt")
    assert tuple(item.file_name for item in ordered[:5]) == QUICK_PRESETS
    assert len(ordered) == len(entries) - 1
    assert ordered_builtins(entries, ordered[-1].file_name.upper())[0] == ordered[-1]


def test_full_blockcheck_list_including_user_sites_auxiliaries_and_real_video_node(monkeypatch):
    from blockcheck import targets

    extra = ["custom.example", "discord.com", "custom.example"]
    monkeypatch.setattr(targets, "load_user_domains", lambda: extra)
    monkeypatch.setattr(network.video_nodes, "discover", lambda run: NS(hosts=("rr1.googlevideo.com",)))
    monkeypatch.setattr(network.net_access, "hosts_ipv4", lambda host: ("93.184.216.34",))
    requests = []

    def fetch(run, host, ip, path, **kwargs):
        requests.append((host, ip, path))
        return ProbeResult(kind=KIND_OK, ip=ip, elapsed_ms=15, status=200)

    monkeypatch.setattr(network.net_access, "fetch", fetch)
    prepared = network.prepare_sites(lambda: False)
    expected = build_services(SCOPE_FULL, extra)
    assert tuple(expected.values()) == prepared.sites.services
    assert len(prepared.endpoints) == sum(len(s.targets) for s in expected.values())
    assert len(prepared.endpoints) > 40
    result = network.measure_sites(prepared, lambda: False)
    assert result.hits == prepared.sites.hosts
    assert len(requests) == len(prepared.endpoints)
    assert ("rr1.googlevideo.com", "93.184.216.34", "/generate_204") in requests
    assert ("i.ytimg.com", "93.184.216.34", "/generate_204") in requests
    assert sum(host == "custom.example" for host, _, _ in requests) == 1
    assert result.controls and "youtube" in result.services
    assert "user:custom.example" in result.services


def test_no_video_node_and_local_stub_stay_unmeasured(monkeypatch):
    run = NS(dns_cancelled=lambda: False)
    monkeypatch.setattr(network.video_nodes, "discover", lambda run: NS(hosts=()))
    monkeypatch.setattr(network.net_access, "hosts_ipv4", lambda name: ("127.0.0.1",))
    assert network._endpoint(run, Target("host", "видео", discover_googlevideo=True)) is None
    assert network._endpoint(run, Target("host", "сайт")) is None
    with pytest.raises(ScanStopped):
        network._batch([], lambda *args: None, lambda: True)


@pytest.mark.parametrize("available,reason", [("check", "только контрольных"), ("main", "адреса контрольных")])
def test_dns_must_return_both_control_and_regular_targets(monkeypatch, available, reason):
    from blockcheck import targets

    services = {"check": _site("check", control=True), "main": _site("main")}
    monkeypatch.setattr(targets, "load_user_domains", lambda: [])
    monkeypatch.setattr(network, "build_services", lambda *args: services)
    monkeypatch.setattr(network, "_endpoint", lambda run, target: target if target.host == available else None)
    with pytest.raises(ScanError, match=reason):
        network.prepare_sites(lambda: False)


@pytest.mark.parametrize("status,main,expected", [
    (200, True, True), (302, True, True), (403, True, False), (404, False, True),
    (400, False, False), (429, True, False), (451, True, False), (503, False, False),
])
def test_error_page_does_not_count_as_open(monkeypatch, status, main, expected):
    target = Target("example.org", "сайт", main=main)
    endpoint = network.Endpoint(target, target.host, "93.184.216.34")
    run = NS(dns_cancelled=lambda: False)
    result = ProbeResult(kind=KIND_OK, ip=endpoint.address, elapsed_ms=12, status=status)
    monkeypatch.setattr(network.net_access, "fetch", lambda *a, **k: result)
    assert network._responds(run, endpoint) is expected
    result = ProbeResult(kind=KIND_TLS, ip=endpoint.address, elapsed_ms=12, status=status)
    assert not network._responds(run, endpoint)
