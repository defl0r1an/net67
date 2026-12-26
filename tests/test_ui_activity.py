"""Таймеры отрисовки отдыхают вне активного окна, сетевые задачи от них не зависят."""

from __future__ import annotations

import threading
import weakref
from unittest.mock import patch

import pytest
from PyQt6 import sip
from PyQt6.QtCore import QObject, QTimer
from PyQt6.QtWidgets import QApplication

from ui.ui_activity import ACTIVE, AWAY, BACKGROUND, LiveTimer, UiActivity, _decide


@pytest.fixture
def activity(monkeypatch):
    from ui import ui_activity

    app = QApplication.instance() or QApplication([])
    state = UiActivity(None)
    monkeypatch.setattr(ui_activity, "ui_activity", lambda: state)
    yield state
    assert app is not None
    sip.delete(state)


def _force(activity, value):
    activity._state = value
    activity.changed.emit(value)


def test_decide_states():
    assert _decide(shown=None, app_active=False) == ACTIVE
    assert _decide(shown=False, app_active=True) == AWAY
    assert _decide(shown=True, app_active=True) == ACTIVE
    assert _decide(shown=True, app_active=False) == BACKGROUND


def test_live_timer_follows_the_window(activity):
    data = LiveTimer(background_ms=10_000)
    frames = LiveTimer(catch_up=False)
    fired = []
    data.timeout.connect(lambda: fired.append(1))
    data.start(1000)
    frames.start(16)
    assert data.running_ms() == 1000 and frames.running_ms() == 16
    _force(activity, BACKGROUND)
    assert data.running_ms() == 10_000 and frames.running_ms() is None
    assert data.isActive() and frames.isActive()
    _force(activity, AWAY)
    assert data.running_ms() is None and frames.running_ms() is None
    _force(activity, ACTIVE)
    assert data.running_ms() == 1000 and frames.running_ms() == 16
    QApplication.processEvents()
    assert fired == [1]
    data.stop()
    assert not data.isActive() and data.running_ms() is None
    _force(activity, BACKGROUND)
    assert data.running_ms() is None


@pytest.mark.parametrize("reason", ["hide", "stop", "delete"])
def test_catch_up_drops_a_request_when_the_owner_is_gone(activity, reason):
    owner = QObject()
    data = LiveTimer(owner)
    fired = []
    data.timeout.connect(lambda: fired.append(1))
    data.start(1000)
    _force(activity, AWAY)
    _force(activity, ACTIVE)
    if reason == "hide":
        _force(activity, AWAY)
    elif reason == "stop":
        data.stop()
    else:
        sip.delete(owner)
    QApplication.processEvents()
    assert not fired


def test_frame_clock_pauses_with_the_window_and_preserves_a_screen_lock(activity):
    from ui.frame_clock import FrameClock

    clock = FrameClock()
    clock.set_paused("locked", True)
    with patch("ui.frame_clock.frame_clock", return_value=clock):
        activity.note_window(False)
        assert activity.state() == AWAY and clock.is_paused()
        clock.set_paused("locked", False)
        assert clock.is_paused()
        clock.set_paused("locked", True)
        activity._shown = None
        activity.refresh()
        assert activity.state() == ACTIVE and clock.is_paused()
        clock.set_paused("locked", False)
        assert not clock.is_paused()


def test_window_jobs_share_one_thread_and_survive_a_failed_job():
    from ui.window_presence import _run_in_thread

    done = threading.Event()
    calls = []

    def fail():
        calls.append(threading.current_thread())
        raise OSError("проверка очереди")

    def end():
        calls.append(threading.current_thread())
        done.set()

    _run_in_thread(fail)
    _run_in_thread(end)
    assert done.wait(timeout=3)
    assert calls[0] is calls[1] and calls[0] is not threading.current_thread()


def test_tray_supports_weak_references_for_qt_slots():
    from app.feature_facades.tray import TrayFeature

    tray = TrayFeature(None, None, None)
    assert weakref.ref(tray)() is tray
    QTimer.singleShot(0, tray._run_scheduled_window_opacity_save_worker_start)
    QApplication.processEvents()


@pytest.mark.parametrize("access_denied", [True, False])
def test_native_event_falls_back_to_qt_without_invalid_pointer(access_denied, monkeypatch):
    from main import window_lifecycle as lifecycle

    class Frame:
        def nativeEvent(self, *args):
            if access_denied:
                raise PermissionError("рабочий стол заблокирован")
            return False, None

    class Window(lifecycle.WindowLifecycleMixin, Frame):
        pass

    seen = []
    monkeypatch.setattr(lifecycle, "native_message_id", lambda message: 0)
    monkeypatch.setattr(lifecycle, "_NATIVE_EVENT_ERRORS_SEEN", set())
    monkeypatch.setattr(lifecycle, "log", lambda *args: seen.append(args))
    window = Window()
    for _ in range(3):
        assert window.nativeEvent(b"test", None) == (False, 0)
    assert len(seen) == int(access_denied)
