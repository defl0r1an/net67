"""Выбор пресета и локальные решения по сайтам. Данные не запрашиваются в потоке окна."""

from __future__ import annotations

from functools import partial

from PyQt6.QtCore import QAbstractTableModel, QModelIndex, Qt, QThreadPool, pyqtSignal
from PyQt6.QtWidgets import QAbstractItemView, QHeaderView, QHBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel, CaptionLabel, ComboBox, FluentIcon, LineEdit, PushButton,
    PlainTextEdit, SubtitleLabel, TableView, ToolButton,
)

from core.runtime.signal_gate import SignalGate
from orchestra.public import NativeStatus
from presets.native_selection import NativeDecisions
from ui.accessibility import set_control_accessibility, set_state_text
from ui.fluent_dialog import MessageBox, MessageBoxBase
from ui.fluent_widgets import set_tooltip


class _Sites(QAbstractTableModel):
    HEADERS = ("Сайт", "Связь", "Стратегия", "Состояние")

    def __init__(self, parent):
        super().__init__(parent)
        self.rows = ()

    def filter(self, items, query: str):
        query = query.strip().casefold().rstrip(".")
        bare = query.removesuffix("#6")
        self.beginResetModel()
        self.rows = tuple(
            item for item in items
            if not query or query in item.host.casefold() or query in item.pool.casefold()
            or bare.endswith("." + item.host.removesuffix("#6").casefold())
        )
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.HEADERS)

    def headerData(self, section, orientation, role):
        if (role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal
                and 0 <= section < len(self.HEADERS)):
            return self.HEADERS[section]
        return None

    def data(self, index, role):
        if not index.isValid() or not 0 <= index.row() < len(self.rows):
            return None
        if role not in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole, Qt.ItemDataRole.AccessibleTextRole):
            return None
        item = self.rows[index.row()]
        state = "Вручную" if item.manual else ("Подобрана" if item.locked else "Подбор")
        if role == Qt.ItemDataRole.ToolTipRole and index.column() == 3:
            return f"Успешных соединений — {item.successes}. Неудачных — {item.failures}."
        host = item.host.removesuffix("#6") + (" (IPv6)" if item.host.endswith("#6") else "")
        pool = "Discord" if item.pool == "discord" else item.pool.upper()
        return (host, pool, "Напрямую" if item.strategy == "pass" else item.strategy, state)[index.column()]


