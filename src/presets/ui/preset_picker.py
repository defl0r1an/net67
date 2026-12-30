"""Выбор готового пресета по результатам BlockCheck."""

from __future__ import annotations

import logging

from PyQt6.QtCore import Qt
from qfluentwidgets import BodyLabel, CaptionLabel, CheckBox, ProgressBar, StrongBodyLabel, SubtitleLabel

from blockcheck.preset_scan import QUICK_PRESETS
from ui.accessibility import set_control_accessibility
from ui.fluent_dialog import MessageBoxBase
from ui.fluent_widgets import set_tooltip
from ui.one_shot_worker_runtime import OneShotWorkerRuntime

logger = logging.getLogger(__name__)


def _button(button, text):
    button.setText(text)
    set_control_accessibility(button, name=text)


def _short_list(names):
    text = ", ".join(names[:4])
    if len(names) > 4:
        text += f" и ещё {len(names) - 4}"
    return text


class PresetPickerDialog(MessageBoxBase):
    def __init__(self, parent, *, create_worker):
        super().__init__(parent)
        self._create_worker = create_worker
        self._worker = OneShotWorkerRuntime()
        self._scan = None
        self._busy = False
        self._exit_callback = None
        self._closing = False
        self.file_name = ""
        self.setWindowTitle("Подбор пресета")
        self.setClosableOnMaskClicked(False)
        self.widget.setFixedWidth(min(510, max(320, parent.width() - 48)))
        self.viewLayout.setContentsMargins(24, 20, 24, 16)
        self.viewLayout.setSpacing(10)
        self.buttonLayout.setContentsMargins(24, 16, 24, 16)
        self.buttonGroup.setFixedHeight(65)
        self.title = SubtitleLabel(self.windowTitle(), self.widget)
        self.description = BodyLabel(self.widget)
        self.all_presets = CheckBox("Проверить все встроенные пресеты", self.widget)
        self.all_presets.toggled.connect(self._explain)
        self.phase = StrongBodyLabel(self.widget)
        self.progress = ProgressBar(self.widget)
        self.progress.setAccessibleName("Ход проверки пресетов")
        self.note = CaptionLabel(self.widget)
        for label in (self.description, self.phase, self.note):
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
        for item in (self.title, self.description, self.all_presets, self.phase, self.progress, self.note):
            self.viewLayout.addWidget(item)
        self.progress.hide()
        self.phase.hide()
        self._explain()
        _button(self.yesButton, "Начать подбор")
        _button(self.cancelButton, "Закрыть")

    def _explain(self):
        amount = "все встроенные пресеты" if self.all_presets.isChecked() else f"до {len(QUICK_PRESETS)} встроенных пресетов"
        self.description.setText(
            f"Сравним {amount} на полном списке сайтов BlockCheck, включая ваши домены."
        )
        self.note.setText(
            ("Проверка займёт больше времени. " if self.all_presets.isChecked() else "")
            + "Во время подбора связь может прерываться. После проверки вернём прежний режим обхода."
        )
        self.note.show()
        set_tooltip(self.note, "")
        set_tooltip(self.description, "")

    def validate(self) -> bool:
        if self._busy or self._closing:
            return False
        if self._scan is not None and self._scan.report and self._scan.report.winner:
            from blockcheck.preset_scan_worker import PresetChoiceCheckWorker

            self._busy = True
            self.yesButton.setEnabled(False)
            try:
                self._worker.start_qthread_worker(
                    worker_factory=lambda _request_id: PresetChoiceCheckWorker(self._scan),
                    on_finished=self._choice_checked,
                )
            except Exception:
                logger.exception("Не удалось сверить пресет")
                self._retry("Не удалось прочитать пресет. Повторите подбор.")
            return False
        self._busy = True
        self.yesButton.hide()
        self.all_presets.hide()
        self.description.hide()
        self.phase.show()
        self.progress.show()
        self.note.show()
        self.note.setText("После остановки вернём прежний режим обхода.")
        _button(self.cancelButton, "Остановить")
        self.cancelButton.setFocus()
        self._progress("Готовим проверку", 0, 0)
        try:
            self._worker.start_qthread_worker(
                worker_factory=lambda _request_id: self._create_worker(all_presets=self.all_presets.isChecked()),
                bind_worker=self._bind,
            )
        except Exception:
            logger.exception("Не удалось запустить подбор пресета")
            self._retry("Не удалось начать проверку. Повторите попытку.")
        return False

    def _bind(self, worker):
        self._scan = worker.scan
        worker.progress.connect(self._progress, Qt.ConnectionType.QueuedConnection)
        worker.finished.connect(self._finished, Qt.ConnectionType.QueuedConnection)

    def _choice_checked(self, worker):
        self._busy = False
        callback, self._exit_callback = self._exit_callback, None
        if self._scan.stopped or callback is not None:
            self.reject()
            if callback is not None:
                callback(False)
        elif not worker.valid:
            self._retry("Пресет изменился. Запустите подбор заново.")
        else:
            self.file_name = self._scan.report.winner.candidate.file_name
            self._closing = True
            self.accept()

    def _progress(self, text, done, total):
        if not self._busy or (self._scan and self._scan.stopped):
            return
        self.phase.setText(text)
        self.progress.setRange(0, max(1, total))
        self.progress.setValue(done)

    def _retry(self, message):
        self._busy = False
        self._scan = None
        self.phase.setText(message)
        self.phase.show()
        self.progress.hide()
        self.description.show()
        self.all_presets.show()
        self._explain()
        self.yesButton.show()
        self.yesButton.setEnabled(True)
        self.cancelButton.setEnabled(True)
        _button(self.yesButton, "Повторить")
        _button(self.cancelButton, "Закрыть")

    def _finished(self):
        if not self._busy:
            return
        self._busy = False
        scan = self._scan
        restored = scan.restore()
        callback, self._exit_callback = self._exit_callback, None
        if callback is not None:
            self.reject()
            callback(restored)
            return
        if scan.error:
            self._retry(scan.error)
            return
        if scan.stopped or scan.report is None:
            self._retry("Подбор остановлен. Выбранный пресет сохранён.")
            return
        report = scan.report
        self.progress.hide()
        self.description.show()
        self.cancelButton.setEnabled(True)
        _button(self.cancelButton, "Закрыть")
        counts = []
        if report.direct is not None:
            counts.append(f"Без обхода {len(report.direct.hits)}")
        if report.current is not None:
            counts.append(f"С текущим {len(report.current.hits)}")
        if report.winner:
            counts.append(f"С найденным {len(report.winner.coverage.hits)}")
        self.description.setText(f"Ответили по HTTPS (из {len(report.sites.hosts)} адресов)\n" + " · ".join(counts))
        set_tooltip(self.description, "Если проверка повторялась, учитываем адреса, ответившие оба раза.")
        notes = []
        details = []
        if report.winner:
            self.phase.setText(report.winner.candidate.label)
            names = report.sites.labels(report.gained)
            notes.append("Новые ответы при двух проверках — " + _short_list(names) + ".")
            details.append("Новые ответы HTTPS\n" + ", ".join(sorted(report.gained)))
            if scan.already_selected:
                notes.append("Этот пресет уже выбран. Включите обход на главной странице.")
                self.yesButton.hide()
            else:
                self.yesButton.show()
                _button(self.yesButton, "Выбрать пресет")
        else:
            self.phase.setText(report.message)
            self._scan = None
            self.yesButton.show()
            self.all_presets.show()
            _button(self.yesButton, "Повторить")
        if report.attempts:
            notes.append(f"Проверено пресетов — {report.attempts - report.failed}.")
        if report.failed:
            notes.append(f"Не запустилось — {report.failed}.")
        if report.sites.unresolved:
            notes.append("Без адреса — " + _short_list(report.sites.labels(report.sites.unresolved)) + ".")
            details.append("Не удалось определить адрес\n" + ", ".join(sorted(report.sites.unresolved)))
        self.note.setText(" ".join(notes))
        self.note.setVisible(bool(notes))
        if details:
            set_tooltip(self.note, "\n\n".join(details))

    def reject(self):
        if self._closing:
            return
        if self._busy:
            if self._worker.is_queued():
                self._worker.stop(blocking=False)
                self._busy = False
            else:
                self.phase.setText("Останавливаем подбор…")
                self.cancelButton.setEnabled(False)
                self._scan.stop()
                return
        self._closing = True
        super().reject()

    def request_exit_restore(self, on_done) -> bool:
        if not self._busy:
            return False
        self.reject()
        if not self._busy:
            return False
        self._exit_callback = on_done
        return True
