from __future__ import annotations

import threading
import time
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QCoreApplication, QEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QWidget

from orchestra import public as selection
from presets.ui.native_selection import NativeSelectionDialog


def _wait(condition):
    until = time.monotonic() + 4
    while not condition() and time.monotonic() < until:
        QTest.qWait(15)
    assert condition()


@pytest.fixture
def parent():
    app = QApplication.instance() or QApplication([])
    parent = QWidget()
    parent.resize(800, 600)
    parent.show()
    yield parent
    parent.close()
    parent.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def test_select_only_prepares_on_click_in_worker(parent, tmp_path):
    made = []

    def prepare(**args):
        made.append((threading.current_thread(), args))
        return "Автоподбор для сайтов.txt"

    dialog = NativeSelectionDialog(parent, prepare=prepare, root=tmp_path, is_running=lambda: False)
    dialog.show()
    _wait(lambda: not dialog._busy)
    assert not made and dialog.table.isHidden()
    assert dialog.yesButton.accessibleName() == "Выбрать пресет"
    assert dialog.refresh.accessibleName() == "Обновить список решений"
    assert "программ" in dialog.mode.accessibleName()
    dialog.mode.setCurrentIndex(1)
    dialog.yesButton.click()
    assert not made and "exe" in dialog.notice.text()
    dialog.programs.setText("Discord.exe, chrome.exe")
    dialog.yesButton.click()
    _wait(lambda: bool(dialog.file_name))
    assert made[0][0] != threading.main_thread()
    assert made[0][1] == dict(mode="only", programs=("Discord.exe", "chrome.exe"))
    assert dialog.file_name == "Автоподбор для сайтов.txt"


def _sample():
    return selection.NativeStatus(2, 1, (), (
        selection.SiteChoice("example.org", "tls", "multisplit", locked=True, successes=5),
        selection.SiteChoice("voice.test#6", "discord", "pass", successes=1),
    ), "Голосовой канал открыт")


def test_undo_is_reachable_without_rows_and_cannot_reset_again(parent, tmp_path, monkeypatch):
    done = []
    monkeypatch.setattr(selection, "read_status", lambda root: _sample() if done else selection.NativeStatus(can_undo_reset=True))
    monkeypatch.setattr(selection, "undo_reset", lambda root, **kw: done.append((root, threading.current_thread())))
    clear = Mock()
    monkeypatch.setattr(selection, "clear_learned", clear)
    dialog = NativeSelectionDialog(parent, root=tmp_path, is_running=lambda: False)
    dialog.show()
    _wait(lambda: not dialog._busy)
    assert dialog.clear.isVisible() and dialog.clear.accessibleName() == "Отменить сброс"
    assert not dialog.pin.isVisible()
    dialog.clear.click()
    _wait(lambda: not dialog._busy)
    assert done[0][0] == tmp_path and done[0][1] is not threading.main_thread()
    assert dialog.table.isVisible() and dialog.pin.isVisible() and dialog.clear.text() == "Сбросить обучение"
    clear.assert_not_called()
    dialog.reject()


def test_site_dialog_knows_parent_domain_and_refuses_live_changes(parent, tmp_path, monkeypatch):
    monkeypatch.setattr(selection, "read_status", lambda root: _sample())
    dialog = NativeSelectionDialog(parent, host="WWW.Example.org", root=tmp_path, is_running=lambda: True)
    dialog.show()
    _wait(lambda: not dialog._busy)
    assert dialog.model.rowCount() == 1 and dialog._choice().host == "example.org"
    assert not dialog.pin.isEnabled() and not dialog.clear.isEnabled()
    assert dialog.yesButton.isHidden() and dialog.calls.text() == "Голосовой канал открыт"
    dialog.search.setText("voice.test#6")
    assert dialog.model.index(0, 0).data() == "voice.test (IPv6)"
    assert dialog.model.index(0, 2).data() == "Напрямую"
    dialog.search.setText("other.net")
    assert not dialog._choice() and not dialog.pin.isEnabled()
    dialog.reject()