class NativeSelectionDialog(MessageBoxBase):
    _result = pyqtSignal(str, object, str)

    def __init__(self, parent, *, prepare=None, host="", root=None, is_running=None):
        super().__init__(parent)
        self._decisions = NativeDecisions(root=root, is_running=is_running)
        self._prepare = prepare
        self._gate = SignalGate()
        self._busy = False
        self._closing = False
        self._running = False
        self._status = NativeStatus()
        self.file_name = ""
        self._result.connect(self._receive, Qt.ConnectionType.QueuedConnection)
        self.finished.connect(self._finish)
        self.destroyed.connect(self._gate.close)
        self._build(parent, host)
        self._refresh()

    def _build(self, parent, host):
        panel = self.widget
        panel.setFixedWidth(min(768, max(430, parent.width() - 48)))
        self.viewLayout.setSpacing(10)
        self.viewLayout.setContentsMargins(22, 18, 22, 14)
        self.buttonLayout.setContentsMargins(22, 14, 22, 16)
        title = "Автоподбор для сайтов" if self._prepare else "Решения для сайта"
        self.setWindowTitle(title)
        heading = QHBoxLayout()
        heading.addWidget(SubtitleLabel(title, panel))
        heading.addStretch(1)
        self.history = PushButton("Журнал", panel)
        set_control_accessibility(self.history, name="Последние события автоподбора")
        self.history.setCheckable(True)
        self.history.hide()
        heading.addWidget(self.history)
        self.refresh = ToolButton(FluentIcon.UPDATE, panel)
        set_control_accessibility(self.refresh, name="Обновить список решений")
        set_tooltip(self.refresh, "Обновить список решений")
        self.refresh.clicked.connect(self._refresh)
        heading.addWidget(self.refresh)
        self.viewLayout.addLayout(heading)
        self.yesButton.setText("Выбрать пресет")
        self.yesButton.setVisible(self._prepare is not None)
        self.cancelButton.setText("Закрыть")
        set_control_accessibility(self.yesButton, name=self.yesButton.text())
        set_control_accessibility(self.cancelButton, name=self.cancelButton.text())
        if self._prepare:
            explanation = BodyLabel(
                "При открытии сайта net67 подбирает стратегию и запоминает результат на этом компьютере.", panel,
            )
            self.explanation = explanation
            explanation.setWordWrap(True)
            self.viewLayout.addWidget(explanation)
            self.mode = ComboBox(panel)
            set_control_accessibility(self.mode, name="К каким программам применять автоподбор")
            self.mode.addItems(["Все программы", "Только указанные", "Кроме указанных"])
            self.programs = LineEdit(panel)
            self.programs.setPlaceholderText("chrome.exe, Discord.exe")
            set_control_accessibility(self.programs, name="Имена файлов .exe через запятую")
            self.programs.hide()
            self.mode.currentIndexChanged.connect(lambda index: self.programs.setVisible(index > 0))
            options = QHBoxLayout()
            options.addWidget(self.mode)
            options.addWidget(self.programs, 1)
            options.addStretch(0)
            self.viewLayout.addLayout(options)

        self.summary = CaptionLabel("Читаем сохранённые решения…", panel)
        self.summary.setWordWrap(True)
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        self.viewLayout.addWidget(self.summary)
        self.calls = CaptionLabel(panel)
        self.calls.setTextFormat(Qt.TextFormat.PlainText)
        self.calls.setWordWrap(True)
        self.calls.hide()
        self.viewLayout.addWidget(self.calls)
        self.search = LineEdit(panel)
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("Найти сайт или протокол")
        set_control_accessibility(self.search, name="Поиск по сайтам и протоколам")
        self.search.setText(host)
        self.viewLayout.addWidget(self.search)
        self.search.setVisible(bool(host))
        self.table = TableView(panel)
        set_control_accessibility(self.table, name="Выбранные стратегии по сайтам")
        self.model = _Sites(self.table)
        self.table.setModel(self.model)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setWordWrap(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(35)
        self._table_height = max(104, min(270, parent.height() - (355 if self._prepare else 308)))
        self.table.setFixedHeight(self._table_height)
        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.resizeSection(1, max(110, self.table.fontMetrics().horizontalAdvance("Discord") + 42))
        header.resizeSection(3, 116)
        self.table.selectionModel().selectionChanged.connect(self._buttons)
        self.viewLayout.addWidget(self.table)
        self.table.hide()
        self.journal = PlainTextEdit(panel)
        self.journal.setReadOnly(True)
        set_control_accessibility(self.journal, name="Последние события автоподбора")
        self.journal.setFixedHeight(self.table.height())
        self.journal.hide()
        self.viewLayout.addWidget(self.journal)
        self.history.toggled.connect(self._filter)
        self.search.textChanged.connect(self._filter)

        self.actions = QWidget(panel)
        buttons = QHBoxLayout(self.actions)
        buttons.setContentsMargins(0, 0, 0, 0)
        self.pin = PushButton(FluentIcon.PIN, "Закрепить", self.actions)
        self.pin.clicked.connect(self._pin)
        self.clear = PushButton("Сбросить обучение", self.actions)
        self.clear.clicked.connect(self._clear)
        buttons.addWidget(self.pin)
        buttons.addStretch(1)
        buttons.addWidget(self.clear)
        self.actions.hide()
        self.viewLayout.addWidget(self.actions)
        self.notice = CaptionLabel(panel)
        self.notice.setWordWrap(True)
        self.notice.setTextFormat(Qt.TextFormat.PlainText)
        self.notice.hide()
        self.viewLayout.addWidget(self.notice)

    def _finish(self, _result):
        self._closing = True
        self._gate.close()

    def _run(self, action, callback):
        if self._busy or self._closing:
            return
        self._busy = True
        self._buttons()
        self._notice("Готовим пресет…" if action == "prepare" else "")
        send = self._gate.wrap(self._result.emit)

        def work():
            try:
                payload = callback()
            except Exception as exc:
                send(action, None, str(exc) or "Не удалось выполнить действие. Повторите попытку.")
            else:
                send(action, payload, "")

        QThreadPool.globalInstance().start(work)

    def _notice(self, text):
        self.notice.setText(text)
        if text:
            set_state_text(self.notice, text)
        self.notice.setVisible(bool(text))

    def _receive(self, action, data, error):
        if self._closing:
            return
        self._busy = False
        if error:
            if not self._status.sites:
                if action != "prepare":
                    self.summary.setText("Сохранённые решения пока недоступны")
            self._buttons()
            self._notice(error)
            return
        if action == "prepare":
            self.file_name = str(data)
            self.accept()
            return
        self._status, self._running = data
        if self._prepare:
            self.explanation.setVisible(not self._status.sites)
        self.journal.setPlainText("\n".join(reversed(self._status.recent)))
        self.history.setVisible(bool(self._status.recent))
        if not self._status.recent:
            self.history.setChecked(False)
        self.calls.setText(self._status.calls or "")
        self.calls.setVisible(bool(self._status.calls))
        self._filter()
        if self._running and (self._status.sites or self._status.can_undo_reset):
            self._notice("Чтобы изменить сохранённые решения, сначала остановите обход.")
        elif action == "undo":
            self._notice("Обучение восстановлено. Ручные закрепления сохранены.")
        elif self._status.can_undo_reset:
            self._notice("Сброс можно отменить, пока не появились новые результаты.")
        else:
            self._notice("")

    def _filter(self, *_):
        previous = self._choice()
        self.model.filter(self._status.choices, self.search.text())
        rows = self.model.rows
        if not self._status.sites:
            text = "Здесь появятся решения после запуска автоподбора и первого подключения к сайту."
        elif not rows:
            text = "Для этого запроса сохранённых решений пока нет."
        else:
            text = f"Показано {len(rows)} из {self._status.sites}  ·  Готовых решений — {self._status.locked}"
        history = self.history.isChecked()
        self.summary.setText("Последние события, новые вверху" if history else text)
        set_state_text(self.summary, self.summary.text())
        self.history.setText("Решения" if history else "Журнал")
        set_control_accessibility(self.history, name="Показать решения" if history else "Показать журнал автоподбора")
        self.journal.setVisible(history)
        self.search.setVisible(not history and (bool(self._status.sites) or bool(self.search.text())))
        self.table.setFixedHeight(min(self._table_height, max(91, 42 + len(rows) * 35)))
        self.table.setVisible(not history and bool(rows))
        self.actions.setVisible(not history and (bool(rows) or self._status.can_undo_reset))
        self.pin.setVisible(bool(rows))
        if rows:
            current = next((i for i, row in enumerate(rows) if previous and
                            (row.host, row.pool) == (previous.host, previous.pool)), 0)
            self.table.selectRow(current)
        self._buttons()

    def _choice(self):
        index = self.table.selectionModel().selectedRows()
        if index and 0 <= index[0].row() < len(self.model.rows):
            return self.model.rows[index[0].row()]
        return None

    def _buttons(self, *_):
        self.refresh.setEnabled(not self._busy)
        self.yesButton.setEnabled(not self._busy and self._prepare is not None)
        if self._prepare:
            self.programs.setEnabled(not self._busy)
            self.mode.setEnabled(not self._busy)
        item = self._choice()
        self.pin.setText("Открепить" if item and item.manual else "Закрепить")
        set_control_accessibility(self.pin, name=f"{self.pin.text()} стратегию для выбранного сайта")
        can_change = not self._busy and not self._running
        self.pin.setEnabled(can_change and bool(item and (item.locked or item.manual or item.successes > 0)))
        can_undo = self._status.can_undo_reset
        self.clear.setText("Отменить сброс" if can_undo else "Сбросить обучение")
        set_control_accessibility(
            self.clear, name=self.clear.text(),
            description=("Вернуть обучение из последней копии. Ручные закрепления сохранятся." if can_undo else
                         "Удалить выученные решения для всех сайтов. Ручные сохранятся."),
        )
        self.clear.setEnabled(can_change and (self._status.sites > 0 or can_undo))

    def _refresh(self):
        self._run("refresh", self._decisions.snapshot)

    def _pin(self):
        item = self._choice()
        if item and self.pin.isEnabled():
            self._run("pin", partial(self._decisions.toggle_pin, item))

    def _clear(self):
        if not self.clear.isEnabled():
            return
        if self._status.can_undo_reset:
            self._run("undo", self._decisions.undo_reset)
            return
        confirm = MessageBox(
            "Сбросить обучение?", "Ручные закрепления сохранятся. Сброс можно отменить до появления новых результатов.",
            self.parentWidget(),
        )
        confirm.yesButton.setText("Сбросить")
        confirm.cancelButton.setText("Отмена")
        set_control_accessibility(confirm.yesButton, name="Сбросить обучение")
        set_control_accessibility(confirm.cancelButton, name=confirm.cancelButton.text())
        if confirm.exec():
            self._run("clear", self._decisions.clear)

    def validate(self) -> bool:
        if self._prepare and not self._busy:
            names = tuple(item.strip() for item in self.programs.text().split(",") if item.strip())
            mode = ("off", "only", "skip")[self.mode.currentIndex()]
            if mode != "off" and not names:
                self._notice("Введите имена файлов .exe через запятую.")
                self.programs.setFocus()
                return False
            self._run("prepare", partial(self._prepare, mode=mode, programs=names if mode != "off" else ()))
        # Диалог закрывается только после успешной записи в рабочем потоке.
        return False


def open_native_site(window, host: str) -> bool:
    if window is None:
        return False
    NativeSelectionDialog(window.window(), host=str(host or "")).exec()
    return True
