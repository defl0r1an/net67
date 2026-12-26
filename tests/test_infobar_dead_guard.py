"""Плашка, закрытая до показа окна, не ломает следующие."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"

SCRIPT = """
import sys
from PyQt6.QtCore import QCoreApplication, QEvent
from PyQt6.QtWidgets import QApplication, QWidget
errors = []
sys.excepthook = lambda kind, value, tb: errors.append(str(value))
app = QApplication([])
from qfluentwidgets import InfoBar
if sys.argv[1] == "guard":
    from ui.infobar_dead_guard import install_infobar_dead_bar_guard
    install_infobar_dead_bar_guard()
window = QWidget(); window.resize(600, 400)
early = InfoBar.info("a", "b", duration=-1, parent=window)
early.close()          # закрыта, пока окна ещё нет
window.show()          # Qt показывает её вместе с окном
QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
app.processEvents()
second = InfoBar.info("c", "d", duration=-1, parent=window)
app.processEvents()
third = InfoBar.info("e", "f", duration=-1, parent=window)
app.processEvents()
second.close()
app.processEvents()
print("errors", errors)
"""


def _run(mode: str) -> str:
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH=str(SRC))
    done = subprocess.run([sys.executable, "-c", SCRIPT, mode], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return done.stdout + done.stderr


def test_stale_bars_are_removed_even_in_a_different_window():
    from types import SimpleNamespace
    from PyQt6 import sip
    from PyQt6.QtCore import QObject
    from ui.infobar_dead_guard import _drop_dead

    live, stale = QObject(), QObject()
    manager = SimpleNamespace(infoBars={1: [stale, live], 2: [live]})
    sip.delete(stale)
    assert _drop_dead(manager) == 1
    assert _drop_dead(manager) == 0
    assert manager.infoBars == {1: [live], 2: [live]}


def test_late_add_and_remove_skip_a_deleted_argument():
    from PyQt6 import sip
    from PyQt6.QtCore import QObject
    from ui.infobar_dead_guard import install_infobar_dead_bar_guard

    class Manager:
        def __init__(self):
            self.infoBars = {}

        def add(self, bar):
            return bar.parent()

        def remove(self, bar):
            return bar.parent()

    install_infobar_dead_bar_guard(Manager)
    manager = Manager()
    owner = QObject()
    bar = QObject(owner)
    assert manager.add(bar) is owner
    assert manager.remove(bar) is owner
    sip.delete(bar)
    manager.remove(bar)
    manager.add(bar)


def test_the_next_bars_are_shown():
    assert "errors []" in _run("guard")


def test_the_guard_is_installed_at_start():
    text = (SRC / "main" / "qt_runtime.py").read_text(encoding="utf-8")
    assert "install_infobar_dead_bar_guard()" in text
