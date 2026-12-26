"""BlockCheck: какие сайты открываются и что делать с остальными.

Вкладки страницы: «BlockCheck» (сама проверка), «Подбор стратегии» и
«DNS подмена». Бывшая вкладка «Диагностика» влилась в BlockCheck: режим
«Discord и YouTube» — это она.

Экран проверки сверху вниз: что проверить и кнопка → свои домены → итог
(одна фраза, проблемы по важности, советы и кнопка «Подобрать стратегию») →
список сайтов → «Отчёт» (отдельное окно) и «Подготовить обращение».
Проверяет движок ``diagnostics.engine.run_blockcheck`` в фоновом потоке.
"""

from __future__ import annotations

from config import external_check

from blockcheck.strategy_search.probe_profile import PROTOCOL_STUN_VOICE, PROTOCOL_TCP_HTTPS
import logging
import time

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QHBoxLayout, QWidget

import blockcheck.page_runtime as blockcheck_page_runtime
from blockcheck import paired_run
from blockcheck.ui.check_results import BlockcheckSummaryPanel, BlockcheckHistoryList
from blockcheck.ui.result_cards import ResultCardsView, card_plain_text
from blockcheck.ui.domain_chip import DomainChip
from blockcheck.ui.domains_build import build_blockcheck_domains_ui
from blockcheck.ui.helpers import (
    add_domain_chip,
    collect_extra_domains,
    remove_domain_chip,
)
from blockcheck.ui.report_dialog import show_report_dialog
from ui.performance_metrics import log_ui_timing_since
from blockcheck.page_run_workflow import (
    request_blockcheck_stop,
    reset_blockcheck_running_ui,
    start_blockcheck_page_run,
)
from ui.pages.base_page import BasePage
from ui.accessibility import set_control_accessibility, set_state_text
from ui.combo_accessibility import set_combo_items_accessibility
from ui.segmented_accessibility import set_segmented_items_accessibility
from ui.latest_value_worker_state import LatestValueWorkerState
from ui.one_shot_worker_runtime import OneShotWorkerRuntime
from ui.queued_worker_state import QueuedWorkerState
from app.ui_texts import tr as tr_catalog

from qfluentwidgets import (
    BodyLabel,
    ComboBox,
    CaptionLabel,
    IndeterminateProgressBar,
    themeColor,
    PrimaryPushButton,
    PushButton,
    LineEdit,
    SegmentedWidget,
    TransparentPushButton,
    FluentIcon,
)

from ui.fluent_widgets import SettingsCard, InfoBarHelper, set_tooltip
from log.log import log

import qtawesome as qta

logger = logging.getLogger(__name__)

SCOPE_MAIN = "main"
SCOPE_ALL = "all"
SCOPE_FULL = "full"


def update_blockcheck_tabs_accessibility(pivot, *, current: object | None = None, language: str = "ru") -> None:
    if pivot is None:
        return
    labels = {
        "blockcheck": tr_catalog("page.blockcheck.tab.blockcheck", language=language, default="BlockCheck"),
        "strategy_scan": tr_catalog("page.blockcheck.tab.strategy_scan", language=language, default="Подбор стратегии"),
        "domain_lookup": tr_catalog("page.blockcheck.tab.domain_lookup", language=language, default="Проверка домена"),
        "dns_servers": tr_catalog("page.blockcheck.tab.dns_servers", language=language, default="DNS-серверы"),
        "dns_spoofing": tr_catalog("page.blockcheck.tab.dns_spoofing", language=language, default="DNS подмена"),
    }
    key = str(current or "").strip() if isinstance(current, str) else ""
    if not key:
        try:
            key = str(pivot.currentRouteKey() or "").strip()
        except Exception:
            key = ""
    selected = labels.get(key, key or "BlockCheck")
    state = f"Раздел BlockCheck, выбрано: {selected}"
    set_state_text(pivot, state)
    set_control_accessibility(
        pivot,
        name=state,
        description="Выберите раздел BlockCheck: BlockCheck, Подбор стратегии, Проверка домена или DNS подмена.",
    )
    set_segmented_items_accessibility(pivot, name="Раздел BlockCheck")


# ---------------------------------------------------------------------------
# Page
# ---------------------------------------------------------------------------

