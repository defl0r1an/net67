"""Шаг звонков настоящего прогона BlockCheck, с подменой только сети."""

import socket
import struct
from threading import Event
from types import SimpleNamespace

import pytest

from blockcheck import data_lists, stun_tester
from diagnostics import engine, run_context, voice_check
from diagnostics.verdict import Level
from utils.socket_cancel import SocketCancel


@pytest.fixture
def udp(monkeypatch):
    endpoint = ("192.0.2.1", 3478)
    closed = Event()
    waiting = Event()
    state = SimpleNamespace(mode="ok", closed=closed, waiting=waiting, requests=0)

    class Socket:
        def __init__(self, *_a):
            pass

        def settimeout(self, _timeout):
            pass

        def sendto(self, payload, addr):
            assert addr == endpoint
            state.requests += 1
            self.request = payload

        def recvfrom(self, _size):
            if state.mode == "hang":
                waiting.set()
                assert closed.wait(2)
                raise OSError("Сокет закрыт")
            if state.mode == "timeout":
                raise socket.timeout()
            cookie = self.request[4:8]
            transaction = self.request[8:20]
            if state.mode == "old":
                transaction = bytes(x ^ 0xFF for x in transaction)
            source = ("192.0.2.2", 3478) if state.mode == "other" else endpoint
            header = struct.pack(">HH", 0x0101, 12) + cookie + transaction
            body = struct.pack(">HHBBH4s", 1, 8, 0, 1, 1234, socket.inet_aton("198.51.100.1"))
            return header + body, source

        def shutdown(self, _how):
            closed.set()

        def close(self):
            closed.set()

    monkeypatch.setattr(data_lists, "STUN_TARGETS", ({"name": "Проверка UDP", "value": "STUN:example.test:3478"},))
    monkeypatch.setattr(run_context, "client_context", lambda: None)
    monkeypatch.setattr(stun_tester, "_resolve_udp_addresses", lambda *a, **k: [(socket.AF_INET, socket.SOCK_DGRAM, 0, endpoint)])
    module = SimpleNamespace(**vars(socket))
    module.socket = Socket
    monkeypatch.setattr(stun_tester, "socket", module)
    return state


def _voice_stage(run):
    future = run.later(engine.STEP_VOICE, voice_check.check_voice, run.submit, engine._wait_plain, cancel=run.probe_cancel)
    run.start_stages([engine.STEP_VOICE], lambda *args: None)
    return future


def test_real_voice_stage_accepts_the_run_cancellation_token_and_counts_valid_replies(udp):
    run = run_context.Run(None, workers=4)
    try:
        report = voice_check.summarize_voice(_voice_stage(run).result(timeout=3))
        assert udp.requests == 1
        assert report.level is Level.OK
        assert report.servers[0].answered and report.servers[0].host == "example.test"
    finally:
        run.close()


def test_stopping_the_run_closes_a_waiting_socket_and_leaves_udp_undecided(udp):
    udp.mode = "hang"
    run = run_context.Run(None, workers=4)
    try:
        future = _voice_stage(run)
        assert udp.waiting.wait(2)
        run.probe_cancel.cancel()
        assert udp.closed.wait(1)
        report = voice_check.summarize_voice(future.result(timeout=2))
        assert udp.requests == 1
        assert report.level is Level.UNKNOWN
        assert not report.servers[0].decided and not report.servers[0].answered
        assert "адреса" not in report.headline
    finally:
        run.close()


def test_already_cancelled_voice_probe_does_not_resolve_or_send(udp, monkeypatch):
    token = SocketCancel()
    token.cancel()
    monkeypatch.setattr(stun_tester, "_resolve_udp_addresses", lambda *args, **kw: pytest.fail("Запущен DNS"))
    result = stun_tester.test_stun("example.test", cancel=token)
    assert result.error_code == "CANCELLED" and not udp.requests


@pytest.mark.parametrize("mode", ["other", "old"])
def test_unrelated_response_is_neither_a_working_call_nor_a_block(mode, udp):
    udp.mode = mode
    result = stun_tester.test_stun("example.test", retries=1)
    answered, _, decided = voice_check._describe(result)
    assert not answered and not decided


def test_no_reply_does_not_claim_a_specific_reason_and_missing_result_is_not_success(udp):
    udp.mode = "timeout"
    answered, text, decided = voice_check._describe(stun_tester.test_stun("example.test", retries=1))
    assert not answered and decided and "не доходит" not in text
    for incomplete in (None, SimpleNamespace(status="error", error_code="")):
        answered, _text, decided = voice_check._describe(incomplete)
        assert not answered and not decided
