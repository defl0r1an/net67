"""Сборка страниц про запас ждёт, пока компьютер занят другими программами (main.computer_pressure)."""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from log import pause_facts  # noqa: E402
from log.pause_facts import Reading  # noqa: E402
from main.computer_pressure import ComputerPressure  # noqa: E402
from ui.ui_freeze_watchdog import UiFreezeWatchdog  # noqa: E402


def _gauge(*steps):
    """steps: (секунда, занято процессора %, занято диска %, памяти %) — счётчики между шагами набегают сами."""
    readings, idle, disk_idle, last = [], 0.0, 0.0, 0.0
    for at, cpu, disk, memory in steps:
        span, last = at - last, at
        idle += span * (1 - cpu / 100)
        disk_idle += span * (1 - disk / 100)
        readings.append((at, Reading(0.0, idle, at, memory, 0, at, disk_idle, 0, 0.0, 0, 0.0, 0)))
    moment = iter(readings)
    current = {}

    def step():
        current["at"], current["reading"] = next(moment)

    gauge = ComputerPressure(latest=lambda: (current["at"], current["reading"]), clock=lambda: current["at"])

    def ask():
        step()
        return gauge()

    return ask


def test_a_quiet_computer_is_free_after_several_calm_looks():
    ask = _gauge(*((100 + i, 10, 5, 40) for i in range(6)))
    assert [ask() for _ in range(6)] == [True, True, True, False, False, False]


def test_a_quiet_second_between_two_bursts_is_not_a_free_computer():
    ask = _gauge((100, 0, 0, 40), (101, 95, 5, 40), (102, 10, 5, 40), (103, 95, 5, 40), (104, 10, 5, 40), (105, 10, 5, 40),
                 (106, 10, 5, 40))
    assert [ask() for _ in range(7)] == [True] * 6 + [False]


def test_a_busy_disk_processor_or_full_memory_start_the_wait_again():
    for busy in ((104, 10, 90, 40), (104, 95, 5, 40), (104, 5, 5, 92)):
        ask = _gauge(*((100 + i, 5, 5, 40) for i in range(4)), busy, *((105 + i, 5, 5, 40) for i in range(3)))
        assert [ask() for _ in range(8)] == [True, True, True, False, True, True, True, False]


def test_an_old_look_tells_nothing_about_now():
    ask = _gauge(*((100 + i, 1, 1, 40) for i in range(4)), *((400 + i, 1, 1, 40) for i in range(4)))
    assert [ask() for _ in range(8)] == [True, True, True, False, True, True, True, False]


def test_a_system_without_counters_builds_as_before():
    assert ComputerPressure(latest=lambda: (time.monotonic(), Reading(1.0)))() is False
    assert ComputerPressure(latest=lambda: None)() is False


def test_a_background_thread_that_cannot_keep_up_means_a_busy_computer():
    looked = {}
    gauge = ComputerPressure(latest=lambda: looked["at"], clock=lambda: looked["now"])
    answers = []
    for at in range(100, 106):
        looked["at"], looked["now"] = (at, Reading(0.0, at, at, 40, 0, at, at, 0, 0.0, 0, 0.0, 0)), at + 0.4
        answers.append(gauge())
    assert answers == [True, True, True, False, False, False]
    looked["now"] = 120
    assert gauge() is True


def test_the_window_never_asks_the_disk_itself(monkeypatch):
    """Проверка нагрузки в окне не должна обращаться к драйверу занятого диска."""

    def disk(*_args):
        raise AssertionError("диск спросил поток окна")

    monkeypatch.setattr(pause_facts, "read", disk)
    monkeypatch.setattr(pause_facts, "_disk_kind", disk)
    monkeypatch.setattr(pause_facts, "_latest", None)
    assert ComputerPressure()() is False


def test_the_watchdog_leaves_its_look_for_the_window(monkeypatch):
    monkeypatch.setattr(pause_facts, "_latest", None)
    watchdog = UiFreezeWatchdog(log_fn=lambda *_: None, slept_fn=lambda: 0.0, native_timer=object())
    watchdog.tick()
    at, kept = pause_facts.latest()
    assert kept is watchdog._last_reading and time.monotonic() - at < 5

def test_visible_page_uses_only_recent_counters(monkeypatch):
    def never():
        raise AssertionError("Для расчёта занятости окна запросили у драйвера тип диска")

    monkeypatch.setattr(pause_facts, "_disk_kind", never)
    start = Reading(0.2, 1, 1, 25, 0, 40, 20)
    end = Reading(0.3, 2, 5, 25, 0, 44, 21)
    assert pause_facts.busy_percents(start, end) == (75, 75)
    assert pause_facts.busy_percents(end, start) == (None, None)


def test_disk_counters_use_time_in_seconds():
    import struct

    from log.disk_load import _parse_performance

    raw = struct.pack("<5Q4IQ", 512, 2048, 400000, 500000, 30_000_000, 8, 2, 0, 0, 40_000_000)
    assert _parse_performance(raw[:-1]) == {}
    assert _parse_performance(raw) == {
        "disk_clock": 4.0, "disk_idle": 3.0, "disk_reads": 8, "disk_read_time": 0.04,
        "disk_writes": 2, "disk_write_time": 0.05, "disk_written": 2048,
    }

def test_timer_requested_by_a_python_worker_runs_in_application_thread():
    import threading

    from PyQt6.QtCore import QEventLoop, QTimer
    from PyQt6.QtWidgets import QApplication

    from main.post_startup_threading import schedule_after

    app = QApplication.instance() or QApplication([])
    loop = QEventLoop()
    seen = []

    def fired():
        seen.append(threading.current_thread())
        loop.quit()

    worker = threading.Thread(target=lambda: schedule_after(0, fired))
    worker.start()
    worker.join(timeout=3)
    timeout = QTimer(loop)
    timeout.setSingleShot(True)
    timeout.timeout.connect(loop.quit)
    timeout.start(3000)
    loop.exec()
    timeout.stop()
    assert app is QApplication.instance()
    assert seen == [threading.main_thread()]