class BlockcheckPage(BasePage):
    """BlockCheck — какие сайты открываются и что делать с остальными."""

    TAB_BLOCKCHECK = "blockcheck"
    TAB_STRATEGY_SCAN = "strategy_scan"
    TAB_DOMAIN_LOOKUP = "domain_lookup"
    TAB_DNS_SPOOFING = "dns_spoofing"
    TAB_DNS_SERVERS = "dns_servers"
    TAB_ORDER = (
        TAB_BLOCKCHECK,
        TAB_STRATEGY_SCAN,
        TAB_DOMAIN_LOOKUP,
        TAB_DNS_SPOOFING,
        TAB_DNS_SERVERS,
    )
    # «Диагностика» влилась в BlockCheck: старые ссылки на неё ведут сюда.
    TAB_ALIASES = {
        "diagnostics": TAB_BLOCKCHECK,
        "connection": TAB_BLOCKCHECK,
        "dns": TAB_DNS_SPOOFING,
        "domain": TAB_DOMAIN_LOOKUP,
        "ping": TAB_DOMAIN_LOOKUP,
    }


    def __init__(
        self,
        parent=None,
        *,
        blockcheck_feature,
        dns_feature,
        create_strategy_scan_worker,
        create_geo_sites_worker=None,
        open_dns_settings=None,
        open_report_profile=None,
        ensure_bypass_for_strategy=None,
        bypass_is_running=None,
        start_bypass=None,
        stop_bypass=None,
        notify=None,
    ):
        super().__init__(
            title=tr_catalog("page.blockcheck.title", default="BlockCheck"),
            subtitle=tr_catalog(
                "page.blockcheck.subtitle",
                default="Какие сайты открываются, почему не открываются остальные и что с этим делать",
            ),
            parent=parent,
            title_key="page.blockcheck.title",
            subtitle_key="page.blockcheck.subtitle",
        )
        self.setObjectName("BlockcheckPage")

        from config.urls import BLOCKCHECK_INFO_URL
        from ui.widgets.title_help_link import add_title_help_link

        self._help_link = add_title_help_link(
            self, BLOCKCHECK_INFO_URL,
            tooltip="Как читать результаты BlockCheck",
            description="Открыть раздел BlockCheck в вики net67",
        )

        self._blockcheck = blockcheck_feature
        self._dns = dns_feature
        self._create_strategy_scan_worker = create_strategy_scan_worker
        self._create_geo_sites_worker = create_geo_sites_worker
        self._open_dns_settings = open_dns_settings
        self._open_report_profile = open_report_profile
        self._ensure_bypass_for_strategy = ensure_bypass_for_strategy
        self._bypass_is_running = bypass_is_running
        self._notify = notify
        # «С обходом и без»: две проверки подряд с переключением обхода между ними. Без управления обходом
        # (страница собрана без запуска и остановки) кнопка недоступна.
        self._paired = (
            paired_run.PairedRun(is_running=bypass_is_running, start=start_bypass, stop=stop_bypass)
            if bypass_is_running is not None and start_bypass is not None and stop_bypass is not None
            else None
        )
        self._paired_timer = QTimer(self)
        self._paired_timer.setInterval(500)
        self._paired_timer.timeout.connect(self._paired_tick)
        self._paired_waited = 0.0
        self._last_report: dict | None = None
        self._report_lines: list[str] = []
        # Блок «Отчёт / Подготовить обращение» есть только после проверки:
        # до неё там показывать нечего.
        self._support_footer_available = False
        self._run_log_file: str | None = None
        self._tab_widgets: list[QWidget] = []
        self._strategy_tab_page = None
        self._domain_lookup_tab_page = None
        self._dns_servers_tab_page = None
        self._dns_spoofing_tab_page = None
        self._active_tab_index: int = 0
        self._pending_tab_key: str | None = None
        self._pending_diagnostics_start_focus = False
        self._cleanup_in_progress = False
        self._tabs_pivot = None
        self._domains_caption = None
        # Поле своих доменов открыто по ссылке «+ Свой домен» и спрятано на время проверки.
        self._custom_domains_open = False
        self._domains_hidden_for_run = False
        self._custom_domain_btn = None
        self._domains_flow = None
        self._prepare_support_btn = None
        self._support_status_label = None
        self._initial_state = blockcheck_page_runtime.BlockcheckPageInitialStatePlan(user_domains=())
        self._initial_state_runtime = OneShotWorkerRuntime()
        self._past_report_runtime = OneShotWorkerRuntime()
        self._initial_state_load_started_at = 0.0
        self._run_runtime = OneShotWorkerRuntime()
        self._support_prepare_runtime = OneShotWorkerRuntime()
        self._support_prepare_state = LatestValueWorkerState(self._support_prepare_runtime, empty_value=None)
        self._user_domain_action_runtime = OneShotWorkerRuntime()
        self._user_domain_action_state = QueuedWorkerState(self._user_domain_action_runtime)
        self._build_ui()
        self._request_page_initial_state_load()
        try:
            self.set_ui_language(self._ui_language)
        except Exception:
            pass

    def create_initial_state_worker(self, request_id: int):
        return self._blockcheck.create_page_initial_state_worker(request_id, parent=self)

    def create_support_prepare_worker(
        self,
        request_id: int,
        *,
        run_log_file: str | None,
        mode_label: str,
        extra_domains: list[str],
    ):
        return self._blockcheck.create_blockcheck_support_prepare_worker(
            request_id,
            run_log_file=run_log_file,
            mode_label=mode_label,
            extra_domains=extra_domains,
            parent=self,
        )

    def create_user_domain_action_worker(self, request_id: int, *, action: str, domain: str):
        return self._blockcheck.create_user_domain_action_worker(
            request_id,
            action=action,
            domain=domain,
            parent=self,
        )

    def _request_page_initial_state_load(self) -> None:
        self._initial_state_load_started_at = time.perf_counter()

        def bind_worker(worker) -> None:
            worker.completed.connect(self._on_initial_state_loaded)
            worker.failed.connect(self._on_initial_state_failed)

        self._initial_state_runtime.start_qthread_worker(
            worker_factory=self.create_initial_state_worker,
            bind_worker=bind_worker,
        )

    def _on_initial_state_loaded(self, request_id: int, initial_state) -> None:
        if not self._initial_state_runtime.is_current(
            request_id,
            cleanup_in_progress=self._cleanup_in_progress,
        ):
            return
        self._log_ui_timing("blockcheck_ui.initial_state.load", self._initial_state_load_started_at)
        self._initial_state = initial_state
        self._show_check_history(getattr(initial_state, "check_history", ()))
        if self._domain_lookup_tab_page is not None:
            self._domain_lookup_tab_page.set_history(getattr(initial_state, "domain_history", ()))
        if self._dns_spoofing_tab_page is not None:
            self._dns_spoofing_tab_page.set_history(getattr(initial_state, "dns_history", ()))
        if self._dns_servers_tab_page is not None:
            self._dns_servers_tab_page.set_history(getattr(initial_state, "servers_history", ()))
        self._apply_initial_domain_chips(tuple(getattr(initial_state, "user_domains", ()) or ()))

    def _on_initial_state_failed(self, request_id: int, error: str) -> None:
        if not self._initial_state_runtime.is_current(
            request_id,
            cleanup_in_progress=self._cleanup_in_progress,
        ):
            return
        log(f"Не удалось загрузить начальное состояние BlockCheck: {error}", "WARNING")

    def _apply_pending_tab_if_ready(self) -> None:
        pending_tab_key = str(getattr(self, "_pending_tab_key", "") or "").strip().lower()
        if pending_tab_key:
            if not self.is_page_ready():
                return
            self._pending_tab_key = None
            self._switch_tab(self.TAB_ORDER.index(self._normalize_tab_key(pending_tab_key)))

        if self.is_page_ready():
            self._apply_pending_diagnostics_start_focus()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self):
        total_started_at = time.perf_counter()
        section_started_at = time.perf_counter()
        self._tabs_pivot = SegmentedWidget(self)
        self._tabs_pivot.addItem(
            self.TAB_BLOCKCHECK,
            tr_catalog("page.blockcheck.tab.blockcheck", default="BlockCheck"),
            lambda: self.switch_to_tab(self.TAB_BLOCKCHECK),
        )
        self._tabs_pivot.addItem(
            self.TAB_STRATEGY_SCAN,
            tr_catalog("page.blockcheck.tab.strategy_scan", default="Подбор стратегии"),
            lambda: self.switch_to_tab(self.TAB_STRATEGY_SCAN),
        )
        self._tabs_pivot.addItem(
            self.TAB_DOMAIN_LOOKUP,
            tr_catalog("page.blockcheck.tab.domain_lookup", default="Проверка домена"),
            lambda: self.switch_to_tab(self.TAB_DOMAIN_LOOKUP),
        )
        self._tabs_pivot.addItem(
            self.TAB_DNS_SPOOFING,
            tr_catalog("page.blockcheck.tab.dns_spoofing", default="DNS подмена"),
            lambda: self.switch_to_tab(self.TAB_DNS_SPOOFING),
        )

        self._tabs_pivot.addItem(
            self.TAB_DNS_SERVERS,
            tr_catalog("page.blockcheck.tab.dns_servers", default="DNS-серверы"),
            lambda: self.switch_to_tab(self.TAB_DNS_SERVERS),
        )
        self._tabs_pivot.setCurrentItem(self.TAB_BLOCKCHECK)
        self._tabs_pivot.setItemFontSize(13)
        self._update_tabs_accessibility(self.TAB_BLOCKCHECK)
        self._tabs_pivot.currentItemChanged.connect(self._update_tabs_accessibility)
        self.add_widget(self._tabs_pivot)
        self._log_ui_timing("blockcheck_ui.tabs.build", section_started_at)

        # ── Что проверить и кнопка: одна строка ──
        section_started_at = time.perf_counter()
        self._summary_panel = BlockcheckSummaryPanel(
            on_action=self._on_problem_action, parent=self.content,
            on_open=self._open_card_by_key,
            on_open_page=lambda card: show_report_dialog(self.window(), card_plain_text(card)),
        )
        self._control_card = self._summary_panel
        row = self._summary_panel.actions
        self._scope_label = BodyLabel(tr_catalog("page.blockcheck.scope", default="Что проверить:"))
        set_state_text(self._scope_label, f"Поле BlockCheck: {self._scope_label.text()}")
        self._scope_label.hide()
        self._scope_combo = ComboBox()
        # userData — именованным: второй позиционный аргумент у qfluentwidgets —
        # значок, и значение терялось (старый выбор режима всегда давал «Полную»).
        # Первыми и по умолчанию — сайты: их проверка ходит как браузер. «Глубокая
        # диагностика» — по выбору человека: поиск места фильтра, пачки соединений,
        # серии UDP и прочие пробы, которых браузер не делает.
        self._scope_combo.addItem(
            tr_catalog("page.blockcheck.scope_all", default="Только сайты (быстро)"), userData=SCOPE_ALL
        )
        self._scope_combo.addItem(
            tr_catalog("page.blockcheck.scope_main", default="Только Discord и YouTube (быстро)"), userData=SCOPE_MAIN
        )
        self._scope_combo.addItem(
            tr_catalog("page.blockcheck.scope_full", default="Глубокая диагностика (около минуты)"), userData=SCOPE_FULL
        )
        self._scope_combo.setCurrentIndex(0)
        self._scope_combo.setMinimumWidth(320)
        self._update_scope_combo_accessibility()
        self._scope_combo.currentIndexChanged.connect(self._update_scope_combo_accessibility)
        # Кнопки «Проверить», «С обходом и без», «Остановить» встают перед списком ниже (insertWidget 0–2).
        row.addWidget(self._scope_combo)
        row.addSpacing(8)
        self._custom_domain_btn = TransparentPushButton(
            FluentIcon.ADD, tr_catalog("page.blockcheck.custom_domain.open", default="Свой домен")
        )
        set_control_accessibility(
            self._custom_domain_btn, name="Добавить свой домен в BlockCheck",
            description="Открывает поле для сайта, которого нет в списке BlockCheck.",
        )
        self._custom_domain_btn.clicked.connect(self._open_custom_domains)
        self._summary_panel.controls.addWidget(self._custom_domain_btn, 0, Qt.AlignmentFlag.AlignLeft)

        self._status_label = CaptionLabel(
            tr_catalog("page.blockcheck.ready", default="Сайты — так, как их открыл бы браузер")
        )
        self._status_label.setWordWrap(True)
        self._set_status_text(self._status_label.text())
        self._status_label.hide()
        self._summary_panel.controls.addWidget(self._status_label)

        # start=False: иначе анимация крутится и у скрытой полосы, пока жива страница.
        self._progress_bar = IndeterminateProgressBar(start=False)
        self._progress_bar.setVisible(False)
        set_control_accessibility(
            self._progress_bar,
            name="Ход BlockCheck: не выполняется",
            description="Показывает, что проверка BlockCheck выполняется.",
        )
        set_state_text(self._progress_bar, "Ход BlockCheck: не выполняется")
        row.addStretch(1)
        # Полоса хода — тонкой линией под строкой состояния: в строке кнопок во время проверки
        # (там ещё «Остановить») она наезжала на выпадающий список.
        self._summary_panel.controls.addWidget(self._progress_bar)

        self._start_btn = PrimaryPushButton(tr_catalog("page.blockcheck.start", default="Проверить"))
        self._start_btn.setIcon(FluentIcon.PLAY)
        start_description = tr_catalog(
            "page.blockcheck.action.start.description",
            default="Проверить, какие сайты открываются и что мешает остальным.",
        )
        set_tooltip(self._start_btn, start_description)
        set_control_accessibility(self._start_btn, name="Запустить BlockCheck", description=start_description)
        set_state_text(self._start_btn, "Запустить BlockCheck")
        self._start_btn.clicked.connect(self._on_start)
        row.insertWidget(0, self._start_btn)

        self._paired_btn = PushButton(tr_catalog("page.blockcheck.paired", default="С обходом и без"))
        self._paired_btn.setIcon(FluentIcon.SYNC)
        paired_description = tr_catalog(
            "page.blockcheck.action.paired.description",
            default=(
                "Проверить дважды подряд: как сейчас и после переключения обхода (выключится, если работает, "
                "или включится), затем сравнить. Обход вернётся в прежнее состояние."
            ),
        )
        set_tooltip(self._paired_btn, paired_description)
        set_control_accessibility(self._paired_btn, name="Проверить с обходом и без", description=paired_description)
        set_state_text(self._paired_btn, "Проверить с обходом и без")
        self._paired_btn.clicked.connect(self._on_start_paired)
        # Без управления обходом кнопка остаётся на месте, но недоступна.
        self._paired_btn.setEnabled(self._paired is not None)
        row.insertWidget(1, self._paired_btn)

        self._stop_btn = PushButton(tr_catalog("page.blockcheck.stop", default="Остановить"))
        self._stop_btn.setIcon(FluentIcon.CANCEL)
        stop_description = tr_catalog(
            "page.blockcheck.action.stop.description",
            default="Остановить текущую проверку.",
        )
        set_tooltip(self._stop_btn, stop_description)
        set_control_accessibility(self._stop_btn, name="Остановить BlockCheck", description=stop_description)
        set_state_text(self._stop_btn, "Остановить BlockCheck")
        self._stop_btn.clicked.connect(self._on_stop)
        self._stop_btn.setEnabled(False)
        self._stop_btn.setVisible(False)
        row.insertWidget(2, self._stop_btn)
        self._add_tab_widget(self._control_card)
        self._log_ui_timing("blockcheck_ui.control_card.build", section_started_at)

        # ── Свои домены ──
        section_started_at = time.perf_counter()
        domains_widgets = build_blockcheck_domains_ui(
            tr_fn=lambda key, default: tr_catalog(key, default=default),
            settings_card_cls=SettingsCard,
            qhbox_layout_cls=QHBoxLayout,
            qwidget_cls=QWidget,
            caption_label_cls=CaptionLabel,
            line_edit_cls=LineEdit,
            push_button_cls=PushButton,
            qta_module=qta,
            theme_color_fn=themeColor,
            on_add=self._on_add_domain,
        )
        self._domains_card = domains_widgets.card
        self._domains_caption = domains_widgets.caption_label
        self._domain_input = domains_widgets.input_edit
        self._add_domain_btn = domains_widgets.add_button
        self._domains_flow = domains_widgets.flow_widget
        self._domains_flow_layout = domains_widgets.flow_layout
        self._add_tab_widget(self._domains_card)
        self._log_ui_timing("blockcheck_ui.domains_card.build", section_started_at)

        # ── Итог и список сайтов ──
        self._sync_domains_area()
        self._check_history = BlockcheckHistoryList()
        self._check_history.run_opened.connect(self._open_past_check)
        self._add_tab_widget(self._check_history)
        self._show_check_history(getattr(self._initial_state, "check_history", ()))

        self._results_card = SettingsCard()
        self._sites_table = ResultCardsView()
        self._sites_table.opened.connect(self._show_card_report)
        self._results_card.add_widget(self._sites_table)
        self._add_tab_widget(self._results_card)
        # Пустая таблица с одной шапкой до первой проверки — лишний мусор.
        self._results_card.setVisible(False)

        # ── Отчёт и обращение ──
        self._footer_card = SettingsCard()
        footer = QHBoxLayout()
        footer.setSpacing(10)
        self._support_status_label = CaptionLabel("")
        set_state_text(self._support_status_label, "Статус обращения BlockCheck: нет статуса")
        footer.addWidget(self._support_status_label, 1)
        self._report_btn = PushButton(tr_catalog("page.blockcheck.report", default="Отчёт"))
        self._report_btn.setIcon(FluentIcon.DOCUMENT)
        set_control_accessibility(
            self._report_btn,
            name="Открыть подробный отчёт BlockCheck",
            description="Открывает окно с техническими подробностями проверки.",
        )
        self._report_btn.clicked.connect(self._open_report)
        self._report_btn.setEnabled(False)
        footer.addWidget(self._report_btn)
        self._prepare_support_btn = PushButton(
            tr_catalog("page.blockcheck.prepare_support", default="Подготовить обращение")
        )
        self._prepare_support_btn.setIcon(FluentIcon.SEND)
        set_control_accessibility(
            self._prepare_support_btn,
            name="Подготовить обращение по BlockCheck",
            description="Готовит обращение с логами BlockCheck для поддержки.",
        )
        self._prepare_support_btn.clicked.connect(self._prepare_support_from_blockcheck)
        # Кнопка не выводится: обращение уходило в задачи исходного проекта.
        # Объект остаётся — на него ссылаются переводы и включение по ходу
        # проверки; без родителя виджет просто не показывается.
        self._prepare_support_btn.hide()
        self._footer_card.add_layout(footer)
        self._add_tab_widget(self._footer_card)
        self._footer_card.setVisible(False)

        section_started_at = time.perf_counter()
        self._sync_domains_flow_visibility()
        self._apply_initial_domain_chips(self._initial_state.user_domains)
        self._log_ui_timing("blockcheck_ui.domain_chips.apply", section_started_at)

        section_started_at = time.perf_counter()
        self._switch_tab(0)
        self._log_ui_timing("blockcheck_ui.initial_tab.switch", section_started_at)
        self._log_ui_timing("blockcheck_ui.build.total", total_started_at)

    def _apply_page_theme(self, tokens=None, force: bool = False):
        _ = tokens
        _ = force
        # Цвета итогов и строк обновляются самими виджетами; здесь — плашки доменов.
        for i in range(self._domains_flow_layout.count()):
            item = self._domains_flow_layout.itemAt(i)
            if item and item.widget() and isinstance(item.widget(), DomainChip):
                item.widget()._apply_chip_style()

    # ------------------------------------------------------------------
    # Tabs
    # ------------------------------------------------------------------

    def _add_tab_widget(self, widget: QWidget) -> None:
        """Add a widget to BlockCheck tab content list."""
        self._tab_widgets.append(widget)
        self.add_widget(widget)

    def _ensure_strategy_tab(self):
        """Create embedded strategy-scan tab on first open."""
        if self._strategy_tab_page is not None:
            return
        started_at = time.perf_counter()
        try:
            from blockcheck.ui.strategy_scan_page import StrategyScanPage
            self._strategy_tab_page = StrategyScanPage(
                parent=self,
                embedded=True,
                blockcheck_feature=self._blockcheck,
                create_strategy_scan_worker=self._create_strategy_scan_worker,
                create_geo_sites_worker=self._create_geo_sites_worker,
                open_hosts_editor=lambda: self._on_problem_action("hosts", ""),
                open_dns_settings=lambda: self._on_problem_action("dns", ""),
                ensure_bypass_for_strategy=self._ensure_bypass_for_strategy,
                bypass_is_running=self._bypass_is_running,
                notify=self._notify,
            )
            self._strategy_tab_page.setVisible(False)
            self.add_widget(self._strategy_tab_page)
            try:
                self._strategy_tab_page.set_ui_language(self._ui_language)
            except Exception:
                pass
        except Exception as e:
            logger.warning("Failed to create embedded strategy tab: %s", e)
        finally:
            self._log_ui_timing("blockcheck_ui.strategy_tab.build", started_at)

    def _ensure_domain_lookup_tab(self):
        """Create embedded domain lookup tab on first open."""
        if self._domain_lookup_tab_page is not None:
            return
        started_at = time.perf_counter()
        try:
            from dns.ui.domain_lookup_page import DomainLookupPage

            self._domain_lookup_tab_page = DomainLookupPage(
                parent=self,
                dns_feature=self._dns,
                embedded=True,
                open_hosts_service=lambda service: self._on_problem_action("hosts", service),
            )
            self._domain_lookup_tab_page.set_history(getattr(self._initial_state, "domain_history", ()))
            self._domain_lookup_tab_page.setVisible(False)
            self.add_widget(self._domain_lookup_tab_page)
            try:
                self._domain_lookup_tab_page.set_ui_language(self._ui_language)
            except Exception:
                pass
        except Exception as e:
            logger.warning("Failed to create domain lookup tab: %s", e)
        finally:
            self._log_ui_timing("blockcheck_ui.domain_lookup_tab.build", started_at)

    def _ensure_dns_spoofing_tab(self):
        """Create embedded DNS spoofing tab on first open."""
        if self._dns_spoofing_tab_page is not None:
            return
        started_at = time.perf_counter()
        try:
            from dns.ui.dns_check_page import DNSCheckPage

            self._dns_spoofing_tab_page = DNSCheckPage(
                parent=self,
                dns_feature=self._dns,
                embedded=True,
                open_dns_settings=self._open_dns_settings,
            )
            self._dns_spoofing_tab_page.set_history(getattr(self._initial_state, "dns_history", ()))
            self._dns_spoofing_tab_page.setVisible(False)
            self.add_widget(self._dns_spoofing_tab_page)

            try:
                self._dns_spoofing_tab_page.set_ui_language(self._ui_language)
            except Exception:
                pass
        except Exception as e:
            logger.warning("Failed to create DNS spoofing tab: %s", e)
        finally:
            self._log_ui_timing("blockcheck_ui.dns_spoofing_tab.build", started_at)

    @classmethod
    def _normalize_tab_key(cls, key: str | None) -> str:
        raw_key = str(key or "").strip().lower()
        if raw_key in cls.TAB_ORDER:
            return raw_key
        return cls.TAB_ALIASES.get(raw_key, cls.TAB_BLOCKCHECK)

    def switch_to_tab(self, key: str) -> None:
        """External API: switch to one of BlockCheck tabs."""
        normalized = self._normalize_tab_key(key)
        if not self.is_page_ready():
            self._pending_tab_key = normalized
            self.run_when_page_ready(self._apply_pending_tab_if_ready)
            return
        self._pending_tab_key = None
        self._switch_tab(self.TAB_ORDER.index(normalized))

    def _update_tabs_accessibility(self, current: object | None = None) -> None:
        update_blockcheck_tabs_accessibility(
            self._tabs_pivot,
            current=current,
            language=self.__dict__.get("_ui_language", "ru"),
        )

    def request_diagnostics_start_focus(self) -> None:
        self._pending_diagnostics_start_focus = True
        if not self.is_page_ready():
            self.run_when_page_ready(self._apply_pending_diagnostics_start_focus)
            return
        self._apply_pending_diagnostics_start_focus()

    def handle_page_command(self, command: str, payload: dict) -> bool:
        _ = payload
        normalized = str(command or "").strip().lower()
        if normalized == "stop_runtime_conflicting_checks":
            return self.request_runtime_conflicting_stop()
        return False

    def request_exit_restore(self, on_done) -> bool:
        """Выход с оставленным DPI посреди подбора стратегии: см. StrategyScanPage."""
        request = getattr(self._strategy_tab_page, "request_exit_restore", None)
        return bool(callable(request) and request(on_done))

    def request_runtime_conflicting_stop(self) -> bool:
        """Останавливает проверки BlockCheck перед ручным запуском основного DPI."""
        stopped = False
        if self._run_runtime.is_running():
            self._on_stop()
            stopped = True

        strategy_page = self._strategy_tab_page
        request_stop = getattr(strategy_page, "request_runtime_conflicting_stop", None)
        if callable(request_stop):
            stopped = bool(request_stop()) or stopped

        return stopped

    def _switch_tab(self, index: int) -> None:
        """Переключает вкладки BlockCheck / Подбор стратегии / Проверка домена / DNS подмена."""
        started_at = time.perf_counter()
        if not self.TAB_ORDER:
            return
        index = max(0, min(int(index), len(self.TAB_ORDER) - 1))
        tab_key = self.TAB_ORDER[index]
        self._active_tab_index = index

        if self._tabs_pivot is not None:
            try:
                self._tabs_pivot.setCurrentItem(tab_key)
            except Exception:
                pass
            self._update_tabs_accessibility(tab_key)

        if tab_key == self.TAB_STRATEGY_SCAN:
            self._ensure_strategy_tab()
        elif tab_key == self.TAB_DOMAIN_LOOKUP:
            self._ensure_domain_lookup_tab()
        elif tab_key == self.TAB_DNS_SPOOFING:
            self._ensure_dns_spoofing_tab()

        if tab_key == self.TAB_DNS_SERVERS:
            self._ensure_dns_servers_tab()

        show_blockcheck = tab_key == self.TAB_BLOCKCHECK
        for widget in self._tab_widgets:
            widget.setVisible(show_blockcheck)
        # Общий показ вкладки не должен раскрывать поле, которое открывается по кнопке.
        self._sync_domains_area()
        self._check_history.setVisible(show_blockcheck and bool(self._check_history.rows()))
        if self._results_card is not None and self._last_report is None:
            self._results_card.setVisible(False)
        if not self._support_footer_available:
            self._footer_card.setVisible(False)

        if self._strategy_tab_page is not None:
            self._strategy_tab_page.setVisible(tab_key == self.TAB_STRATEGY_SCAN)
        if self._domain_lookup_tab_page is not None:
            self._domain_lookup_tab_page.setVisible(tab_key == self.TAB_DOMAIN_LOOKUP)
        if self._dns_spoofing_tab_page is not None:
            self._dns_spoofing_tab_page.setVisible(tab_key == self.TAB_DNS_SPOOFING)

        if self._dns_servers_tab_page is not None:
            self._dns_servers_tab_page.setVisible(tab_key == self.TAB_DNS_SERVERS)

        if tab_key == self.TAB_BLOCKCHECK:
            self._apply_pending_diagnostics_start_focus()
        self._log_ui_timing(f"blockcheck_ui.switch_tab.{tab_key}", started_at)

    def _apply_pending_diagnostics_start_focus(self) -> None:
        """«Открыть диагностику» со страниц управления: Discord и YouTube, фокус на «Проверить»."""
        if not self._pending_diagnostics_start_focus:
            return
        if self.TAB_ORDER[self._active_tab_index] != self.TAB_BLOCKCHECK:
            self._switch_tab(self.TAB_ORDER.index(self.TAB_BLOCKCHECK))
            return
        self._pending_diagnostics_start_focus = False
        if not self._run_runtime.is_running():
            index = self._scope_combo.findData(SCOPE_MAIN)
            if index >= 0:
                self._scope_combo.setCurrentIndex(index)
        try:
            self._start_btn.setFocus()
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Проверка
    # ------------------------------------------------------------------

    def _current_scope(self) -> str:
        return str(self._scope_combo.currentData() or SCOPE_MAIN)

    def _on_start(self):
        if self._run_runtime.is_running():
            return
        self._cleanup_in_progress = False
        self._last_report = None
        # Отчёт прошлого запуска не должен уйти в обращение, если у этого запуска сохранить отчёт не вышло.
        self._run_log_file = None
        self._report_lines = []
        self._summary_panel.set_pending()
        self._sites_table.clear()
        self._results_card.setVisible(False)
        self._report_btn.setEnabled(False)
        self._set_support_footer_available(False)
        scope = self._current_scope()
        self._log_run(f"начата проверка ({scope})")
        start_blockcheck_page_run(
            blockcheck_feature=self._blockcheck,
            scope=scope,
            user_domains=self._get_extra_domains(),
            parent=self,
            run_runtime=self._run_runtime,
            start_button=self._start_btn,
            stop_button=self._stop_btn,
            scope_combo=self._scope_combo,
            progress_bar=self._progress_bar,
            status_label=self._status_label,
            set_support_status=self._set_support_status,
            tr_fn=tr_catalog,
            on_log=self._on_log,
            on_run_log_started=self._on_run_log_started,
            on_finished=self._on_finished,
            on_partial=self._on_partial_report,
            on_progress=self._on_check_progress,
        )
        self._set_status_text(self._status_label.text())
        self._domains_hidden_for_run = True
        self._sync_domains_area()

    def _on_log(self, message: str):
        if self._cleanup_in_progress:
            return
        self._report_lines.append(str(message or ""))

    def _log_run(self, text: str) -> None:
        running = getattr(self, "_bypass_is_running", None)
        state = "состояние обхода неизвестно"
        if callable(running):
            try:
                state = "обход включён" if running() else "обход выключен"
            except Exception:
                pass
        paired = getattr(self, "_paired", None)
        phase = f", парная проверка ({paired.phase})" if paired is not None and paired.active else ""
        log(f"BlockCheck, {text}, {state}{phase}", "INFO")

    def _on_finished(self, report):
        status = "остановлена" if report is None else "завершена"
        if isinstance(report, dict) and report.get("failed"):
            status = "завершилась с ошибкой"
        self._log_run(f"проверка {status}")
        self._on_finished_core(report)
        self._paired_after(report)

    # --- «С обходом и без» ------------------------------------------------------------

    def _set_paired_buttons(self, *, busy: bool) -> None:
        """Пока идёт парный запуск (и между проверками), ни одна кнопка запуска не нужна."""
        self._paired_btn.setEnabled(self._paired is not None and not busy)
        self._domains_hidden_for_run = busy
        self._sync_domains_area()
        if busy:
            self._start_btn.setEnabled(False)

    def _on_start_paired(self) -> None:
        paired = self._paired
        if paired is None or paired.active or self._run_runtime.is_running() or self._cleanup_in_progress:
            return
        paired.begin()
        self._set_paired_buttons(busy=True)
        self._on_start()
        self._set_status_text(f"Парная проверка: сначала {paired.first_label}")

    def _paired_after(self, report) -> None:
        """Конец одной проверки парного запуска: переключить обход для второй или вернуть его и закончить."""
        paired = self._paired
        if paired is None or not paired.active or self._cleanup_in_progress:
            return
        ok = isinstance(report, dict) and not report.get("failed")
        if paired.phase == paired_run.PHASE_FIRST and ok:
            self._set_paired_buttons(busy=True)
            self._set_status_text(f"Проверка {paired.first_label} готова. Переключаю обход, чтобы проверить {paired.second_label}…")
            reason = paired.switch()
            if reason:
                self._paired_end(f"Парная проверка прервана: {reason}")
                return
            self._paired_waited = 0.0
            self._paired_timer.start()
            return
        if paired.phase == paired_run.PHASE_SECOND and ok:
            self._paired_end("Готово: проверки с обходом и без — сравнение ниже")
            return
        self._paired_end("Парная проверка остановлена")

    def _paired_tick(self) -> None:
        paired = self._paired
        if paired is None or paired.phase != paired_run.PHASE_SWITCHING or self._cleanup_in_progress:
            self._paired_timer.stop()
            return
        self._paired_waited += self._paired_timer.interval() / 1000
        if paired.settled():
            self._paired_timer.stop()
            QTimer.singleShot(int(paired_run.SETTLE_PAUSE_SECONDS * 1000), self._paired_start_second)
        elif self._paired_waited >= paired_run.SETTLE_WAIT_SECONDS:
            self._paired_timer.stop()
            self._paired_end("Парная проверка прервана: обход не сменил состояние за 30 секунд")

    def _paired_start_second(self) -> None:
        paired = self._paired
        if paired is None or paired.phase != paired_run.PHASE_SWITCHING or self._cleanup_in_progress:
            return
        paired.second_started()
        self._on_start()
        self._set_status_text(f"Парная проверка: теперь {paired.second_label}")

    def _paired_end(self, text: str) -> None:
        """Вернуть обход, как был, снять блокировку кнопок и сказать, чем кончилось."""
        self._paired_timer.stop()
        problem = self._paired.finish() if self._paired is not None else ""
        self._reset_ui()
        self._set_paired_buttons(busy=False)
        self._set_status_text(f"{text}. {problem}".strip() if problem else text)

    def _on_finished_core(self, report):
        if self._cleanup_in_progress:
            return
        self._reset_ui()
        self._report_btn.setEnabled(bool(self._report_lines))
        self._set_support_footer_available(True)
        if isinstance(report, dict) and report.get("failed"):
            # Падение — не «остановлено»: пользователь ничего не нажимал.
            failed_text = "Проверка завершилась с ошибкой"
            self._summary_panel.set_stopped(failed_text)
            self._set_status_text(failed_text)
            self._set_support_status(
                "Подготовьте обращение: в нём будет журнал с текстом ошибки"
            )
            return
        if not isinstance(report, dict):
            self._summary_panel.set_stopped()
            self._set_status_text(tr_catalog("page.blockcheck.cancelled", default="Проверка остановлена"))
            self._set_support_status(
                tr_catalog(
                    "page.blockcheck.support_ready_after_cancel",
                    default="Можно подготовить обращение по тому, что успели проверить",
                )
            )
            return
        self._last_report = report
        self._summary_panel.show_report(report)
        self._show_check_history(report.get("history") or ())
        self._sites_table.show_report(report)
        self._results_card.setVisible(True)
        # Список сайтов выплывает следом за итогом.
        from ui.widgets.stagger_float_in import float_in

        float_in(self._results_card, delay_ms=250)
        elapsed = float(report.get("elapsed") or 0.0)
        self._set_status_text(
            tr_catalog("page.blockcheck.done", default="Готово") + f" за {elapsed:.0f} с — итог ниже"
        )
        self._set_support_status("")

    def _open_report(self) -> None:
        show_report_dialog(self.window(), "\n".join(self._report_lines))

    def _on_problem_action(self, action: str, target: str) -> None:
        """Кнопки у проблем в итоге: подбор стратегии с нужной целью, запуск
        net67 или настройка DNS."""
        if action == "start_zapret":
            from ui.workflows.mode import show_active_mode_control_page

            show_active_mode_control_page(self.window(), allow_internal=False)
            return
        if action == "dns":
            from app.page_names import PageName
            from ui.window_adapter import show_page

            show_page(self.window(), PageName.NETWORK)
            return
        if action == "hosts":
            from app.page_names import PageName
            from ui.window_adapter import show_page

            show_page(self.window(), PageName.HOSTS)
            if target:
                from ui.window_adapter import get_loaded_page

                page = get_loaded_page(self.window(), PageName.HOSTS)
                if page is not None:
                    page.focus_service(target)
            return
        if action not in ("strategy", "strategy_voice"):
            return
        self.switch_to_tab(self.TAB_STRATEGY_SCAN)
        page = self._strategy_tab_page
        prefill = getattr(page, "prefill_target", None)
        if callable(prefill):
            prefill(target, protocol=PROTOCOL_STUN_VOICE if action == "strategy_voice" else PROTOCOL_TCP_HTTPS)

    def _reset_ui(self):
        reset_blockcheck_running_ui(
            start_button=self._start_btn,
            stop_button=self._stop_btn,
            scope_combo=self._scope_combo,
            progress_bar=self._progress_bar,
        )
        # Между проверками парного запуска запускать нечего: обход переключается.
        busy = self._paired is not None and self._paired.active
        self._paired_btn.setEnabled(self._paired is not None and not busy)
        if busy:
            self._start_btn.setEnabled(False)

    def _update_scope_combo_accessibility(self, *_args) -> None:
        text = str(self._scope_combo.currentText() or "").strip() or "не выбрано"
        state_text = f"Что проверить BlockCheck, выбрано: {text}"
        set_state_text(self._scope_combo, state_text)
        set_control_accessibility(
            self._scope_combo,
            name=state_text,
            description="«Discord и YouTube» — только они; «Все сайты» — ещё мессенджеры, соцсети и ваши домены. Звонки и обрыв на 16 КБ проверяются всегда.",
        )
        set_combo_items_accessibility(self._scope_combo, name="Что проверить BlockCheck")

    def _on_run_log_started(self, run_log_file) -> None:
        if self._cleanup_in_progress:
            return
        self._run_log_file = run_log_file

    def _on_stop(self):
        if self._paired is not None and self._paired.phase == paired_run.PHASE_SWITCHING:
            self._paired_end("Парная проверка остановлена")
            return
        if self._run_runtime.is_queued():
            # Проверка ещё ждёт очереди фоновых задач: снимаем её из очереди,
            # иначе она запустилась бы уже после «Стопа».
            self._run_runtime.stop()
            self._on_finished(None)
            return
        request_blockcheck_stop(
            worker=self._run_runtime.worker,
            stop_button=self._stop_btn,
            status_label=self._status_label,
            force_stop=self._force_stop,
            tr_fn=tr_catalog,
        )
        self._set_status_text(self._status_label.text())

    def _force_stop(self, expected_worker=None):
        if expected_worker is None:
            return
        current_worker = self._run_runtime.worker
        if current_worker is expected_worker and current_worker.is_running:
            warning_text = tr_catalog(
                "page.blockcheck.stopping_slow",
                default="Остановка занимает больше времени, ждём завершения фоновой проверки...",
            )
            self._set_status_text(warning_text)
            self._set_support_status(
                tr_catalog(
                    "page.blockcheck.support_wait_stop",
                    default="Подождите завершения остановки перед новым запуском",
                )
            )

    def _set_support_footer_available(self, available: bool) -> None:
        self._support_footer_available = bool(available)
        self._footer_card.setVisible(
            self._support_footer_available
            and self.TAB_ORDER[self._active_tab_index] == self.TAB_BLOCKCHECK
        )

    def _set_status_text(self, text: str) -> None:
        value = str(text or "").strip()
        self._status_label.setText(value)
        set_state_text(self._status_label, f"Статус BlockCheck: {value}")
        # До первой проверки строка повторяла бы выпадающий список: её нет, пока нечего сказать.
        idle = value == tr_catalog("page.blockcheck.ready", default="Сайты, хостинги и звонки — так, как их открыл бы браузер")
        self._status_label.setVisible(bool(value) and not idle)

    def _set_support_status(self, text: str) -> None:
        if self._support_status_label is None:
            return
        value = str(text or "").strip()
        self._support_status_label.setText(value)
        if value:
            set_state_text(self._support_status_label, f"Статус обращения BlockCheck: {value}")

    def _prepare_support_from_blockcheck(self) -> None:
        mode_label = self._scope_combo.currentText() if self._scope_combo is not None else "BlockCheck"
        extra_domains = self._get_extra_domains()
        self._request_support_prepare(
            run_log_file=self._run_log_file,
            mode_label=mode_label,
            extra_domains=extra_domains,
        )

    def _request_support_prepare(
        self,
        *,
        run_log_file: str | None,
        mode_label: str,
        extra_domains: list[str],
    ) -> None:
        payload = {
            "run_log_file": run_log_file,
            "mode_label": str(mode_label or ""),
            "extra_domains": list(extra_domains or []),
        }
        state = self._support_prepare_state_obj()
        if state.is_busy():
            state.pending = dict(payload)
            self._set_support_status("Подготовка уже идёт...")
            return

        state.pending = None
        self._set_support_status("Подготовка обращения...")
        if self._prepare_support_btn is not None:
            self._prepare_support_btn.setEnabled(False)
        self._start_support_prepare_worker(payload)

    def _start_support_prepare_worker(self, payload: dict) -> None:
        def worker_factory(request_id: int):
            return self.create_support_prepare_worker(
                request_id,
                run_log_file=payload.get("run_log_file"),
                mode_label=str(payload.get("mode_label") or ""),
                extra_domains=list(payload.get("extra_domains") or []),
            )

        def bind_worker(worker) -> None:
            worker.completed.connect(self._on_support_prepare_finished)
            worker.failed.connect(self._on_support_prepare_failed)

        self._support_prepare_runtime.start_qthread_worker(
            worker_factory=worker_factory,
            bind_worker=bind_worker,
            on_finished=self._on_support_prepare_runtime_finished,
        )

    def _on_support_prepare_finished(self, request_id: int, feedback) -> None:
        if not self._support_prepare_runtime.is_current(
            request_id,
            cleanup_in_progress=self._cleanup_in_progress,
        ):
            return
        if self._support_prepare_state_obj().has_pending():
            return
        result = feedback.result
        archive_paths = list(getattr(result, "archive_paths", None) or ([result.zip_path] if result.zip_path else []))
        if archive_paths:
            logger.info("Prepared BlockCheck support archive(s): %s", ", ".join(archive_paths))

        self._set_support_status(feedback.status_text)

        try:
            InfoBarHelper.success(
                self.window(),
                tr_catalog(
                    "page.blockcheck.support_prepared_title",
                    default="Обращение подготовлено",
                ),
                feedback.info_text,
            )
        except Exception:
            pass

    def _on_support_prepare_failed(self, request_id: int, error: str) -> None:
        if not self._support_prepare_runtime.is_current(
            request_id,
            cleanup_in_progress=self._cleanup_in_progress,
        ):
            return
        if self._support_prepare_state_obj().has_pending():
            return
        logger.warning("Failed to prepare BlockCheck support bundle: %s", error)
        self._set_support_status("Ошибка подготовки")
        try:
            InfoBarHelper.warning(
                self.window(),
                tr_catalog("page.blockcheck.error", default="Ошибка выполнения"),
                f"Не удалось подготовить обращение:\n{error}",
            )
        except Exception:
            pass

    def _on_support_prepare_runtime_finished(self, _worker) -> None:
        if not self._is_current_worker_finish(self.__dict__.get("_support_prepare_runtime"), _worker):
            return
        state = self._support_prepare_state_obj()
        had_pending = state.has_pending()
        state.schedule_pending_after_finish(
            _worker,
            is_current_worker_finish=self._is_current_worker_finish,
            single_shot=QTimer.singleShot,
            run_scheduled=self._run_scheduled_support_prepare_worker_start,
            cleanup_in_progress=self._cleanup_in_progress,
        )
        if had_pending and state.start_scheduled:
            return
        if self._prepare_support_btn is not None and not self._cleanup_in_progress:
            self._prepare_support_btn.setEnabled(True)

    def _schedule_support_prepare_worker_start(self, payload: dict) -> None:
        if self.__dict__.get("_cleanup_in_progress", False):
            return
        state = self._support_prepare_state_obj()
        state.pending = dict(payload or {})
        state.schedule_start(
            QTimer.singleShot,
            self._run_scheduled_support_prepare_worker_start,
            cleanup_in_progress=self.__dict__.get("_cleanup_in_progress", False),
            pending_when_already_scheduled=dict(payload or {}),
        )

    def _run_scheduled_support_prepare_worker_start(self) -> None:
        pending = self._support_prepare_state_obj().take_pending_for_scheduled_start(
            cleanup_in_progress=self.__dict__.get("_cleanup_in_progress", False)
        )
        if pending is None or self.__dict__.get("_cleanup_in_progress", False):
            return
        self._set_support_status("Подготовка обращения...")
        if self._prepare_support_btn is not None:
            self._prepare_support_btn.setEnabled(False)
        self._start_support_prepare_worker(dict(pending or {}))

    # ------------------------------------------------------------------
    # Custom domains
    # ------------------------------------------------------------------

    def _apply_initial_domain_chips(self, domains: tuple[str, ...]) -> None:
        """Create chips from a backend-prepared domain list."""
        started_at = time.perf_counter()
        existing = set(self._get_extra_domains())
        for domain in tuple(domains or ()):
            if domain in existing:
                continue
            self._add_chip(domain)
            existing.add(domain)
        self._log_ui_timing("blockcheck_ui.domain_chips.apply.total", started_at)

    @staticmethod
    def _log_ui_timing(label: str, started_at: float) -> None:
        log_ui_timing_since("ui", "blockcheck", label, started_at)

    def _on_add_domain(self):
        """Add a domain from the input field."""
        text = self._domain_input.text().strip()
        if not text:
            return
        self._request_user_domain_action("add", text)

    def _on_remove_domain(self, domain: str):
        """Remove a domain chip and delete from persistence."""
        self._request_user_domain_action("remove", domain)

    def _request_user_domain_action(self, action: str, domain: str) -> None:
        payload = {
            "action": str(action or "").strip().lower(),
            "domain": str(domain or "").strip(),
        }
        if not payload["action"] or not payload["domain"]:
            return
        if (
            self._user_domain_action_state_obj().is_busy()
        ):
            self._queue_user_domain_action(payload)
            return
        self._start_user_domain_action_worker(payload)

    def _queue_user_domain_action(self, payload: dict[str, str]) -> None:
        queued = {
            "action": str((payload or {}).get("action") or "").strip().lower(),
            "domain": str((payload or {}).get("domain") or "").strip(),
        }
        domain = queued["domain"]
        pending = self._user_domain_action_state_obj().pending
        if domain:
            pending[:] = [
                item
                for item in pending
                if str(item.get("domain") or "").strip() != domain
            ]
        pending.append(queued)

    def _start_user_domain_action_worker(self, payload: dict[str, str]) -> None:
        def worker_factory(request_id: int):
            return self.create_user_domain_action_worker(
                request_id,
                action=str(payload.get("action") or ""),
                domain=str(payload.get("domain") or ""),
            )

        def bind_worker(worker) -> None:
            worker.completed.connect(self._on_user_domain_action_finished)
            worker.failed.connect(self._on_user_domain_action_failed)

        self._user_domain_action_runtime.start_qthread_worker(
            worker_factory=worker_factory,
            bind_worker=bind_worker,
            on_finished=self._on_user_domain_action_runtime_finished,
        )

    def _on_user_domain_action_finished(self, request_id: int, action: str, result, context) -> None:
        if not self._user_domain_action_runtime.is_current(
            request_id,
            cleanup_in_progress=self._cleanup_in_progress,
        ):
            return
        context = dict(context or {})
        if self._has_pending_user_domain_action(str(context.get("domain") or result or "")):
            return
        if action == "add":
            text = str(context.get("domain") or "")
            if isinstance(result, blockcheck_page_runtime.UserDomainRejection):
                try:
                    InfoBarHelper.warning(
                        self.window(),
                        tr_catalog(
                            "page.blockcheck.domain_googlevideo_title",
                            default="googlevideo.com добавлять не нужно",
                        ),
                        tr_catalog(
                            "page.blockcheck.domain_googlevideo_text",
                            default=(
                                "Голый googlevideo.com — не видеосервер, его проверка "
                                "всегда даёт ошибку. BlockCheck сам находит и проверяет "
                                "актуальный видеосервер rr*.googlevideo.com при каждом "
                                "запуске."
                            ),
                        ),
                        duration=10000,
                    )
                except Exception:
                    pass
                self._domain_input.clear()
                return
            normalized = str(result or "").strip()
            if normalized:
                self._add_chip(normalized)
            else:
                try:
                    InfoBarHelper.warning(
                        self.window(),
                        tr_catalog("page.blockcheck.domain_exists_title", default="Домен уже добавлен"),
                        text,
                    )
                except Exception:
                    pass
            self._domain_input.clear()
            return
        if action == "remove":
            remove_domain_chip(
                domain=str(result or context.get("domain") or ""),
                flow_layout=self._domains_flow_layout,
                chip_cls=DomainChip,
            )
            self._sync_domains_flow_visibility()

    def _on_user_domain_action_failed(self, request_id: int, action: str, error: str, _context) -> None:
        if not self._user_domain_action_runtime.is_current(
            request_id,
            cleanup_in_progress=self._cleanup_in_progress,
        ):
            return
        logger.warning("Failed to %s BlockCheck domain: %s", action, error)

    def _has_pending_user_domain_action(self, domain: str) -> bool:
        candidate = str(domain or "").strip()
        if not candidate:
            return False
        pending_actions = self._user_domain_action_state_obj().pending
        return any(
            str(item.get("domain") or "").strip() == candidate
            for item in pending_actions
        )

    def _on_user_domain_action_runtime_finished(self, _worker) -> None:
        if not self._is_current_worker_finish(self.__dict__.get("_user_domain_action_runtime"), _worker):
            return
        if self._user_domain_action_state_obj().has_pending() and not self._cleanup_in_progress:
            pending = self._user_domain_action_state_obj().pop_next()
            self._schedule_user_domain_action_worker_start(dict(pending or {}))

    def _is_current_worker_finish(self, runtime, worker) -> bool:
        if self.__dict__.get("_cleanup_in_progress", False):
            return False
        request_id = getattr(worker, "_request_id", None)
        if request_id is None:
            current_worker = getattr(runtime, "worker", None)
            if current_worker is not None:
                return worker is current_worker
            return True
        try:
            return int(request_id) == int(getattr(runtime, "request_id", -1))
        except (TypeError, ValueError):
            return False

    def _support_prepare_state_obj(self) -> LatestValueWorkerState:
        state = self.__dict__.get("_support_prepare_state")
        runtime = self.__dict__.get("_support_prepare_runtime")
        if state is None:
            pending = self.__dict__.pop("_support_prepare_pending", None)
            start_scheduled = bool(self.__dict__.pop("_support_prepare_start_scheduled", False))
            state = LatestValueWorkerState(
                runtime,
                empty_value=None,
                pending=pending,
                start_scheduled=start_scheduled,
            )
            self.__dict__["_support_prepare_state"] = state
        elif getattr(state, "runtime", None) is None and runtime is not None:
            state.runtime = runtime
        return state

    @property
    def _support_prepare_pending(self):
        return self._support_prepare_state_obj().pending

    @_support_prepare_pending.setter
    def _support_prepare_pending(self, value) -> None:
        self._support_prepare_state_obj().pending = value

    @property
    def _support_prepare_start_scheduled(self) -> bool:
        return bool(self._support_prepare_state_obj().start_scheduled)

    @_support_prepare_start_scheduled.setter
    def _support_prepare_start_scheduled(self, value: bool) -> None:
        self._support_prepare_state_obj().start_scheduled = bool(value)

    def _user_domain_action_state_obj(self) -> QueuedWorkerState:
        state = self.__dict__.get("_user_domain_action_state")
        runtime = self.__dict__.get("_user_domain_action_runtime")
        if state is None:
            pending = self.__dict__.pop("_user_domain_action_pending", [])
            start_scheduled = bool(
                self.__dict__.pop("_user_domain_action_start_scheduled", False)
            )
            state = QueuedWorkerState(
                runtime,
                pending=list(pending or []),
                start_scheduled=start_scheduled,
            )
            self.__dict__["_user_domain_action_state"] = state
        elif getattr(state, "runtime", None) is None and runtime is not None:
            state.runtime = runtime
        return state

    @property
    def _user_domain_action_pending(self) -> list[dict[str, str]]:
        return self._user_domain_action_state_obj().pending

    @_user_domain_action_pending.setter
    def _user_domain_action_pending(self, value) -> None:
        self._user_domain_action_state_obj().pending = list(value or [])

    @property
    def _user_domain_action_start_scheduled(self) -> bool:
        return bool(self._user_domain_action_state_obj().start_scheduled)

    @_user_domain_action_start_scheduled.setter
    def _user_domain_action_start_scheduled(self, value: bool) -> None:
        self._user_domain_action_state_obj().start_scheduled = bool(value)

    def _schedule_user_domain_action_worker_start(self, payload: dict[str, str]) -> None:
        if self.__dict__.get("_cleanup_in_progress", False):
            return
        queued = {
            "action": str((payload or {}).get("action") or "").strip().lower(),
            "domain": str((payload or {}).get("domain") or "").strip(),
        }
        self._user_domain_action_state_obj().schedule_start(
            queued,
            QTimer.singleShot,
            self._run_scheduled_user_domain_action_worker_start,
            queue_item=self._queue_user_domain_action,
            is_cleanup_in_progress=lambda: bool(
                self.__dict__.get("_cleanup_in_progress", False)
            ),
        )

    def _run_scheduled_user_domain_action_worker_start(self, payload: dict[str, str]) -> None:
        self._user_domain_action_state_obj().start_scheduled = False
        if self.__dict__.get("_cleanup_in_progress", False):
            return
        self._start_user_domain_action_worker(payload)

    def _add_chip(self, domain: str):
        """Add a chip widget for a domain."""
        add_domain_chip(
            domain=domain,
            flow_widget=self._domains_flow,
            flow_layout=self._domains_flow_layout,
            chip_cls=DomainChip,
            on_removed=self._on_remove_domain,
        )
        self._sync_domains_flow_visibility()

    def _sync_domains_flow_visibility(self) -> None:
        """Строка плашек доменов видна, только когда в ней что-то есть."""
        if self._domains_flow is not None:
            self._domains_flow.setVisible(bool(self._get_extra_domains()))
        self._sync_domains_area()

    def _sync_domains_area(self) -> None:
        """Поле своих доменов: открыто по ссылке или когда домены уже есть; на время проверки спрятано.

        Ссылка «+ Свой домен» видна, пока поля нет на экране.
        """
        card = self.__dict__.get("_domains_card")
        if card is None:
            return
        active = self.TAB_ORDER[self._active_tab_index] == self.TAB_BLOCKCHECK
        shown = active and not self._domains_hidden_for_run and (self._custom_domains_open or bool(self._get_extra_domains()))
        card.setVisible(shown)
        button = self.__dict__.get("_custom_domain_btn")
        if button is not None:
            button.setVisible(not shown and not self._domains_hidden_for_run)

    def _open_custom_domains(self) -> None:
        """«+ Свой домен»: открыть поле и поставить в него курсор."""
        self._custom_domains_open = True
        self._sync_domains_area()
        if self._domain_input is not None:
            self._domain_input.setFocus()

    def _get_extra_domains(self) -> list[str]:
        """Collect domains from chips to pass to worker."""
        return collect_extra_domains(
            flow_layout=self._domains_flow_layout,
            chip_cls=DomainChip,
        )

    # ------------------------------------------------------------------
    # Cleanup
    # ------------------------------------------------------------------

    def cleanup(self) -> None:
        self._cleanup_in_progress = True
        self._past_report_runtime.stop(blocking=False, log_fn=log)
        self._past_report_runtime.cancel()
        self._initial_state_runtime.stop(
            blocking=False,
            log_fn=log,
            warning_prefix="blockcheck initial state worker",
        )
        self._initial_state_runtime.cancel()
        self._support_prepare_runtime.stop(
            blocking=False,
            log_fn=log,
            warning_prefix="blockcheck support prepare worker",
        )
        self._support_prepare_runtime.cancel()
        self._support_prepare_state_obj().reset()
        self._user_domain_action_state_obj().reset()
        self._user_domain_action_runtime.stop(
            blocking=False,
            log_fn=log,
            warning_prefix="blockcheck user domain action worker",
        )
        self._user_domain_action_runtime.cancel()
        self._run_runtime.stop(
            blocking=False,
            log_fn=log,
            warning_prefix="blockcheck run worker",
        )
        self._run_runtime.cancel()

        for page in (self._strategy_tab_page, self._domain_lookup_tab_page, self._dns_spoofing_tab_page, self._dns_servers_tab_page):
            if page is None:
                continue
            cleanup_handler = getattr(page, "cleanup", None)
            if callable(cleanup_handler):
                try:
                    cleanup_handler()
                except Exception:
                    pass

    # ------------------------------------------------------------------
    # Language
    # ------------------------------------------------------------------

    def set_ui_language(self, language: str) -> None:
        super().set_ui_language(language)

        def _tr(key: str, default: str) -> str:
            return tr_catalog(key, language=language, default=default)

        try:
            if self._tabs_pivot is not None:
                self._tabs_pivot.setItemText(self.TAB_BLOCKCHECK, _tr("page.blockcheck.tab.blockcheck", "BlockCheck"))
                self._tabs_pivot.setItemText(
                    self.TAB_STRATEGY_SCAN, _tr("page.blockcheck.tab.strategy_scan", "Подбор стратегии")
                )
                self._tabs_pivot.setItemText(
                    self.TAB_DOMAIN_LOOKUP, _tr("page.blockcheck.tab.domain_lookup", "Проверка домена")
                )
                self._tabs_pivot.setItemText(self.TAB_DNS_SPOOFING, _tr("page.blockcheck.tab.dns_spoofing", "DNS подмена"))
            self._update_tabs_accessibility()
            # Карточки без шапок: set_title не вызывается, он добавил бы шапку обратно.
            if self._custom_domain_btn is not None:
                self._custom_domain_btn.setText(_tr("page.blockcheck.custom_domain.open", "Свой домен"))
            # Порядок тот же, что при создании списка: сайты первые, глубокая диагностика последняя.
            self._scope_combo.setItemText(0, _tr("page.blockcheck.scope_all", "Только сайты (быстро)"))
            self._scope_combo.setItemText(1, _tr("page.blockcheck.scope_main", "Только Discord и YouTube (быстро)"))
            self._scope_combo.setItemText(2, _tr("page.blockcheck.scope_full", "Глубокая диагностика (около минуты)"))
            self._update_scope_combo_accessibility()
            if self._domains_caption is not None:
                self._domains_caption.setText(_tr("page.blockcheck.custom_domains", "Проверить ещё и свои домены:"))
            self._start_btn.setText(_tr("page.blockcheck.start", "Проверить"))
            self._stop_btn.setText(_tr("page.blockcheck.stop", "Остановить"))
            set_tooltip(
                self._start_btn,
                _tr(
                    "page.blockcheck.action.start.description",
                    "Проверить, какие сайты открываются и что мешает остальным.",
                ),
            )
            set_tooltip(self._stop_btn, _tr("page.blockcheck.action.stop.description", "Остановить текущую проверку."))
            self._report_btn.setText(_tr("page.blockcheck.report", "Отчёт"))
            self._add_domain_btn.setText(_tr("page.blockcheck.add_domain", "Добавить"))
            self._domain_input.setPlaceholderText(_tr("page.blockcheck.domain_placeholder", "example.com"))
            if self._prepare_support_btn is not None:
                self._prepare_support_btn.setText(_tr("page.blockcheck.prepare_support", "Подготовить обращение"))
            if self._strategy_tab_page is not None:
                self._strategy_tab_page.set_ui_language(language)
            if self._domain_lookup_tab_page is not None:
                self._domain_lookup_tab_page.set_ui_language(language)
            if self._dns_spoofing_tab_page is not None:
                self._dns_spoofing_tab_page.set_ui_language(language)
        except Exception:
            pass

    def _ensure_dns_servers_tab(self) -> None:
        if self._dns_servers_tab_page is not None:
            return
        from dns.ui.server_check_page import ServerCheckPage

        page = ServerCheckPage(parent=self, dns_feature=self._dns, embedded=True, open_dns_settings=self._open_dns_settings)
        page.report_requested.connect(self._show_dns_server_report)
        page.details_requested.connect(lambda details: self._show_dns_server_report(details))
        page.past_view_opened.connect(lambda title, headline, view, text: self._show_dns_server_report_text(title, text))
        page.set_ui_language(self._ui_language)
        page.set_history(getattr(self._initial_state, "servers_history", ()))
        page.setVisible(False)
        self.add_widget(page)
        self._dns_servers_tab_page = page

    def _show_dns_server_report(self, report) -> None:
        title = getattr(report, "title", "Подробности DNS-сервера")
        self._show_dns_server_report_text(title, str(report.text))

    def _show_dns_server_report_text(self, title: str, text: str) -> None:
        from ui.log_report_dialog import LogReportDialog

        LogReportDialog(title=title, text=text, parent=self).exec()

    def _on_partial_report(self, report) -> None:
        if self._cleanup_in_progress or not isinstance(report, dict):
            return
        self._sites_table.show_partial(report)
        self._results_card.setVisible(self.TAB_ORDER[self._active_tab_index] == self.TAB_BLOCKCHECK)

    def _on_check_progress(self, stage: str, done: int, total: int) -> None:
        if self._cleanup_in_progress:
            return
        from blockcheck.ui.result_cards import _STEP_TITLES

        label = _STEP_TITLES.get(stage, ("", "Проверяем соединения"))[1]
        text = f"{label}: {done} из {total}" if total else label
        self._set_status_text(text)

    def _open_past_check(self, run) -> None:
        # Чтение отчёта вынесено из обработчика нажатия: большой файл
        # или медленный диск не должен останавливать прокрутку окна.
        def bind(worker):
            worker.completed.connect(self._on_past_check_loaded)

        self._past_report_runtime.start_qthread_worker(
            worker_factory=lambda request_id: self._blockcheck.create_past_report_worker(
                request_id, log_file=str(run.get("log_file") or ""), parent=self),
            bind_worker=bind,
        )

    def _on_past_check_loaded(self, request_id: int, report) -> None:
        # Устаревший ответ отсекает номер запроса: у нашего OneShotWorkerRuntime нет
        # параметра sender, и он ронял нажатие на прошлую проверку (TypeError, 18.10).
        if self._past_report_runtime.is_current(request_id, cleanup_in_progress=self._cleanup_in_progress):
            self._show_past_check(report)

    def _show_past_check(self, report) -> None:
        if isinstance(report, dict) and not self._cleanup_in_progress:
            self._show_dns_server_report_text("Прошлая проверка BlockCheck", "\n".join(map(str, report.get("text") or ())))

    def _open_card_by_key(self, key: str) -> None:
        widget = self._sites_table.card(key)
        if widget is not None:
            self._show_card_report(widget.card)

    def _show_card_report(self, card) -> None:
        show_report_dialog(
            self.window(), card_plain_text(card), preset_action=card.preset_action, open_profile=self._open_report_profile,
        )

    def _show_check_history(self, runs) -> None:
        self._check_history.show_history(runs)
        self._check_history.setVisible(bool(runs) and self.TAB_ORDER[self._active_tab_index] == self.TAB_BLOCKCHECK)