def test_pin_changes_only_the_selected_row(parent, tmp_path, monkeypatch):
    monkeypatch.setattr(selection, "read_status", lambda root: _sample())
    command = Mock()
    monkeypatch.setattr(selection, "set_pinned", command)
    dialog = NativeSelectionDialog(parent, host="voice.test", root=tmp_path, is_running=lambda: False)
    dialog.show()
    _wait(lambda: not dialog._busy)
    assert dialog.pin.isEnabled()
    dialog.pin.click()
    _wait(lambda: not dialog._busy)
    assert command.call_args.args == (tmp_path, _sample().choices[1], True)
    dialog.reject()


def test_read_finished_after_dialog_destroyed(parent, tmp_path, monkeypatch):
    started, resume, ended = (threading.Event() for _ in range(3))

    def load(_):
        started.set()
        resume.wait(2)
        ended.set()
        return _sample()

    monkeypatch.setattr(selection, "read_status", load)
    dialog = NativeSelectionDialog(parent, host="example.org", root=tmp_path, is_running=lambda: False)
    dialog.show()
    _wait(started.is_set)
    dialog.reject()
    dialog.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    resume.set()
    _wait(ended.is_set)
    QTest.qWait(10)


def test_failed_load_can_retry(parent, tmp_path, monkeypatch):
    monkeypatch.setattr(selection, "read_status", Mock(side_effect=[RuntimeError("Файл занят"), _sample()]))
    dialog = NativeSelectionDialog(parent, root=tmp_path, is_running=lambda: False)
    dialog.show()
    _wait(lambda: not dialog._busy)
    assert "занят" in dialog.notice.text()
    dialog.refresh.click()
    _wait(lambda: not dialog._busy)
    assert dialog.model.rowCount() == 2 and not dialog.notice.text()
    dialog.reject()


def test_journal_preserves_filter_and_displays_newest_first(parent, tmp_path, monkeypatch):
    from dataclasses import replace

    sample = replace(_sample(), recent=("Первое событие", "Второе событие"))
    monkeypatch.setattr(selection, "read_status", lambda root: sample)
    dialog = NativeSelectionDialog(parent, host="voice.test", root=tmp_path, is_running=lambda: False)
    dialog.show()
    _wait(lambda: not dialog._busy)
    assert dialog.model.data(dialog.model.index(0, 1), 0) == "Discord"
    assert dialog.table.columnWidth(1) >= dialog.table.fontMetrics().horizontalAdvance("Discord") + 30
    dialog.history.setFocus()
    from PyQt6.QtCore import Qt
    QTest.keyClick(dialog.history, Qt.Key.Key_Space)
    assert dialog.history.accessibleName() == "Показать решения"
    assert dialog.table.isHidden() and dialog.actions.isHidden()
    assert dialog.journal.toPlainText().splitlines() == ["Второе событие", "Первое событие"]
    dialog.history.click()
    assert dialog.search.text() == "voice.test" and dialog.model.rowCount() == 1
    assert not dialog.table.isHidden()
    dialog.reject()


def test_only_a_manual_pin_offers_unpin(parent, tmp_path, monkeypatch):
    from dataclasses import replace

    chosen, learning = _sample().choices
    pinned = replace(chosen, host="pinned.test", manual=True)
    status = selection.NativeStatus(3, 2, (), (chosen, pinned, learning))
    monkeypatch.setattr(selection, "read_status", lambda root: status)
    dialog = NativeSelectionDialog(parent, root=tmp_path, is_running=lambda: False)
    dialog.show()
    _wait(lambda: not dialog._busy)
    assert "Готовых решений — 2" in dialog.summary.text()
    for row, (state, action) in enumerate((
        ("Подобрана", "Закрепить"),
        ("Вручную", "Открепить"),
        ("Подбор", "Закрепить"),
    )):
        dialog.table.selectRow(row)
        assert dialog.model.index(row, 3).data() == state
        assert dialog.pin.text() == action
        assert dialog.pin.accessibleName().startswith(action)
    dialog.reject()
