"""Циклы с таймерами Qt освобождаем в потоке окна. Сборка в фоновой задаче могла уничтожить ещё живой виджет."""

from __future__ import annotations

import gc
import time

from PyQt6.QtCore import QObject, Qt, QTimer

from log.log import log

CHECK_MS = 1000
# Лёгкий шаг смотрит только новые объекты, старые — одна полная сборка (замер 26.12.2026 на 3.13.5 и 3.14.6: после 400
# лёгких шагов из 5000 старых не ушёл ни один). Сколько новых объектов должно пережить лёгкие шаги, чтобы её сделать:
FULL_AFTER_NEW = 200_000
FREEZE_AFTER_S = 60.0  # запуск закончен, запасные страницы построены: оставшееся живёт до выхода
SLOW_MS = 300


class GuiGarbageCollector(QObject):
    def __init__(self, parent: QObject, *, collector=gc, clock=time.perf_counter) -> None:
        super().__init__(parent)
        self._gc = collector
        self._clock = clock
        self._threshold = max(1, int(collector.get_threshold()[0]))
        self._born_at = clock()
        self._frozen = False
        self._survived = 0  # новых объектов, переживших лёгкие шаги после прошлой полной сборки
        self._told_slow = False
        self._restore_enabled = collector is gc and gc.isenabled()
        collector.disable()
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.VeryCoarseTimer)
        self._timer.setInterval(CHECK_MS)
        self._timer.timeout.connect(self.check)
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()
        if self._gc is gc and self._frozen:
            gc.unfreeze()
            self._frozen = False
        if self._restore_enabled:
            gc.enable()
            self._restore_enabled = False

    def check(self) -> None:
        new = self._gc.get_count()[0]
        if new < self._threshold:
            return
        started = self._clock()
        freeze = not self._frozen and started - self._born_at >= FREEZE_AFTER_S
        full = not freeze and self._survived >= FULL_AFTER_NEW
        gone = self._gc.collect(2 if full else 1)
        if full or freeze:
            self._survived = 0
        else:
            self._survived += max(0, new - gone)
        if freeze:
            self._frozen = True
            self._gc.freeze()
        took_ms = (self._clock() - started) * 1000
        if took_ms < SLOW_MS:
            return
        if not self._told_slow:
            self._told_slow = True
            log(f"Сборка мусора Python держала окно {took_ms:.0f} мс ({'полная' if full else 'новые объекты'})", "INFO")


def install_gui_garbage_collector(app) -> GuiGarbageCollector:
    current = getattr(app, "_net67_gc", None)
    if current is None:
        current = GuiGarbageCollector(app)
        app._net67_gc = current
        app.aboutToQuit.connect(current.stop)
    return current


__all__ = ["GuiGarbageCollector", "install_gui_garbage_collector"]
