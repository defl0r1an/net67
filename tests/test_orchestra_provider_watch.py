"""Проверка сбоев линии на последовательностях событий, без сетевых обращений."""

import ipaddress

import pytest

from orchestra.provider_watch import DOWN, UP, FORGET_S, ProviderWatch, _home_check


class Line:
    def __init__(self, *, local=True, proven=9):
        self.now = 0.0
        self.notices = []
        self.rows = [(f"{i}.example.com", "pass_9d4e" if i == 1 else "pass", proven, 0) for i in range(1, 5)]
        self.watch = ProviderWatch(self.rows, is_home=lambda ip: local and str(ip) == "8.8.1.1", clock=lambda: self.now)

    def simulate(self, seconds, *, opened=False, count=4, working=0, **changes):
        for _ in range(seconds // 10):
            self.now += 10
            for i in range(1, count + working + 1):
                event = dict(ev="success" if opened or i > count else "fail", host=f"{i}.example.com",
                             pool="tls", strategy="pass", ip=f"8.8.{i}.1", why="silent")
                notice = self.watch.note({**event, **changes})
                if notice:
                    self.notices.append(notice)


def test_one_warning_until_the_line_recovers():
    line = Line()
    line.simulate(100)
    assert not line.notices
    line.simulate(450)
    assert line.notices == [DOWN] and line.watch.warning
    line.simulate(60, opened=True)
    assert line.notices == [DOWN]
    line.simulate(300, opened=True)
    assert line.notices == [DOWN, UP] and not line.watch.warning
    assert "example.com" not in repr(line.notices) and "8.8." not in repr(line.notices)


@pytest.mark.parametrize("changes", [
    {"strategy": "multisplit"}, {"pool": "quic"}, {"why": "rst"}, {"count": 2},
    {"working": 8}, {"ip": "192.168.1.1"}, {"ip": "8.8.1.1"}, {"host": "1.example.com"},
    {"ip": "bad-data"}, {"ip": "ff02::1"}, {"why": []}, {"strategy": {}},
])
def test_one_service_or_an_unrelated_problem_is_not_a_general_outage(changes):
    line = Line()
    line.simulate(420, **changes)
    assert not line.notices


def test_only_known_direct_sites_including_a_local_network():
    for line in (Line(local=False), Line(proven=0)):
        line.simulate(300)
        assert not line.notices
    line = Line(proven=0)
    line.simulate(90, opened=True)
    line.simulate(300)
    assert line.notices == [DOWN]


@pytest.mark.parametrize("kind", ["portal", "tunnel"])
def test_no_warning_during_portal_or_vpn(kind):
    line = Line()
    line.watch.note({"ev": kind})
    line.simulate(400)
    assert not line.notices
    line.watch.note({"ev": kind + "_over"})
    line.simulate(200)
    assert line.notices == [DOWN]


def test_an_idle_interval_does_not_confirm_recovery():
    line = Line()
    line.simulate(200)
    line.now += FORGET_S + 1
    assert not line.watch.warning
    line.simulate(30, opened=True)
    assert line.notices == [DOWN]


def test_stale_failures_do_not_confirm_an_outage():
    line = Line()
    line.simulate(30)
    line.now += 130
    line.simulate(10, opened=True, strategy="multisplit")
    line.simulate(30)
    assert not line.notices


def test_unrelated_connections_cannot_extend_a_stale_warning():
    line = Line()
    line.simulate(200)
    line.simulate(int(FORGET_S) + 100, opened=True, strategy="multisplit")
    assert line.notices == [DOWN] and not line.watch.warning


def test_intermittent_traffic_is_not_continuous_recovery():
    line = Line()
    line.simulate(200)
    line.simulate(30, opened=True)
    line.now += 130
    line.simulate(30, opened=True)
    assert line.notices == [DOWN] and line.watch.warning
    line.simulate(150, opened=True)
    assert line.notices == [DOWN, UP]


def test_networks_are_read_from_the_same_file_as_the_engine(tmp_path):
    ipv4 = ipaddress.ip_address("8.8.1.2")
    assert not _home_check(tmp_path)(ipv4)
    (tmp_path / "lists").mkdir()
    (tmp_path / "lists/ipset-ru-white.txt").write_text(
        "8.8.1.0/24 # тест\ninvalid\n2606:4700::/32\n", encoding="utf-8-sig",
    )
    home = _home_check(tmp_path)
    assert home(ipv4) and home(ipaddress.ip_address("2606:4700::a"))
    assert not home(ipaddress.ip_address("8.8.2.1"))
    assert not home(ipaddress.ip_address("2606:4701::1"))
