"""Менеджер Telegram не блокирует окно и не меняет настройки по сигналу состояния."""

from __future__ import annotations

import sys
import threading
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6 import sip
from PyQt6.QtCore import QCoreApplication
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import QApplication

from app import ui_thread_marshaller
from app.feature_facades.telegram_proxy import build_telegram_proxy_feature
from main import post_startup_threading


@pytest.mark.parametrize("loaded, closing", [(False, False), (False, True), (True, False)])
def test_tray_prepares_manager_outside_window_and_connects_inside(monkeypatch, loaded, closing):
    app = QApplication.instance() or QApplication([])
    marshaller = ui_thread_marshaller.QtUiThreadMarshaller()
    monkeypatch.setattr(ui_thread_marshaller, "shared_ui_thread_marshaller", lambda: marshaller)
    if loaded:
        monkeypatch.setitem(sys.modules, "telegram_proxy.manager", SimpleNamespace(_shared_proxy_manager=Mock()))
    else:
        monkeypatch.delitem(sys.modules, "telegram_proxy.manager", raising=False)

    jobs, connections, threads = [], [], []
    monkeypatch.setattr(
        post_startup_threading,
        "enqueue_subsystem_task",
        lambda name, task, action: jobs.append(action),
    )
    manager = SimpleNamespace(
        status_changed=SimpleNamespace(connect=lambda slot: connections.append((slot, threading.current_thread()))),
        is_running=False,
    )

    def get_manager():
        threads.append(threading.current_thread())
        return manager

    proxy = replace(build_telegram_proxy_feature(), get_proxy_manager=get_manager)
    callback = Mock()
    retry = Mock()
    monkeypatch.setattr(type(proxy), "_schedule_tray_toggle_start", retry)
    proxy.connect_status_changed(callback)
    if loaded:
        assert not jobs and threads == [threading.current_thread()]
    else:
        assert not threads and not connections and "загрузка" in proxy.status_label()
        proxy.toggle_async()
        assert not threads and proxy._tray_toggle_state.pending_count == 1
        worker = threading.Thread(target=jobs.pop())
        worker.start()
        worker.join(timeout=3)
        assert not worker.is_alive() and not connections
        assert threads == [worker]
        if closing:
            proxy._tray_toggle_state.closing = True
        QCoreApplication.processEvents()
    assert connections == ([] if closing else [(callback, threading.current_thread())])
    if not loaded and not closing:
        callback.assert_called_once_with(False)
        retry.assert_called_once()
    else:
        callback.assert_not_called()
        retry.assert_not_called()
    assert app is not None


@pytest.mark.parametrize("started", [True, False])
def test_only_successful_manual_tray_launch_saves_the_choice(started):
    manager = SimpleNamespace(start_proxy=Mock(return_value=started))
    save = Mock()
    proxy = replace(build_telegram_proxy_feature(), get_start_config=Mock(return_value=Mock()), set_enabled=save)
    proxy.create_start_worker(manager=manager).run()
    save.assert_not_called()
    proxy._create_tray_start_worker(1, manager=manager).run()
    if started:
        save.assert_called_once_with(True)
    else:
        save.assert_not_called()


def test_runtime_status_is_informational_and_tolerates_menu_deletion():
    from tray import SystemTrayManager

    app = QApplication.instance() or QApplication([])
    manager = SystemTrayManager.__new__(SystemTrayManager)
    manager._tray_feature = SimpleNamespace(
        telegram_proxy_label=lambda: "Telegram Proxy: выкл",
        set_telegram_proxy_enabled=Mock(),
    )
    action = manager._tg_proxy_action = QAction()
    manager._network_status_action = action
    manager._on_tg_proxy_status_changed(False)
    assert action.text() == "Telegram Proxy: выкл"
    sip.delete(action)
    manager._on_tg_proxy_status_changed(True)
    manager._sync_menu_network_status()
    manager._tray_feature.set_telegram_proxy_enabled.assert_not_called()
    assert app is not None
