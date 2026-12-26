"""Компьютер спал, стоял весь процесс или зависло только окно."""

from __future__ import annotations

from log import pause_facts
from ui.ui_freeze_watchdog import UiFreezeWatchdog


class Timer:
    text = ""

    def written(self):
        return len(self.text)

    def text_since(self, offset):
        return self.text[offset:]


def _watchdog(tmp_path, *, slept=lambda: 0.0, timer=None):
    records = []
    watchdog = UiFreezeWatchdog(
        log_fn=lambda text, level: records.append((text, level)),
        native_timer=timer or Timer(),
        slept_fn=slept,
        busy_threads_fn=lambda: "",
        stack_fn=lambda: "ответ окна",
        dump_dir=tmp_path,
    )
    watchdog._last_beat = 100.0
    return watchdog, records


def test_computer_sleep_is_not_a_frozen_window(tmp_path):
    slept = iter([1.0, 1.0, 4201.0, 4201.0])
    watchdog, records = _watchdog(tmp_path, slept=lambda: next(slept))
    for moment in (100.0, 100.5, 4305.0, 4305.5):
        watchdog.tick(now=moment)
    assert len(records) == 1
    assert "Компьютер спал" in records[0][0] and records[0][1] == "INFO"
    assert not list(tmp_path.iterdir())


def test_watchdog_uses_only_the_current_pause_snapshot(tmp_path):
    timer = Timer()
    watchdog, records = _watchdog(tmp_path, timer=timer)
    timer.text = 'Thread 0x1 [old] (most recent call first):\n  File "/x/old.py", line 1 in old\n'
    watchdog.tick(now=100.0)
    watchdog.tick(now=100.5)
    timer.text += 'Timeout (0:00:08)!\nThread 0x2 [dpi] (most recent call first):\n  File "/x/y/launch.py", line 9 in open_driver\n'
    watchdog.tick(now=115.5)
    text = records[0][0]
    assert "Вся программа стояла 15.0с" in text and "dpi: y/launch.py:9 open_driver" in text
    assert "old.py" not in text


def test_a_long_freeze_retains_one_full_dump_and_measured_load(tmp_path, monkeypatch):
    from log.thread_dump import DISABLE_ENV_VAR

    monkeypatch.delenv(DISABLE_ENV_VAR, raising=False)
    watchdog, records = _watchdog(tmp_path)
    watchdog._last_reading = pause_facts.Reading(10.0, 100.0, 200.0, 40, 1000)
    for moment in (108.0, 128.0, 148.0):
        watchdog.check_once(moment)
    watchdog._last_beat = 150.0
    watchdog._last_reading = pause_facts.Reading(10.1, 109.0, 210.0, 40, 1500)
    watchdog.check_once(150.2)
    assert len(list(tmp_path.glob("freeze_*.log"))) == 1
    text = records[-1][0]
    assert "программа заняла процессор на 0.1 с, процессор был занят на 10 %" in text
    assert "обращений к страницам памяти 500" in text


def test_unknown_measurements_do_not_invent_a_cause():
    before, after = pause_facts.Reading(4.0), pause_facts.Reading(4.1)
    text = pause_facts.verdict(12.0, before, after, "")
    assert "снимка потоков" in text
    assert "антивирус" not in text and "Windows" not in text


def test_unavailable_counters_do_not_disable_the_watchdog(tmp_path, monkeypatch):
    def broken():
        raise OSError("счётчики недоступны")

    monkeypatch.setattr(pause_facts, "read", broken)
    watchdog, records = _watchdog(tmp_path, slept=broken)
    watchdog.tick(now=100.0)
    watchdog.tick(now=102.5)
    assert "Интерфейс не отвечает" in records[0][0]


def test_empty_loader_probe_is_non_blocking(monkeypatch):
    from log import windows_pause

    unlock = []

    def busy(flags, state, cookie):
        assert flags == 2
        state._obj.value = 2
        return 0

    monkeypatch.setattr(windows_pause.sys, "platform", "win32")
    monkeypatch.setattr(windows_pause, "_loader", lambda: (busy, lambda *args: unlock.append(args)))
    assert not windows_pause.loader_is_free()
    assert not unlock
