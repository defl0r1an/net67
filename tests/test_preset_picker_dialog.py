"""Настоящее окно и очередь работников. Сеть и запуск обхода заменены на стенд."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace as NS

import pytest
from PyQt6.QtCore import QCoreApplication, QEvent, Qt, QTimer
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QWidget

from blockcheck.preset_scan import Candidate, Measurement, ScanReport, Sites
from blockcheck.preset_scan_worker import PresetScanWorker
from diagnostics.services import SCOPE_FULL, build_services
from presets.ui.common.user_presets_page import UserPresetsPageBase
from presets.ui.preset_picker import PresetPickerDialog


def _wait(condition):
    until = time.monotonic() + 5
    while not condition() and time.monotonic() < until:
        QTest.qWait(15)
    assert condition()


def _report():
    sites = Sites(tuple(build_services(SCOPE_FULL, ()).values()), frozenset({"www.deepl.com"}))
    gains = frozenset({"discord.com", "www.youtube.com"})
    good = sites.coverage(sites.hosts - sites.unresolved)
    return ScanReport(
        sites=sites,
        current=sites.coverage(good.hits - gains), direct=sites.coverage(good.hits - gains),
        attempts=5, winner=Measurement(Candidate("best.txt", "Лучший пример", "abc", "cfg"), good), gained=gains,
    )


class _Scan:
    def __init__(self):
        self.report = _report()
        self.stopped = False
        self.error = ""
        self.current = True
        self.checks = []
        self.already_selected = False
        self.starts = []
        self.restored = []
        self.wait = threading.Event()
        self.wait.set()

    def run(self, progress):
        self.starts.append(threading.current_thread())
        progress("Сравниваем пресеты", 1, 5)
        self.wait.wait(4)

    def stop(self):
        self.stopped = True
        self.wait.set()

    def restore(self):
        self.restored.append(threading.current_thread())
        return True

    def choice_is_current(self):
        self.checks.append(threading.current_thread())
        return self.current


@pytest.fixture
def ui():
    app = QApplication.instance() or QApplication([])
    parent = QWidget()
    parent.resize(640, 480)
    parent.show()
    scan = _Scan()
    modes = []

    def make(*, all_presets):
        modes.append(all_presets)
        return PresetScanWorker(scan)

    dialog = PresetPickerDialog(parent, create_worker=make)
    dialog.show()
    QTest.qWait(30)
    yield NS(dialog=dialog, scan=scan, modes=modes, make=make, parent=parent)
    scan.wait.set()
    _wait(lambda: not dialog._busy)
    if dialog.isVisible():
        dialog.reject()
        _wait(lambda: not dialog.isVisible())
    parent.close()
    parent.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


@pytest.mark.parametrize("full", [True, False])
def test_explicit_start_and_separate_selection_on_gui_thread(ui, full):
    dialog, scan = ui.dialog, ui.scan
    assert not scan.starts and not dialog.file_name
    assert "BlockCheck" in dialog.description.text()
    assert dialog.yesButton.accessibleName() == "Начать подбор"
    dialog.all_presets.setChecked(full)
    dialog.yesButton.click()
    _wait(lambda: not dialog._busy)
    assert ui.modes == [full]
    assert scan.restored == [threading.current_thread()] and scan.starts[0] != threading.current_thread()
    assert dialog.phase.text() == "Лучший пример"
    assert "Discord" in dialog.note.text() and "YouTube" in dialog.note.text()
    assert "DeepL" in dialog.note.text() and f"из {len(scan.report.sites.hosts)}" in dialog.description.text()
    assert dialog.yesButton.accessibleName() == "Выбрать пресет"
    assert not dialog.file_name
    dialog.yesButton.click()
    _wait(lambda: not dialog.isVisible())
    assert dialog.file_name == "best.txt" and dialog.result() == 1
    assert len(scan.checks) == 1 and scan.checks[0] != threading.current_thread()
    assert len(scan.restored) == 1


def test_changed_file_prevents_selection(ui):
    ui.dialog.yesButton.click()
    _wait(lambda: not ui.dialog._busy)
    ui.scan.current = False
    ui.dialog.yesButton.click()
    _wait(lambda: not ui.dialog._busy)
    assert ui.dialog.isVisible() and not ui.dialog.file_name
    assert ui.dialog.yesButton.isEnabled()
    assert "изменился" in ui.dialog.phase.text()


def test_current_preset_needs_no_restart_or_new_choice(ui):
    report = ui.scan.report
    report.direct = None
    report.winner = None
    report.attempts = 0
    report.message = "Текущий пресет работает."
    ui.dialog.yesButton.click()
    _wait(lambda: not ui.dialog._busy)
    assert ui.dialog.phase.text() == report.message
    assert "Без обхода" not in ui.dialog.description.text()
    assert "С текущим" in ui.dialog.description.text()
    assert ui.dialog.all_presets.isVisible() and not ui.dialog.file_name
    assert ui.dialog.yesButton.text() == "Повторить"


def test_closing_while_checking_selection_cannot_choose_it(ui):
    dialog = ui.dialog
    dialog.yesButton.click()
    _wait(lambda: not dialog._busy)
    started = threading.Event()
    ui.scan.wait.clear()

    def verify():
        started.set()
        ui.scan.wait.wait(3)
        return True

    ui.scan.choice_is_current = verify
    dialog.yesButton.click()
    _wait(started.is_set)
    dialog.reject()
    _wait(lambda: not dialog.isVisible())
    assert not dialog.file_name and not dialog.result()
    assert len(ui.scan.restored) == 1


def test_stopping_with_escape_waits_for_restore(ui):
    ui.scan.wait.clear()
    ui.dialog.yesButton.click()
    _wait(lambda: ui.dialog.phase.text() == "Сравниваем пресеты")
    QTest.keyClick(ui.dialog, Qt.Key.Key_Escape)
    _wait(lambda: not ui.dialog._busy)
    assert ui.scan.stopped and not ui.dialog.file_name
    assert ui.scan.restored == [threading.current_thread()]
    assert "остановлен" in ui.dialog.phase.text()
    assert ui.dialog.yesButton.isVisible()


def test_app_exit_waits_for_worker(ui):
    ui.scan.wait.clear()
    ui.dialog.yesButton.click()
    _wait(lambda: bool(ui.scan.starts))
    done = []
    assert ui.dialog.request_exit_restore(done.append)
    _wait(lambda: done == [True] and not ui.dialog.isVisible())
    assert ui.scan.stopped and not ui.dialog.file_name
    assert not ui.dialog.request_exit_restore(done.append)


def test_failed_restore_is_visible_and_has_no_select_action(ui):
    ui.scan.error = "Обход не запустился"
    ui.dialog.yesButton.click()
    _wait(lambda: not ui.dialog._busy)
    assert ui.dialog.phase.text() == ui.scan.error
    assert ui.dialog.yesButton.text() == "Повторить"
    assert not ui.dialog.file_name


def test_existing_choice_is_not_selected_again(ui):
    ui.scan.already_selected = True
    ui.dialog.yesButton.click()
    _wait(lambda: not ui.dialog._busy)
    assert "уже выбран" in ui.dialog.note.text()
    assert not ui.dialog.yesButton.isVisible() and not ui.dialog.file_name


def test_page_sends_only_confirmed_preset_through_usual_activation(ui):
    ui.dialog.hide()
    calls = []
    page = NS(_preset_picker=None, _create_preset_scan_worker=ui.make, _cleanup_in_progress=False,
              _preset_write_action_running=lambda: False, _has_pending_preset_write_action=lambda: False,
              window=lambda: ui.parent, _on_activate_preset=calls.append)

    def pick():
        dialog = page._preset_picker
        dialog.yesButton.click()
        _wait(lambda: not dialog._busy)
        assert not calls
        dialog.yesButton.click()

    QTimer.singleShot(20, pick)
    UserPresetsPageBase._on_scan_clicked(page)
    assert calls == ["best.txt"] and page._preset_picker is None
