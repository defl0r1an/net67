import json

import pytest

from discord.call_diagnostics import format_call_event, summarize_calls


@pytest.mark.parametrize(
    "kind,reason,description",
    [
        ("success", "chat_ok", "отвечал и через 30 с"),
        ("fail", "chat_cut", "перестал отвечать в начале звонка"),
        ("fail", "chat_late", "перестал отвечать во время разговора"),
        ("success", "voice_ok", "продолжал отвечать"),
        ("fail", "voice_cut", "ответил только на первые пакеты"),
        ("fail", "voice_lost", "перестал отвечать на пинги во время разговора"),
    ],
)
def test_call_events_explain_only_observed_channels(kind, reason, description):
    event = {
        "ev": kind, "why": reason, "pool": "tls" if reason.startswith("chat_") else "discord",
        "app": "личное.exe", "ip": "192.0.2.12", "host": "private.discord.media", "strategy": "моя схема",
    }
    line = format_call_event(event)
    assert description in line and "Discord" in line
    assert all(value not in line for value in (event["app"], event["host"], event["ip"], event["strategy"]))


def test_voice_latency_is_not_mistaken_for_a_working_control_channel():
    voice = {"ev": "success", "why": "voice_ok", "pool": "discord", "pings": 3, "pongs": 2, "ping": 71}
    chat = {"ev": "fail", "why": "chat_cut", "pool": "tls", "host": "discord.media"}
    assert "пинг 71 мс · ответов 2 из 3" in format_call_event(voice)
    assert "без ответа 10 с" in format_call_event(dict(voice, ev="fail", why="voice_cut", silent=9800))
    summary = summarize_calls(iter([voice, chat]))
    assert "Голосовой сервер продолжал отвечать" in summary
    assert "Служебный канал перестал отвечать" in summary
    assert "перестал отвечать" not in summarize_calls([chat, dict(chat, ev="success", why="chat_ok")])


def test_early_close_takes_precedence_over_the_last_failure_and_has_no_verdict():
    end = {"ev": "chat_end", "why": "chat_cut", "by": "client", "dur": 21400, "wait": 9100, "resent": 1}
    line = format_call_event(end)
    assert "Приложение закрыло служебный канал через 21 с" in line
    assert "Ожидание ответа 9 с, повторов 1" in line and "Недостаточно данных" in line
    assert "без оценки" in summarize_calls([dict(end, ev="fail"), end])
    assert "Ожидание" not in format_call_event(dict(end, by="server", wait=-1))
    assert "через" not in format_call_event({"ev": "chat_end", "by": "reset"})


def test_missing_latency_is_not_zero_and_bad_counters_are_not_echoed():
    event = {"ev": "fail", "why": "voice_lost", "ping": 0, "pings": 4, "pongs": 0}
    assert "ответов 0 из 4" in format_call_event(event)
    assert "0 мс" not in format_call_event(event)
    damaged = dict(event, pings=[], ping=float("inf"), silent=float("nan"), pongs=99)
    assert "ответов" not in format_call_event(damaged)
    assert "99" not in format_call_event(damaged)


def test_unrelated_network_events_are_not_evidence_of_a_call():
    unrelated = [
        None, {}, {"ev": [], "why": {}}, {"ev": "success", "pool": "tls", "host": "discord.media", "why": "answered"},
        {"ev": "success", "pool": "stun"}, {"ev": "fail", "why": "udp_stalled_late", "pool": "quic"},
        {"ev": "success", "why": "voice_cut"}, {"ev": "choose", "why": "chat_ok"},
    ]
    assert all(format_call_event(item) is None for item in unrelated)
    assert summarize_calls(unrelated) is None
    assert "Голосовой сервер" in format_call_event({"ev": "fail", "why": "udp_stalled_late", "pool": "discord"})


def test_native_log_reports_a_control_channel_interruption_after_success(tmp_path):
    from orchestra.public import read_status

    folder = tmp_path / "user" / "orchestra"
    folder.mkdir(parents=True)
    events = [
        {"ev": "success", "pool": "tls", "why": "chat_ok", "host": "discord.media"},
        {"ev": "success", "pool": "discord", "why": "voice_ok", "host": "192.0.2.0/24"},
        {"ev": "fail", "pool": "tls", "why": "chat_late", "app": "sample.exe", "host": "discord.media"},
    ]
    (folder / "events.jsonl").write_text("".join(json.dumps(item) + "\n" for item in events), encoding="utf-8")
    status = read_status(tmp_path)
    assert len(status.recent) == 3
    assert "Голосовой сервер продолжал отвечать" in status.calls
    assert "Служебный канал перестал отвечать во время разговора" in status.calls
    assert "через 30 с" not in status.calls
    assert "через 30 с" in status.recent[0]
    for private in ("192.0.2.", "sample.exe", "discord.media"):
        assert private not in status.calls and all(private not in row for row in status.recent)
