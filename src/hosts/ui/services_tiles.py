"""Плитки сервисов страницы Hosts: одна рисуемая сетка вместо сотен виджетов.

Плитка выглядит как карточка qfluentwidgets (CardWidget): те же фон, рамка,
скругление и шрифты. Сверху значок и название. У сервисов «напрямую» справа
тумблер в стиле переключателя qfluentwidgets, а под названием — пояснение. У сервисов с
DNS-профилем под названием ряд иконок провайдеров: щелчок по иконке сразу
выбирает профиль, щелчок по выбранной — выключает, полное имя — в подсказке.
Включённая плитка мягко подкрашена акцентом, без рамок.

Сразу за названием DNS-плитки — круглая кнопка проверки: она сама обходит
все профили сервиса и подсказывает лучший (см. hosts/profile_probe.py).

Каждая плитка рисуется один раз в готовую картинку; прокрутка и перерисовка
только копируют картинки, пока плитка не изменилась.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass

from PyQt6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, QVariantAnimation, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient
from PyQt6.QtWidgets import QSizePolicy, QWidget
from qfluentwidgets import getFont, isDarkTheme, themeColor

from profile.ui.profile_icon import profile_icon_pixmap
from ui.ui_activity import LiveTimer
from ui.accessibility import set_control_accessibility
from ui.animation_policy import are_live_animations_enabled
from ui.theme import get_cached_qta_pixmap, get_theme_tokens, to_qcolor
from ui.widgets.fluent_item_tooltip import install_fluent_hover_tooltip
from ui.widgets.hover_row import paint_sheen
from ui.widgets.stagger_float_in import (
    FLOAT_IN_DURATION_MS,
    FLOAT_IN_RISE_PX,
    FLOAT_IN_STEP_MS,
    float_in_progress,
)


@dataclass(frozen=True, slots=True)
class HostsChoice:
    """Один DNS-профиль в ряду иконок плитки."""

    profile_id: str
    label: str
    icon_name: str
    color: str
    # Профиль есть у этого сервиса. Недоступный не рисуется, и места под
    # него нет: остальные сдвигаются влево (см. _placed_choices).
    available: bool = True
    # Итог проверки профиля: "" — не проверялся, "best" — лучший,
    # "ok" — сайт открылся, "bad" — не открылся. Пояснение — в подсказку.
    mark: str = ""
    mark_note: str = ""


@dataclass(frozen=True, slots=True)
class _Change:
    """Идущая анимация смены: kind — "pick" | "drop" | "switch" | "probe"."""

    kind: str
    profile_id: str
    started: float


@dataclass(frozen=True, slots=True)
class HostsTile:
    """Одна плитка или заголовок группы. kind: "group" | "tile" | "empty"."""

    kind: str
    title: str
    key: str = ""
    # Пояснение второй строкой (из скобок в названии или подсказка).
    note: str = ""
    # У заголовка группы: «3 из 12».
    counter: str = ""
    icon_name: str = ""
    icon_color: str | None = None
    is_on: bool = False
    # Плитка с тумблером (сервисы «напрямую», Adobe).
    has_switch: bool = False
    # Плитка с DNS-профилем: ряд иконок всех профилей каталога.
    choices: tuple[HostsChoice, ...] = ()
    selected: str | None = None
    # Справа от названия у DNS-плитки: имя выбранного профиля или «Выкл.».
    state_text: str = ""
    pending: bool = False
    enabled: bool = True
    accessible_text: str = ""
    # У заголовка группы DNS-сервисов: легенда «иконка — провайдер».
    legend: tuple[HostsChoice, ...] = ()
    # Круглая кнопка проверки за названием: есть, идёт проверка, и лучший
    # профиль по её итогу (None — не проверяли или рабочих нет). Имя лучшего
    # с молнией встаёт справа от названия; выбор кнопка сама не меняет.
    can_probe: bool = False
    probing: bool = False
    best: str | None = None

    @property
    def has_choices(self) -> bool:
        return bool(self.choices)


class HostsTilesGrid(QWidget):
    """Сетка плиток. Данные задаёт страница через set_tiles()."""

    # Тумблер: сервис «напрямую» или Adobe (ключ плитки).
    activated = pyqtSignal(str)
    # Иконка профиля: (ключ сервиса, id профиля или None — выключить).
    profile_chosen = pyqtSignal(str, object)
    # Кнопка проверки: обойти профили сервиса и подсказать лучший.
    probe_requested = pyqtSignal(str)

    TILE_MIN_WIDTH = 250
    TILE_HEIGHT = 78
    GAP = 8
    GROUP_HEIGHT = 40
    # Строка легенды под заголовком группы DNS-сервисов.
    LEGEND_HEIGHT = 24
    # Место справа под полосу прокрутки, чтобы она не лежала на плитках.
    SCROLLBAR_GUTTER = 14
    FLASH_MS = 520
    FOCUS_MS = 1200
    FOCUS_LIFT_PX = 6.0
    # Смена выбора: оборот иконки и расходящееся свечение.
    CHANGE_SECONDS = 0.65
    FRAME_MS = 16
    # Свой вход страницы: плитки выплывают по очереди чаще, чем карточки.
    ENTRANCE_STEP_MS = FLOAT_IN_STEP_MS // 2
    ENTRANCE_MAX_STEPS = 16
    _RADIUS = 5.0
    _ICON = 20
    _PAD = 14
    # Строки названия и пояснения: шаг строк и отступ пояснения от верха.
    _TITLE_LINE = 20
    _NOTE_TOP = 19
    _NOTE_LINE = 16
    _SWITCH = QSize(40, 20)
    _CHOICE = 24
    _CHOICE_ICON = 13
    _CHOICE_GAP = 6
    _LEGEND_ICON = 13
    # Кнопка проверки: круг чуть меньше значка профиля — она стоит в строке
    # названия и не должна спорить с ним.
    _PROBE = 20
    _PROBE_ICON = 11
    _PROBE_GAP = 8
    # Один проход блика по кнопке при наведении.
    PROBE_SHEEN_SECONDS = 0.55
    # Конец проверки: блик по плитке, вспышка и искры у лучшего, отметки
    # «выскакивают» по очереди. Дольше обычной смены — успеть разглядеть.
    PROBE_DONE_SECONDS = 1.15
    _MARK_GOOD = "#3fb950"
    _MARK_BAD = "#ff6b61"
    # Лучший — золотая молния: зелёным отмечены все открывшиеся, и среди
    # них лучший терялся.
    _MARK_BEST = "#ffc83d"
    _BEST_BOLT = 10

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._tiles: list[HostsTile] = []
        self._rects: list[QRect] = []
        self._columns = 1
        self._hover = -1
        self._hover_choice = -1
        self._cursor = -1
        self._pressed = -1
        self._pressed_choice = -1
        # Наведение и нажатие на кнопку проверки плитки _hover / _pressed.
        self._hover_probe = False
        self._pressed_probe = False
        # Блик по кнопке проверки: (ключ плитки, начало).
        self._probe_sheen: tuple[str, float] | None = None
        self._flash: dict[str, float] = {}
        self._flash_anim = QVariantAnimation(self)
        self._flash_anim.setStartValue(1.0)
        self._flash_anim.setEndValue(0.0)
        self._flash_anim.setDuration(self.FLASH_MS)
        self._flash_anim.valueChanged.connect(self._on_flash_value)
        self._flash_anim.finished.connect(self._on_flash_finished)
        self._focus_values: dict[str, tuple[float, float]] = {}
        self._focus_origins: dict[str, tuple[float, float]] = {}
        self._focus_static_timer = QTimer(self)
        self._focus_static_timer.setSingleShot(True)
        self._focus_static_timer.timeout.connect(self._clear_focus)
        self._focus_anim = QVariantAnimation(self)
        self._focus_anim.setStartValue(0.0)
        self._focus_anim.setEndValue(1.0)
        self._focus_anim.setDuration(self.FOCUS_MS)
        self._focus_anim.valueChanged.connect(self._on_focus_value)
        self._focus_anim.finished.connect(self._clear_focus)
        # Готовые картинки плиток: ключ — всё, от чего зависит вид плитки.
        self._pixmaps: dict[tuple, QPixmap] = {}
        # Сколько плиток нарисовано заново (а не взято готовыми) — для тестов.
        self.rendered_tiles = 0
        # Анимации смены по ключу плитки; кадры идут, только пока они есть.
        self._changes: dict[str, _Change] = {}
        self._live_keys: set[str] = set()
        # Вход при показе страницы: начало (сек) и очередь видимых плиток.
        self._entrance_start: float | None = None
        self._entrance_order: dict[int, int] = {}
        self._now = time.monotonic
        self._frames = LiveTimer(self, catch_up=False)
        self._frames.setInterval(self.FRAME_MS)
        self._frames.timeout.connect(self._on_frame)
        self._title_font = getFont(14)
        self._title_font_on = getFont(14, QFont.Weight.DemiBold)
        self._caption_font = getFont(12)
        self._header_font = getFont(14, QFont.Weight.DemiBold)
        self.setObjectName("hostsTilesGrid")
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        set_control_accessibility(self, name="Сервисы hosts")
        install_fluent_hover_tooltip(self, self._tooltip_at)

    # ── данные ───────────────────────────────────────────────

    def tiles(self) -> list[HostsTile]:
        return list(self._tiles)

    def set_tiles(self, tiles: list[HostsTile]) -> None:
        cursor_key = self._key_at(self._cursor)
        tiles = list(tiles)
        if tiles == self._tiles:
            return
        # Перерисовываются только изменившиеся плитки.
        old_by_key = {tile.key: (tile, QRect(rect)) for tile, rect in zip(self._tiles, self._rects) if tile.key}
        old_layout = [(tile.kind, tile.key) for tile in self._tiles]
        self._start_changes(old_by_key, tiles)
        self._tiles = tiles
        self._hover = -1
        self._hover_choice = -1
        self._hover_probe = False
        self._pressed = -1
        self._pressed_choice = -1
        self._pressed_probe = False
        self._relayout()
        self._cursor = self._index_of(cursor_key)
        in_use = {tile for tile in self._tiles}
        self._pixmaps = {key: pixmap for key, pixmap in self._pixmaps.items() if key[0] in in_use}
        self._sync_frames()
        if old_layout != [(tile.kind, tile.key) for tile in self._tiles]:
            self.update()
            return
        for tile, rect in zip(self._tiles, self._rects):
            previous = old_by_key.get(tile.key)
            if previous is None or previous[0] != tile or previous[1] != rect:
                self.update(rect)

    # ── вход при показе страницы ─────────────────────────────

    def play_float_in(self, delay_ms: int) -> None:
        """Свой вход (см. ui.widgets.stagger_float_in): видимые плитки и
        заголовки выплывают по очереди. Рисуются готовые картинки с
        прозрачностью и подъёмом — без графического эффекта на всю сетку."""
        self.finish_float_in()
        if not are_live_animations_enabled():
            return
        visible = self.visibleRegion().boundingRect()
        order = [index for index, rect in enumerate(self._rects) if rect.intersects(visible)]
        if not order:
            return
        self._entrance_order = {index: position for position, index in enumerate(order)}
        self._entrance_start = self._now() + max(0, int(delay_ms)) / 1000.0
        self._sync_frames()
        self.update(visible)

    def finish_float_in(self) -> None:
        """Сразу поставить всё на место (страницу скрыли или показали заново)."""
        if self._entrance_start is None:
            return
        self._entrance_start = None
        self._entrance_order = {}
        self._sync_frames()
        self.update()

    def _entrance_progress(self, index: int, now: float) -> float:
        """0..1 — насколько плитка уже выплыла; 1 — вход не идёт."""
        if self._entrance_start is None or index not in self._entrance_order:
            return 1.0
        step = min(self._entrance_order[index], self.ENTRANCE_MAX_STEPS) * self.ENTRANCE_STEP_MS
        return float_in_progress((now - self._entrance_start) * 1000.0 - step)

    def _entrance_finished(self, now: float) -> bool:
        last = min(len(self._entrance_order), self.ENTRANCE_MAX_STEPS + 1) * self.ENTRANCE_STEP_MS
        return (now - self._entrance_start) * 1000.0 >= last + FLOAT_IN_DURATION_MS

    # ── анимации смены ───────────────────────────────────────

    def _start_changes(self, old_by_key: dict, tiles: list[HostsTile]) -> None:
        """Плитка, у которой сменился выбор, крутит иконку и светится.

        Первая загрузка не анимируется: старой плитки с тем же ключом нет.
        """
        if not are_live_animations_enabled():
            self._changes.clear()
            return
        now = self._now()
        for tile in tiles:
            if tile.kind != "tile" or not tile.key or tile.key not in old_by_key:
                continue
            old = old_by_key[tile.key][0]
            if tile.has_choices and old.selected != tile.selected:
                if tile.selected:
                    self._changes[tile.key] = _Change("pick", tile.selected, now)
                elif old.selected:
                    self._changes[tile.key] = _Change("drop", old.selected, now)
            elif tile.has_choices and old.probing and not tile.probing:
                # Проверка закончилась: лучший профиль коротко вспыхивает.
                best = next((choice.profile_id for choice in tile.choices if choice.mark == "best"), "")
                self._changes[tile.key] = _Change("probe", best, now)
            elif tile.has_switch and old.is_on != tile.is_on:
                self._changes[tile.key] = _Change("switch", "", now)

    def _spinning_keys(self) -> set[str]:
        """Плитки, которые сейчас рисуются по кадрам, а не из кэша."""
        keys = set(self._changes)
        if are_live_animations_enabled():
            keys.update(tile.key for tile in self._tiles if tile.pending and tile.has_choices and tile.selected)
            keys.update(tile.key for tile in self._tiles if tile.probing)
            if self._probe_sheen is not None:
                keys.add(self._probe_sheen[0])
        return keys

    def _change_seconds(self, change: _Change) -> float:
        return self.PROBE_DONE_SECONDS if change.kind == "probe" else self.CHANGE_SECONDS

    def _change_progress(self, key: str) -> tuple[_Change | None, float]:
        change = self._changes.get(key)
        if change is None:
            return None, 1.0
        return change, min(1.0, max(0.0, (self._now() - change.started) / self._change_seconds(change)))

    def _sync_frames(self) -> None:
        if self._spinning_keys() or self._entrance_start is not None:
            if not self._frames.isActive():
                self._frames.start()
        elif self._frames.isActive():
            self._frames.stop()

    def _on_frame(self) -> None:
        now = self._now()
        if self._entrance_start is not None:
            self.update(self.visibleRegion())
            if self._entrance_finished(now):
                self._entrance_start = None
                self._entrance_order = {}
        finished = [key for key, change in self._changes.items() if now - change.started >= self._change_seconds(change)]
        for key in finished:
            del self._changes[key]
        if self._probe_sheen is not None and now - self._probe_sheen[1] >= self.PROBE_SHEEN_SECONDS:
            finished.append(self._probe_sheen[0])
            self._probe_sheen = None
        for key in self._spinning_keys() | set(finished):
            index = self._index_of(key)
            if index >= 0:
                self.update(self._rects[index])
        self._sync_frames()

    def flash(self, key: str) -> None:
        """Плитка коротко подсвечивается акцентом — выбор принят."""
        if not key or not are_live_animations_enabled():
            return
        self._flash[key] = 1.0
        self._flash_anim.stop()
        self._flash_anim.start()

    def tile_rect(self, key: str) -> QRect:
        index = self._index_of(key)
        return QRect(self._rects[index]) if index >= 0 else QRect()

    def focus_tile(self, key: str) -> bool:
        """Показать найденную плитку, не меняя её переключатель или профиль."""
        return self.focus_tiles((key,))

    def focus_tiles(self, keys: tuple[str, ...]) -> bool:
        keys = tuple(dict.fromkeys(key for key in keys if self._index_of(key) >= 0))
        if not keys:
            return False
        self.finish_float_in()
        self.setFocus(Qt.FocusReason.OtherFocusReason)
        self._set_cursor(self._index_of(keys[0]), ensure_visible=False)
        self._focus_anim.stop()
        self._focus_static_timer.stop()
        # Повторный переход продолжает с текущей высоты, без скачка к нулю.
        self._focus_origins = {key: self._focus_values.get(key, (0.0, 0.0))
                               for key in sorted(keys, key=self._index_of)}
        previous = tuple(self._focus_values)
        self._focus_values = dict(self._focus_origins)
        for key in previous:
            self._update_focus_tile(key)
        if are_live_animations_enabled():
            self._focus_anim.start()
        else:
            # Подсветка подтверждает переход и при отключённом движении.
            self._focus_values = {key: (1.0, 0.0) for key in keys}
            for key in keys:
                self._update_focus_tile(key)
            self._focus_static_timer.start(self.FOCUS_MS)
        return True

    def _update_focus_tile(self, key: str) -> None:
        index = self._index_of(key)
        if index >= 0:
            # Прежняя и новая позиции входят в область перерисовки: иначе
            # поднятая плитка оставляет полосу пикселей после возвращения.
            self.update(self._rects[index].adjusted(0, -8, 0, 1))

    def _on_focus_value(self, value) -> None:
        ease = lambda p: 1.0 - (1.0 - max(0.0, min(1.0, p))) ** 3
        moving = are_live_animations_enabled()
        for rank, (key, (initial_light, initial_lift)) in enumerate(self._focus_origins.items()):
            p = max(0.0, min(1.0, (float(value) * self.FOCUS_MS - min(rank, 2) * 45) / 1100.0))
            light = initial_light + (1.0 - initial_light) * ease(p / 0.12) if p < 0.12 else (
                1.0 if p < 0.55 else 1.0 - ease((p - 0.55) / 0.45))
            if p < 0.16:
                lift = initial_lift + (self.FOCUS_LIFT_PX - initial_lift) * ease(p / 0.16)
            elif p < 0.37:
                lift = self.FOCUS_LIFT_PX * (1.0 - ease((p - 0.16) / 0.21))
            elif p < 0.50:
                lift = 2.0 * ease((p - 0.37) / 0.13)
            else:
                lift = 2.0 * (1.0 - ease((p - 0.50) / 0.16))
            self._focus_values[key] = (light, lift if moving else 0.0)
            self._update_focus_tile(key)

    def _clear_focus(self) -> None:
        self._focus_static_timer.stop()
        keys = tuple(self._focus_values)
        self._focus_values.clear()
        self._focus_origins.clear()
        for key in keys:
            self._update_focus_tile(key)

    def hideEvent(self, event) -> None:  # noqa: N802
        if hasattr(self, "_focus_anim"):
            self._focus_anim.stop()
            self._clear_focus()
        super().hideEvent(event)

    def choice_rect(self, key: str, profile_id: str) -> QRect:
        """Где на сетке иконка профиля (для тестов и подсказок)."""
        index = self._index_of(key)
        if index < 0:
            return QRect()
        tile, rect = self._tiles[index], self._rects[index]
        for slot, position in self._placed_choices(tile, rect):
            if tile.choices[slot].profile_id == profile_id:
                return self._choice_rect(rect, position)
        return QRect()

    # ── раскладка ────────────────────────────────────────────

    def _note_text_width(self, tile_width: int) -> int:
        return tile_width - 2 * self._PAD - self._ICON - 10

    def _title_lines(self, tile: HostsTile, tile_width: int) -> list[str]:
        """Название по словам в строки. Считаем полужирным шрифтом, чтобы
        высота плитки не прыгала при включении тумблера."""
        if tile.has_choices:
            return [tile.title]
        width = self._note_text_width(tile_width)
        first = width - (self._SWITCH.width() + 10) if tile.has_switch else width
        return wrap_lines(tile.title, QFontMetrics(self._title_font_on), width, first_width=first) or [tile.title]

    def _tile_height(self, tile: HostsTile, tile_width: int) -> int:
        """Длинные название и пояснение видны целиком: плитка становится выше."""
        if tile.has_choices:
            return self.TILE_HEIGHT
        extra_title = self._TITLE_LINE * (len(self._title_lines(tile, tile_width)) - 1)
        if not tile.note:
            return max(self.TILE_HEIGHT, self._PAD + extra_title + self._TITLE_LINE + self._PAD)
        lines = wrap_lines(tile.note, QFontMetrics(self._caption_font), self._note_text_width(tile_width))
        return max(self.TILE_HEIGHT, self._PAD + extra_title + self._NOTE_TOP + self._NOTE_LINE * len(lines) + self._PAD - 2)

    def _relayout(self) -> None:
        width = max(self.width() - self.SCROLLBAR_GUTTER, self.TILE_MIN_WIDTH)
        columns = max(1, (width + self.GAP) // (self.TILE_MIN_WIDTH + self.GAP))
        tile_width = (width - self.GAP * (columns - 1)) // columns
        self._columns = columns
        self._rects = [QRect() for _tile in self._tiles]
        y = 0
        row: list[int] = []

        def close_row() -> None:
            # Все плитки ряда одной высоты — по самой длинной подписи в ряду.
            nonlocal y
            if not row:
                return
            height = max(self._tile_height(self._tiles[index], tile_width) for index in row)
            for column, index in enumerate(row):
                self._rects[index] = QRect(column * (tile_width + self.GAP), y, tile_width, height)
            y += height + self.GAP
            row.clear()

        for index, tile in enumerate(self._tiles):
            if tile.kind == "tile":
                if len(row) >= columns:
                    close_row()
                row.append(index)
                continue
            if row:
                close_row()
            if tile.kind == "group" and y:
                y += 12
            height = self.GROUP_HEIGHT + (self.LEGEND_HEIGHT if tile.legend else 0)
            self._rects[index] = QRect(0, y, width, height)
            y += height
        if row:
            close_row()
            y -= self.GAP
        height = max(y, self.GROUP_HEIGHT)
        if self.height() != height:
            self.setFixedHeight(height)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if event.oldSize().width() != event.size().width():
            self._relayout()
            # Картинки плиток старой ширины больше не понадобятся.
            sizes = {(rect.width(), rect.height()) for rect in self._rects}
            self._pixmaps = {key: pixmap for key, pixmap in self._pixmaps.items() if (key[1], key[2]) in sizes}

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(self.TILE_MIN_WIDTH * 3, self.height())

    def _key_at(self, index: int) -> str:
        if 0 <= index < len(self._tiles) and self._tiles[index].kind == "tile":
            return self._tiles[index].key
        return ""

    def _index_of(self, key: str) -> int:
        if not key:
            return -1
        for index, tile in enumerate(self._tiles):
            if tile.kind == "tile" and tile.key == key:
                return index
        return -1

    def index_at(self, point: QPoint) -> int:
        for index, rect in enumerate(self._rects):
            if self._tiles[index].kind == "tile" and rect.contains(point):
                return index
        return -1

    def _choice_at(self, index: int, point: QPoint) -> int:
        """Номер иконки профиля под точкой (только доступные), иначе -1."""
        if not self._is_clickable(index):
            return -1
        tile, rect = self._tiles[index], self._rects[index]
        for slot, position in self._placed_choices(tile, rect):
            if self._choice_rect(rect, position).contains(point):
                return slot
        return -1

    def _is_clickable(self, index: int) -> bool:
        return 0 <= index < len(self._tiles) and self._tiles[index].kind == "tile" and self._tiles[index].enabled

    def _clickable(self) -> list[int]:
        return [index for index in range(len(self._tiles)) if self._is_clickable(index)]

    def _switch_rect(self, rect: QRect) -> QRect:
        size = self._SWITCH
        return QRect(rect.right() - self._PAD - size.width(), rect.top() + self._PAD, size.width(), size.height())

    def _choice_rect(self, rect: QRect, slot: int) -> QRect:
        size = self._CHOICE
        left = rect.left() + self._PAD + slot * (size + self._CHOICE_GAP)
        return QRect(left, rect.bottom() - self._PAD - size + 3, size, size)

    def _state_text(self, tile: HostsTile) -> str:
        """Подпись справа от названия DNS-плитки: профиль, «Выкл.» или ход дела."""
        if not tile.has_choices:
            return ""
        return self._pending_text() if tile.pending else tile.state_text

    @staticmethod
    def _shows_best(tile: HostsTile) -> bool:
        """Молния у текущего профиля только когда он лучший по проверке.

        Подпись справа — текущий профиль или «Выкл.». Молния у неё при любом
        найденном лучшем читалась как «выбранный и есть лучший», хотя лучший
        мог быть соседним значком; его и так отмечает молния на значке.
        """
        return bool(tile.best) and tile.best == tile.selected and not tile.pending and not tile.probing

    def _state_width(self, tile: HostsTile, rect: QRect) -> int:
        state = self._state_text(tile)
        if not state:
            return 0
        width = QFontMetrics(self._caption_font).horizontalAdvance(state) + 2
        if self._shows_best(tile):
            width += self._BEST_BOLT + 4
        limit = (rect.width() - 2 * self._PAD) // 2
        if tile.probing or self._shows_best(tile):
            # Ход и итог проверки — подписи временные: уступает подпись, а не
            # название сервиса, иначе «ChatGPT & Sora» превращался в «ChatGP…».
            usable = rect.width() - 2 * self._PAD - self._ICON - 10
            font = self._title_font_on if tile.is_on else self._title_font
            room = usable - QFontMetrics(font).horizontalAdvance(tile.title) - self._PROBE - self._PROBE_GAP - 10
            limit = max(min(limit, room), usable // 4)
        return min(width, limit)

    def _title_right(self, tile: HostsTile, rect: QRect) -> int:
        """Где кончается место первой строки названия."""
        right = rect.right() - self._PAD
        if tile.has_switch:
            return self._switch_rect(rect).left() - 10
        state_width = self._state_width(tile, rect)
        if state_width:
            right -= state_width + 10
        if tile.can_probe:
            right -= self._PROBE + self._PROBE_GAP
        return right

    def _probe_rect(self, tile: HostsTile, rect: QRect) -> QRect:
        """Круглая кнопка проверки — сразу за названием, в его строке."""
        if not tile.can_probe:
            return QRect()
        text_left = rect.left() + self._PAD + self._ICON + 10
        font = self._title_font_on if tile.is_on else self._title_font
        room = max(0, self._title_right(tile, rect) - text_left)
        title_width = min(QFontMetrics(font).horizontalAdvance(tile.title), room)
        size = self._PROBE
        return QRect(text_left + title_width + self._PROBE_GAP, rect.top() + self._PAD - 2 + (22 - size) // 2, size, size)

    def probe_rect(self, key: str) -> QRect:
        """Где на сетке кнопка проверки плитки (для тестов и подсказок)."""
        index = self._index_of(key)
        return self._probe_rect(self._tiles[index], self._rects[index]) if index >= 0 else QRect()

    def _probe_hit(self, index: int, point: QPoint) -> bool:
        if not self._is_clickable(index):
            return False
        return self._probe_rect(self._tiles[index], self._rects[index]).contains(point)

    def _visible_slots(self, rect: QRect) -> int:
        """Сколько иконок влезает в ширину плитки."""
        room = rect.width() - 2 * self._PAD + self._CHOICE_GAP
        return max(0, room // (self._CHOICE + self._CHOICE_GAP))

    def _placed_choices(self, tile: HostsTile, rect: QRect) -> list[tuple[int, int]]:
        """(номер профиля в tile.choices, место на плитке) — подряд, без дыр.

        Раньше место совпадало с номером профиля в каталоге, и профиль,
        которого у сервиса нет, оставлял пустое место: у AMD, Dyson,
        Posthog в ряду зияли дыры там, где у соседей стоял AstraCat.
        Столбцы от этого выравнивались, но ряд читался как сломанный.
        Номер профиля остаётся номером — по нему наведение, нажатие и
        выбор, — а место считается только среди доступных.
        """
        limit = self._visible_slots(rect)
        placed: list[tuple[int, int]] = []
        for slot, choice in enumerate(tile.choices):
            if not choice.available:
                continue
            if len(placed) >= limit:
                break
            placed.append((slot, len(placed)))
        return placed

    def _visible_rect_in_viewport(self) -> QRect:
        """Определяет видимую область сетки внутри родительского скролла (Lazy Rendering).

        Не тратит время и память на отрисовку сотен плиток, находящихся за
        пределами экрана. Буфер в 120 px сверху и снизу страхует от мигания при
        быстром скролле колесом мыши.
        """
        parent = self.parent()
        viewport = None
        while parent is not None:
            if hasattr(parent, "viewport") and callable(parent.viewport):
                viewport = parent.viewport()
                break
            parent = parent.parent()

        if viewport is not None:
            try:
                vp_rect = viewport.rect()
                top_left = self.mapFromGlobal(viewport.mapToGlobal(vp_rect.topLeft()))
                bottom_right = self.mapFromGlobal(viewport.mapToGlobal(vp_rect.bottomRight()))
                visible = QRect(top_left, bottom_right)
                return visible.adjusted(-40, -120, 40, 120)
            except Exception:
                pass
        return self.rect()

    # ── отрисовка ────────────────────────────────────────────

    def paintEvent(self, event) -> None:  # noqa: N802
        visible_clip = self._visible_rect_in_viewport()
        dirty = event.rect().intersected(visible_clip)
        if dirty.isEmpty():
            return

        tokens = get_theme_tokens()
        dark = isDarkTheme()
        accent = QColor(themeColor()).name()
        dpr = self.devicePixelRatioF()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self._live_keys = self._spinning_keys()
        now = self._now()
        for index, rect in enumerate(self._rects):
            if not rect.adjusted(0, -8, 0, int(FLOAT_IN_RISE_PX)).intersects(dirty):
                continue
            entrance = self._entrance_progress(index, now)
            if entrance <= 0.0:
                continue
            lift = self._focus_values.get(self._tiles[index].key, (0.0, 0.0))[1]
            transformed = entrance < 1.0 or lift > 0.0
            if transformed:
                painter.save()
                painter.setOpacity(entrance)
                painter.translate(0.0, FLOAT_IN_RISE_PX * (1.0 - entrance) - lift)
            tile = self._tiles[index]
            if tile.kind == "tile":
                painter.drawPixmap(rect.topLeft(), self._tile_pixmap(index, rect, tile, tokens, dark, accent, dpr))
            else:
                self._paint_header(painter, rect, tile, tokens)
            if transformed:
                painter.restore()
        painter.end()

    def _tile_state(self, index: int) -> tuple:
        hovered = index == self._hover or (index == self._cursor and self.hasFocus())
        return (
            hovered,
            index == self._pressed,
            self._hover_choice if index == self._hover else -1,
            self._pressed_choice if index == self._pressed else -1,
            self._hover_probe and index == self._hover,
            self._pressed_probe and index == self._pressed,
        )

    def _tile_pixmap(self, index: int, rect: QRect, tile: HostsTile, tokens, dark: bool, accent: str, dpr: float) -> QPixmap:
        flash = self._flash.get(tile.key, 0.0)
        # Во время вспышки и кручения плитка рисуется по кадрам, без кэша.
        live = flash > 0 or tile.key in self._live_keys or tile.key in self._focus_values
        key = (tile, rect.width(), rect.height(), self._tile_state(index), dark, accent, dpr)
        cached = None if live else self._pixmaps.get(key)
        if cached is not None:
            return cached
        pixmap = QPixmap(int(rect.width() * dpr), int(rect.height() * dpr))
        pixmap.setDevicePixelRatio(dpr)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self._paint_tile(painter, index, QRect(0, 0, rect.width(), rect.height()), tile, tokens, dark)
        painter.end()
        self.rendered_tiles += 1
        if not live:
            if len(self._pixmaps) >= max(64, len(self._tiles) * 4):
                # Смена темы, акцента или масштаба экрана копит новые ключи.
                self._pixmaps.clear()
            self._pixmaps[key] = pixmap
        return pixmap

    def _paint_header(self, painter: QPainter, rect: QRect, tile: HostsTile, tokens) -> None:
        # Как StrongBodyLabel: 14 px, полужирный; счётчик — приглушённый.
        title_font = self._header_font
        painter.setFont(title_font)
        painter.setPen(to_qcolor(tokens.fg))
        title_area = QRect(rect.left(), rect.top(), rect.width(), self.GROUP_HEIGHT)
        area = title_area.adjusted(2, 0, 0, -8)
        align = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom)
        painter.drawText(area, align, tile.title)
        if tile.counter:
            offset = QFontMetrics(title_font).horizontalAdvance(tile.title) + 10
            painter.setFont(self._caption_font)
            painter.setPen(to_qcolor(tokens.fg_faint))
            painter.drawText(area.adjusted(offset, 0, 0, -1), align, tile.counter)
        if tile.legend:
            legend_area = QRect(rect.left() + 2, title_area.bottom() - 4, rect.width() - 2, self.LEGEND_HEIGHT)
            self._paint_legend(painter, legend_area, tile.legend, tokens)

    def _paint_legend(self, painter: QPainter, area: QRect, legend: tuple[HostsChoice, ...], tokens) -> None:
        """Под заголовком группы: «иконка название» всех провайдеров, в одну строку."""
        metrics = QFontMetrics(self._caption_font)
        icon = self._LEGEND_ICON
        painter.setFont(self._caption_font)
        painter.setPen(to_qcolor(tokens.fg_muted))
        left = area.left()
        for choice in legend:
            width = icon + 5 + metrics.horizontalAdvance(choice.label)
            if left + width > area.right():
                break
            pixmap = profile_icon_pixmap(choice.icon_name, color=choice.color, size=icon)
            painter.drawPixmap(left, area.top() + (area.height() - icon) // 2, pixmap)
            text_rect = QRect(left + icon + 5, area.top(), width - icon - 5 + 2, area.height())
            painter.drawText(text_rect, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), choice.label)
            left += width + 16

    def _card_colors(self, index: int, tile: HostsTile, dark: bool) -> tuple[QColor, QColor, QColor | None]:
        """Фон и рамка — как у CardWidget; включённая подкрашена акцентом."""
        hovered = index == self._hover or (index == self._cursor and self.hasFocus())
        # Нажатие по иконке профиля или кнопке проверки не «продавливает» всю карточку.
        pressed = index == self._pressed and self._pressed_choice < 0 and not self._pressed_probe
        if dark:
            fill = QColor(255, 255, 255, 8 if pressed else (21 if hovered else 13))
            border = QColor(255, 255, 255, 18 if pressed else (13 if hovered else 0))
            border = border if border.alpha() else QColor(0, 0, 0, 48)
        else:
            fill = QColor(255, 255, 255, 118 if pressed else (230 if hovered else 170))
            border = QColor(0, 0, 0, 27 if hovered else 15)
        tint_alpha = 0
        if tile.is_on:
            tint_alpha = 16 if dark else 20
        flash = self._flash.get(tile.key, 0.0)
        if flash > 0:
            tint_alpha += int(60 * flash)
        tint_alpha += int(72 * self._focus_values.get(tile.key, (0.0, 0.0))[0])
        tint = None
        if tint_alpha:
            tint = QColor(themeColor())
            tint.setAlpha(min(255, tint_alpha))
        return fill, border, tint

    def _paint_tile(self, painter: QPainter, index: int, rect: QRect, tile: HostsTile, tokens, dark: bool) -> None:
        painter.save()
        if not tile.enabled:
            painter.setOpacity(0.5)

        fill, border, tint = self._card_colors(index, tile, dark)
        box = QRectF(rect).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(box, self._RADIUS, self._RADIUS)
        painter.fillPath(path, fill)
        if tint is not None:
            painter.fillPath(path, tint)
        painter.setPen(border)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
        focus = self._focus_values.get(tile.key, (0.0, 0.0))[0]
        if focus > 0.0:
            outline = to_qcolor(tokens.fg)
            outline.setAlpha(round(190 * focus))
            painter.setPen(QPen(outline, 1.6))
            painter.drawPath(path)

        pad = self._PAD
        icon_color = (tile.icon_color or tokens.icon_fg) if tile.is_on else tokens.icon_fg_muted
        # Значок сервиса: фирменный логотип («simple:<имя>:<буквы>») или
        # значок из шрифта. Шрифтовой глобус и общие картинки (чип у AMD,
        # Intel и Nvidia разом) не отличали сервисы друг от друга.
        icon = profile_icon_pixmap(
            tile.icon_name or "fa5s.globe",
            color=icon_color,
            size=self._ICON,
            muted=not tile.is_on,
        )
        angle, glow_alpha, glow_color = self._icon_motion(tile, self._now())
        if glow_alpha > 0 or angle:
            # Переключили: иконка сервиса качается и светится.
            center = QPointF(rect.left() + pad + self._ICON / 2, rect.top() + pad + self._ICON / 2)
            if glow_alpha > 0:
                _change, progress = self._change_progress(tile.key)
                self._paint_glow(painter, center, 14.0 + 10.0 * progress, glow_color, glow_alpha)
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            painter.translate(center)
            painter.rotate(angle)
            painter.drawPixmap(QPointF(-self._ICON / 2, -self._ICON / 2), icon)
            painter.restore()
        else:
            painter.drawPixmap(rect.left() + pad, rect.top() + pad, icon)

        text_left = rect.left() + pad + self._ICON + 10
        # Место названия считает _title_right: по нему же стоит кнопка проверки.
        right_edge = self._title_right(tile, rect)
        if tile.has_choices:
            # Справа от названия — выбранный профиль, «записываю…» или ход проверки.
            state = self._state_text(tile)
            if state:
                metrics = QFontMetrics(self._caption_font)
                state_width = self._state_width(tile, rect)
                state_rect = QRect(rect.right() - pad - state_width, rect.top() + pad - 2, state_width, 22)
                painter.setFont(self._caption_font)
                shows_best = self._shows_best(tile)
                if shows_best:
                    painter.setPen(QColor(self._MARK_BEST))
                elif tile.pending or tile.is_on or tile.probing:
                    painter.setPen(QColor(themeColor()))
                else:
                    painter.setPen(to_qcolor(tokens.fg_muted))
                bolt_room = self._BEST_BOLT + 4 if shows_best else 0
                text = metrics.elidedText(state, Qt.TextElideMode.ElideRight, max(0, state_width - bolt_room))
                painter.drawText(state_rect, int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter), text)
                if shows_best:
                    # Молния перед именем лучшего профиля — та же, что на его значке.
                    bolt = get_cached_qta_pixmap("fa5s.bolt", color=self._MARK_BEST, size=self._BEST_BOLT)
                    bolt_left = state_rect.left() + state_width - metrics.horizontalAdvance(text) - bolt_room
                    painter.drawPixmap(bolt_left, state_rect.top() + (state_rect.height() - self._BEST_BOLT) // 2 + 1, bolt)

        # Название: как BodyLabel, 14 px; лишнее — многоточием (полное — в подсказке).
        title_font = self._title_font_on if tile.is_on else self._title_font
        painter.setFont(title_font)
        painter.setPen(to_qcolor(tokens.fg))
        title_lines = self._title_lines(tile, rect.width())
        for number, line in enumerate(title_lines):
            # Тумблер занимает только первую строку, дальше название во всю ширину.
            line_right = right_edge if number == 0 else rect.right() - pad
            title_rect = QRect(text_left, rect.top() + pad - 2 + self._TITLE_LINE * number, max(0, line_right - text_left), 22)
            painter.drawText(
                title_rect,
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                QFontMetrics(title_font).elidedText(line, Qt.TextElideMode.ElideRight, title_rect.width()),
            )
        title_shift = self._TITLE_LINE * (len(title_lines) - 1)

        if tile.has_switch:
            self._paint_switch(painter, self._switch_rect(rect), tile, dark)
        if tile.can_probe:
            self._paint_probe(painter, index, rect, tile, tokens, dark)

        # Вторая строка: иконки профилей или пояснение (как CaptionLabel, 12 px).
        if tile.has_choices:
            self._paint_choices(painter, index, rect, tile, tokens, dark)
            change, progress = self._change_progress(tile.key)
            if change is not None and change.kind == "probe" and change.profile_id and progress < 1.0:
                # Проверка нашла лучший: по всей плитке проходит блик.
                paint_sheen(painter, rect, tokens, min(1.0, progress / 0.7), radius=self._RADIUS)
        else:
            caption_rect = QRect(text_left, rect.top() + pad + 22 + title_shift, rect.right() - pad - text_left, 20)
            if tile.pending:
                self._paint_caption(painter, caption_rect, self._pending_text(), tokens, accent=True)
            elif tile.note:
                # Пояснение переносится по словам целиком: высоту плитки задал _relayout.
                note_width = self._note_text_width(rect.width())
                lines = wrap_lines(tile.note, QFontMetrics(self._caption_font), note_width)
                for number, line in enumerate(lines):
                    top = rect.top() + pad + title_shift + self._NOTE_TOP + self._NOTE_LINE * number
                    self._paint_caption(painter, QRect(text_left, top, note_width, self._NOTE_LINE + 1), line, tokens)
        painter.restore()

    @staticmethod
    def _pending_text() -> str:
        return "записываю…"

    def _paint_caption(self, painter: QPainter, area: QRect, text: str, tokens, *, accent: bool = False) -> None:
        if area.width() <= 8:
            return
        painter.setFont(self._caption_font)
        painter.setPen(QColor(themeColor()) if accent else to_qcolor(tokens.fg_muted))
        painter.drawText(
            area,
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            QFontMetrics(self._caption_font).elidedText(text, Qt.TextElideMode.ElideRight, area.width()),
        )

    def _paint_choices(self, painter: QPainter, index: int, rect: QRect, tile: HostsTile, tokens, dark: bool) -> None:
        """Ряд иконок профилей. Интерфейс безрамочный: выбранная выделена только
        мягкой заливкой цвета провайдера и значком в полном цвете, без обводки."""
        hover_slot = self._hover_choice if index == self._hover else -1
        pressed_slot = self._pressed_choice if index == self._pressed else -1
        muted = QColor(255, 255, 255, 110) if dark else QColor(0, 0, 0, 95)
        change, progress = self._change_progress(tile.key)
        spinning = tile.pending and are_live_animations_enabled()
        sparks_from: QPointF | None = None
        for slot, position in self._placed_choices(tile, rect):
            choice = tile.choices[slot]
            area = QRectF(self._choice_rect(rect, position))
            selected = (choice.profile_id or None) == tile.selected
            color = QColor(choice.color)
            painter.setPen(Qt.PenStyle.NoPen)
            # Кручение и свечение: выбранная только что (pick), выключенная
            # (drop — назад и серым) и выбранная, пока идёт запись.
            angle, glow_radius, glow_alpha, glow_color = 0.0, 0.0, 0, color
            if change is not None and change.profile_id == choice.profile_id and progress < 1.0:
                eased = 1.0 - (1.0 - progress) ** 3
                glow_radius = 12.0 + 12.0 * eased
                glow_alpha = int(170 * (1.0 - progress))
                if change.kind == "probe":
                    # Проверка назвала лучший: вспышка без оборота — оборот
                    # означает «выбрано», а тут только совет.
                    glow_color = QColor(self._MARK_BEST)
                    glow_radius = 13.0 + 16.0 * eased
                    glow_alpha = int(210 * (1.0 - progress) ** 1.4)
                else:
                    angle = 360.0 * eased * (1 if change.kind == "pick" else -1)
                    if change.kind == "drop":
                        glow_color = QColor(160, 160, 160)
            elif spinning and selected:
                now = self._now()
                angle = (now * 420.0) % 360.0
                glow_radius = 17.0
                glow_alpha = int(70 + 50 * math.sin(now * 7.0))
            if glow_alpha > 0:
                self._paint_glow(painter, area.center(), glow_radius, glow_color, glow_alpha)
                painter.setPen(Qt.PenStyle.NoPen)
            if selected:
                back = QColor(color)
                back.setAlpha(86 if dark else 60)
            elif slot == pressed_slot:
                back = QColor(255, 255, 255, 10) if dark else QColor(0, 0, 0, 14)
            elif slot == hover_slot:
                back = QColor(255, 255, 255, 26) if dark else QColor(0, 0, 0, 10)
            else:
                back = QColor(255, 255, 255, 12) if dark else QColor(0, 0, 0, 6)
            painter.setBrush(back)
            painter.drawEllipse(area)
            highlighted = selected or slot == hover_slot or angle != 0.0
            icon_color = choice.color if highlighted else muted.name(QColor.NameFormat.HexArgb)
            size = self._CHOICE_ICON
            pixmap = profile_icon_pixmap(choice.icon_name, color=icon_color, size=size)
            # Не открывшийся профиль тускнеет, пока на него не навели.
            dimmed = choice.mark == "bad" and not highlighted
            if dimmed:
                painter.setOpacity(painter.opacity() * 0.45)
            if angle:
                painter.save()
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                painter.translate(area.center())
                painter.rotate(angle)
                painter.drawPixmap(QPointF(-size / 2, -size / 2), pixmap)
                painter.restore()
            else:
                offset = (self._CHOICE - size) // 2
                painter.drawPixmap(int(area.left()) + offset, int(area.top()) + offset, pixmap)
            if dimmed:
                painter.setOpacity(painter.opacity() / 0.45)
            if choice.mark:
                finishing = change is not None and change.kind == "probe" and progress < 1.0
                scale = 1.0
                if finishing:
                    # Отметки «выскакивают» по очереди, слева направо.
                    elapsed = progress * self.PROBE_DONE_SECONDS - 0.05 * position
                    scale = _ease_out_back(min(1.0, max(0.0, elapsed / 0.3)))
                self._paint_mark(painter, area, choice.mark, dark, scale)
                if finishing and choice.mark == "best":
                    # Блик по значку лучшего; искры — после всего ряда, иначе
                    # их закрывали бы круги соседних значков.
                    paint_sheen(painter, area.toRect(), tokens, min(1.0, progress / 0.55), radius=self._CHOICE / 2)
                    sparks_from = area.center()
        if sparks_from is not None:
            self._paint_sparks(painter, sparks_from, progress)

    def _paint_mark(self, painter: QPainter, area: QRectF, mark: str, dark: bool, scale: float = 1.0) -> None:
        """Итог проверки на значке профиля: точка в углу; у лучшего — кольцо и
        золотой кружок с молнией."""
        if scale <= 0.0:
            return
        # Ободок цвета карточки отделяет отметку от круга значка.
        rim = QColor(43, 43, 43) if dark else QColor(250, 250, 250)
        painter.save()
        if mark == "best":
            color = QColor(self._MARK_BEST)
            ring = QColor(color)
            ring.setAlphaF(min(1.0, scale))
            pen = QPen(ring)
            pen.setWidthF(1.6)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(area.adjusted(0.8, 0.8, -0.8, -0.8))
            center = QPointF(area.right() - 3.0, area.bottom() - 3.0)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(rim)
            painter.drawEllipse(center, 6.6 * scale, 6.6 * scale)
            painter.setBrush(color)
            painter.drawEllipse(center, 5.4 * scale, 5.4 * scale)
            bolt = get_cached_qta_pixmap("fa5s.bolt", color="#2a2000", size=7)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            painter.translate(center)
            painter.scale(scale, scale)
            painter.drawPixmap(QPointF(-3.5, -3.5), bolt)
        else:
            color = QColor(self._MARK_BAD if mark == "bad" else self._MARK_GOOD)
            center = QPointF(area.right() - 3.5, area.bottom() - 3.5)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(rim)
            painter.drawEllipse(center, 4.5 * scale, 4.5 * scale)
            painter.setBrush(color)
            painter.drawEllipse(center, 3.0 * scale, 3.0 * scale)
        painter.restore()

    def _paint_sparks(self, painter: QPainter, center: QPointF, progress: float) -> None:
        """Искры от лучшего профиля: четырёхлучевые звёздочки разлетаются и гаснут."""
        eased = 1.0 - (1.0 - progress) ** 3
        fade = (1.0 - progress) ** 1.3
        if fade <= 0.01:
            return
        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        for number in range(7):
            angle = math.radians(18.0 + number * (360.0 / 7.0))
            # Через одну — дальше и мельче: разлёт не выглядит ровным кольцом.
            far = number % 2 == 0
            distance = (9.0 + 19.0 * eased) * (1.0 if far else 0.72)
            size = (2.9 if far else 2.1) * (0.35 + 0.65 * fade)
            color = QColor(self._MARK_BEST if far else "#ffffff")
            color.setAlphaF(min(1.0, fade * (1.0 if far else 0.85)))
            painter.setBrush(color)
            point = QPointF(center.x() + math.cos(angle) * distance, center.y() + math.sin(angle) * distance)
            painter.drawPath(_spark_path(point, size))
        painter.restore()

    def _paint_probe(self, painter: QPainter, index: int, rect: QRect, tile: HostsTile, tokens, dark: bool) -> None:
        """Кнопка проверки: круг как у значков профилей, со своим значком.

        Покой — полоски сигнала; идёт проверка — кольцо крутится и светится,
        как выбранный профиль во время записи. Выбор кнопка не меняет никогда:
        после проверки щелчок по ней — проверка заново, а лучший профиль
        человек ставит сам, щелчком по его значку с молнией.
        """
        area = QRectF(self._probe_rect(tile, rect))
        hovered = self._hover_probe and index == self._hover
        pressed = self._pressed_probe and index == self._pressed
        accent = QColor(themeColor())
        now = self._now()
        live = are_live_animations_enabled()
        if tile.probing and live:
            self._paint_glow(painter, area.center(), 15.0, accent, int(70 + 45 * math.sin(now * 7.0)))
        change, done = self._change_progress(tile.key)
        if change is not None and change.kind == "probe" and done < 1.0:
            # Проверка закончилась: от кнопки расходится кольцо — золотое,
            # если лучший нашёлся, красное, если не открылся ни один.
            ripple = QColor(self._MARK_BEST if change.profile_id else self._MARK_BAD)
            ripple.setAlphaF(0.75 * (1.0 - done) ** 1.5)
            pen = QPen(ripple)
            pen.setWidthF(1.5)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            radius = self._PROBE / 2 + 8.0 * (1.0 - (1.0 - done) ** 3)
            painter.drawEllipse(area.center(), radius, radius)
        if pressed:
            back = QColor(255, 255, 255, 10) if dark else QColor(0, 0, 0, 14)
        elif hovered or tile.probing:
            back = QColor(255, 255, 255, 26) if dark else QColor(0, 0, 0, 10)
        else:
            back = QColor(255, 255, 255, 12) if dark else QColor(0, 0, 0, 6)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(back)
        painter.drawEllipse(area)

        if tile.probing:
            self._paint_probe_spinner(painter, area, accent, now if live else 0.0)
        else:
            muted = QColor(255, 255, 255, 140) if dark else QColor(0, 0, 0, 120)
            icon_color = accent.name() if hovered else muted.name(QColor.NameFormat.HexArgb)
            size = self._PROBE_ICON
            pixmap = get_cached_qta_pixmap("fa5s.signal", color=icon_color, size=size)
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            painter.translate(area.center())
            if pressed:
                painter.scale(0.88, 0.88)
            painter.drawPixmap(QPointF(-size / 2, -size / 2), pixmap)
            painter.restore()

        sheen = self._probe_sheen
        if sheen is not None and sheen[0] == tile.key and live:
            progress = (now - sheen[1]) / self.PROBE_SHEEN_SECONDS
            if 0.0 <= progress < 1.0:
                paint_sheen(painter, area.toRect(), tokens, progress, radius=self._PROBE / 2)

    @staticmethod
    def _paint_probe_spinner(painter: QPainter, area: QRectF, color: QColor, now: float) -> None:
        """Кольцо ожидания: дуга, нарисованная вокруг центра кнопки.

        Раньше крутился значок из шрифта. Глиф в своей картинке стоит не
        точно по центру, и при вращении его водило по кругу — «не по оси».
        Дуга рисуется от центра кнопки, сместиться ей некуда.
        """
        radius = 4.6
        ring = QRectF(area.center().x() - radius, area.center().y() - radius, radius * 2, radius * 2)
        painter.save()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        track = QColor(color)
        track.setAlpha(60)
        pen = QPen(track)
        pen.setWidthF(1.7)
        painter.setPen(pen)
        painter.drawEllipse(ring)
        pen.setColor(color)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        # Углы у drawArc — в шестнадцатых долях градуса, против часовой.
        start = -((now * 420.0) % 360.0)
        painter.drawArc(ring, int(start * 16), int(-110 * 16))
        painter.restore()

    def _icon_motion(self, tile: HostsTile, now: float) -> tuple[float, int, QColor]:
        """Покачивание и свечение иконки сервиса при смене: (угол, прозрачность, цвет).

        Затухающие колебания влево-вправо; включили — свечение цвета сервиса,
        выключили — серое. Без идущей смены — покой.
        """
        change = self._changes.get(tile.key)
        if change is None or change.kind == "probe":
            return 0.0, 0, QColor()
        progress = min(1.0, max(0.0, (now - change.started) / self._change_seconds(change)))
        if progress >= 1.0:
            return 0.0, 0, QColor()
        angle = 16.0 * math.sin(progress * 4.0 * math.pi) * (1.0 - progress)
        turned_on = change.kind == "pick" or (change.kind == "switch" and tile.is_on)
        color = QColor(tile.icon_color or themeColor().name()) if turned_on else QColor(160, 160, 160)
        return angle, int(170 * (1.0 - progress)), color

    @staticmethod
    def _paint_glow(painter: QPainter, center: QPointF, radius: float, color: QColor, alpha: int) -> None:
        """Мягкое круговое свечение: к краю цвет плавно уходит в прозрачность."""
        gradient = QRadialGradient(center, radius)
        inner = QColor(color)
        inner.setAlpha(max(0, min(255, alpha)))
        outer = QColor(color)
        outer.setAlpha(0)
        gradient.setColorAt(0.0, inner)
        gradient.setColorAt(1.0, outer)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(gradient)
        painter.drawEllipse(center, radius, radius)

    def _paint_switch(self, painter: QPainter, area: QRect, tile: HostsTile, dark: bool) -> None:
        """Тумблер в цветах переключателя qfluentwidgets; при смене кружок едет и светится."""
        box = QRectF(area).adjusted(1, 1, -1, -1)
        radius = box.height() / 2
        change, progress = self._change_progress(tile.key)
        if change is not None and change.kind == "switch" and progress < 1.0:
            self._paint_glow(painter, box.center(), box.width() / 2 + 10 * progress + 4, QColor(themeColor()), int(150 * (1.0 - progress)))
        if tile.is_on:
            back = QColor(themeColor())
            painter.setPen(back)
            painter.setBrush(back)
            knob = QColor(0, 0, 0) if dark else QColor(255, 255, 255)
            knob_x = box.right() - 4 - 12
        else:
            painter.setPen(QColor(255, 255, 255, 153) if dark else QColor(0, 0, 0, 133))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            knob = QColor(255, 255, 255, 201) if dark else QColor(0, 0, 0, 156)
            knob_x = box.left() + 4
        painter.drawRoundedRect(box, radius, radius)
        if change is not None and change.kind == "switch" and progress < 1.0:
            eased = 1.0 - (1.0 - progress) ** 3
            start_x = box.left() + 4 if tile.is_on else box.right() - 4 - 12
            knob_x = start_x + (knob_x - start_x) * eased
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(knob)
        painter.drawEllipse(QRectF(knob_x, box.center().y() - 6, 12, 12))

    def _on_flash_value(self, value) -> None:
        for key in list(self._flash):
            self._flash[key] = float(value)
            index = self._index_of(key)
            if index >= 0:
                self.update(self._rects[index])

    def _on_flash_finished(self) -> None:
        keys, self._flash = list(self._flash), {}
        for key in keys:
            index = self._index_of(key)
            if index >= 0:
                self.update(self._rects[index])

    # ── действия ─────────────────────────────────────────────

    def _choose(self, index: int, slot: int) -> None:
        """Иконка профиля: выбрать; уже выбранная — выключить."""
        tile = self._tiles[index]
        choice = tile.choices[slot]
        if not choice.available:
            return
        value = None if choice.profile_id == tile.selected else choice.profile_id
        self.profile_chosen.emit(tile.key, value)

    def _cycle(self, index: int) -> None:
        """С клавиатуры: следующий профиль по кругу, после последнего — выкл."""
        tile = self._tiles[index]
        available = [choice.profile_id for choice in tile.choices if choice.available and choice.profile_id]
        if not available:
            return
        if tile.selected in available:
            position = available.index(tile.selected) + 1
            value = available[position] if position < len(available) else None
        else:
            value = available[0]
        self.profile_chosen.emit(tile.key, value)

    def _probe_click(self, index: int) -> None:
        """Кнопка проверки всегда проверяет — в первый раз или заново.

        Выбор она не меняет: человек мог нарочно оставить не лучший профиль,
        и кнопка, которая молча переставляла бы его, была бы ловушкой.
        """
        if not self._is_clickable(index):
            return
        tile = self._tiles[index]
        if not tile.can_probe or tile.probing:
            return
        self.probe_requested.emit(tile.key)

    def _activate(self, index: int) -> None:
        """Enter/Пробел: тумблер переключается, DNS-профиль — следующий."""
        if not self._is_clickable(index):
            return
        tile = self._tiles[index]
        if tile.has_choices:
            self._cycle(index)
        elif tile.has_switch:
            self.activated.emit(tile.key)

    # ── мышь и клавиатура ────────────────────────────────────

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            point = event.position().toPoint()
            index = self.index_at(point)
            if self._is_clickable(index):
                self._pressed = index
                self._pressed_probe = self._probe_hit(index, point)
                self._pressed_choice = -1 if self._pressed_probe else self._choice_at(index, point)
                self.update(self._rects[index])
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            pressed, self._pressed = self._pressed, -1
            pressed_choice, self._pressed_choice = self._pressed_choice, -1
            pressed_probe, self._pressed_probe = self._pressed_probe, False
            if 0 <= pressed < len(self._rects):
                self.update(self._rects[pressed])
            point = event.position().toPoint()
            index = self.index_at(point)
            if index == pressed and self._is_clickable(index):
                # Щелчок мышью не прокручивает страницу к плитке.
                self._set_cursor(index, ensure_visible=False)
                tile = self._tiles[index]
                if pressed_probe:
                    if self._probe_hit(index, point):
                        self._probe_click(index)
                elif tile.has_choices:
                    slot = self._choice_at(index, point)
                    if slot >= 0 and slot == pressed_choice:
                        self._choose(index, slot)
                elif tile.has_switch:
                    self.activated.emit(tile.key)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        point = event.position().toPoint()
        index = self.index_at(point)
        hover = index if self._is_clickable(index) else -1
        probe = hover >= 0 and self._probe_hit(hover, point)
        slot = self._choice_at(hover, point) if hover >= 0 and not probe else -1
        self._set_hover(hover, slot, probe)
        tile = self._tiles[index] if index >= 0 else None
        clickable = tile is not None and hover >= 0 and (slot >= 0 or tile.has_switch or (probe and not tile.probing))
        self.setCursor(Qt.CursorShape.PointingHandCursor if clickable else Qt.CursorShape.ArrowCursor)
        super().mouseMoveEvent(event)

    def _tooltip_at(self, point: QPoint) -> str:
        index = self.index_at(point)
        if index < 0:
            return ""
        tile = self._tiles[index]
        if self._probe_hit(index, point):
            if tile.probing:
                return "Проверяю, через какой профиль сайт открывается…"
            if tile.best:
                return "Проверить ещё раз (Shift+Enter). Лучший профиль отмечен молнией — выберите его щелчком по значку"
            if any(choice.mark for choice in tile.choices):
                return "Проверить ещё раз (Shift+Enter)"
            return "Проверить все DNS-профили и подсказать лучший (Shift+Enter)"
        slot = self._choice_at(index, point) if self._is_clickable(index) else -1
        if slot >= 0:
            choice = tile.choices[slot]
            label = f"{choice.label} — {choice.mark_note}" if choice.mark_note else choice.label
            if (choice.profile_id or None) == tile.selected:
                return f"{label}\nВыбран; щёлкните, чтобы выключить" if choice.mark_note else f"{label} — выбран, щёлкните, чтобы выключить"
            return label
        return f"{tile.title}\n{tile.note}" if tile.note else tile.title

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._set_hover(-1, -1, False)
        super().leaveEvent(event)

    def focusInEvent(self, event) -> None:  # noqa: N802
        if not self._is_clickable(self._cursor):
            clickable = self._clickable()
            # К плитке прокручиваем только при переходе с клавиатуры (Tab),
            # а не когда фокус пришёл от щелчка мышью.
            by_keyboard = event.reason() in (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason)
            self._set_cursor(clickable[0] if clickable else -1, ensure_visible=by_keyboard)
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:  # noqa: N802
        if 0 <= self._cursor < len(self._rects):
            self.update(self._rects[self._cursor])
        super().focusOutEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        key = event.key()
        clickable = self._clickable()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            # Shift+Enter — то же, что кнопка проверки за названием.
            self._probe_click(self._cursor)
            event.accept()
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self._activate(self._cursor)
            event.accept()
            return
        if Qt.Key.Key_0 <= key <= Qt.Key.Key_9 and self._is_clickable(self._cursor):
            tile = self._tiles[self._cursor]
            if tile.has_choices:
                number = key - Qt.Key.Key_0
                if number == 0:
                    if tile.selected is not None:
                        self.profile_chosen.emit(tile.key, None)
                else:
                    # Цифра — номер значка на плитке, как их видно глазом,
                    # а не номер профиля в каталоге: после сдвига без дыр
                    # это уже не одно и то же.
                    placed = self._placed_choices(tile, self._rects[self._cursor])
                    if number <= len(placed):
                        self._choose(self._cursor, placed[number - 1][0])
                event.accept()
                return
        steps = {
            Qt.Key.Key_Right: 1,
            Qt.Key.Key_Left: -1,
            Qt.Key.Key_Down: self._columns,
            Qt.Key.Key_Up: -self._columns,
        }
        if key in steps and clickable:
            position = clickable.index(self._cursor) if self._cursor in clickable else 0
            position = min(max(position + steps[key], 0), len(clickable) - 1)
            self._set_cursor(clickable[position])
            event.accept()
            return
        if key in (Qt.Key.Key_Home, Qt.Key.Key_End) and clickable:
            self._set_cursor(clickable[0] if key == Qt.Key.Key_Home else clickable[-1])
            event.accept()
            return
        super().keyPressEvent(event)

    def _set_hover(self, index: int, slot: int = -1, probe: bool = False) -> None:
        if index == self._hover and slot == self._hover_choice and probe == self._hover_probe:
            return
        entered_probe = probe and not (self._hover_probe and index == self._hover)
        old, self._hover, self._hover_choice, self._hover_probe = self._hover, index, slot, probe
        if entered_probe and are_live_animations_enabled():
            # Курсор вошёл на кнопку проверки: по ней проходит блик.
            self._probe_sheen = (self._key_at(index), self._now())
            self._sync_frames()
        for value in {old, index}:
            if 0 <= value < len(self._rects):
                self.update(self._rects[value])

    def _set_cursor(self, index: int, *, ensure_visible: bool = True) -> None:
        if index == self._cursor:
            return
        old, self._cursor = self._cursor, index
        for value in (old, index):
            if 0 <= value < len(self._rects):
                self.update(self._rects[value])
        if 0 <= index < len(self._tiles):
            tile = self._tiles[index]
            set_control_accessibility(self, name=self.accessibleName() or "Сервисы hosts", description=tile.accessible_text or tile.title)
            if ensure_visible:
                self._ensure_visible(index)

    def _ensure_visible(self, index: int) -> None:
        """Прокручивает список к плитке под клавиатурным курсором."""
        rect = self._rects[index]
        parent = self.parentWidget()
        while parent is not None and not hasattr(parent, "ensureVisible"):
            parent = parent.parentWidget()
        if parent is None or not hasattr(parent, "widget") or parent.widget() is None:
            return
        center = self.mapTo(parent.widget(), rect.center())
        parent.ensureVisible(center.x(), center.y(), 0, rect.height() // 2 + self.GAP)


__all__ = ["HostsChoice", "HostsTile", "HostsTilesGrid", "split_service_title", "wrap_lines"]


def _ease_out_back(value: float) -> float:
    """0..1 с лёгким перелётом в конце: отметка «выскакивает» и садится на место."""
    overshoot = 1.70158
    shifted = value - 1.0
    return 1.0 + (overshoot + 1.0) * shifted**3 + overshoot * shifted**2


def _spark_path(center: QPointF, size: float) -> QPainterPath:
    """Четырёхлучевая звёздочка: лучи по осям, между ними — вогнуто."""
    waist = size * 0.28
    path = QPainterPath()
    path.moveTo(center.x(), center.y() - size)
    for dx, dy in (
        (waist, -waist), (size, 0.0), (waist, waist), (0.0, size),
        (-waist, waist), (-size, 0.0), (-waist, -waist),
    ):
        path.lineTo(center.x() + dx, center.y() + dy)
    path.closeSubpath()
    return path


def _split_long_word(word: str, metrics: QFontMetrics, width: int) -> list[str]:
    """Слово шире строки: режем после «/» (загрузки/картинки), иначе по буквам."""
    pieces: list[str] = []
    current = ""
    parts = [part + "/" for part in word.split("/")[:-1]] + [word.split("/")[-1]]
    for part in (part for part in parts if part):
        if metrics.horizontalAdvance(current + part) <= width:
            current += part
            continue
        if current:
            pieces.append(current)
            current = ""
        for char in part:
            if current and metrics.horizontalAdvance(current + char) > width:
                pieces.append(current)
                current = ""
            current += char
    if current:
        pieces.append(current)
    return pieces


def wrap_lines(text: str, metrics: QFontMetrics, width: int, first_width: int | None = None) -> list[str]:
    """Переносит текст по словам, весь текст виден.

    first_width — ширина первой строки, если она короче остальных (справа
    от первой строки стоит тумблер).
    """
    width = max(8, int(width))
    lines: list[str] = []
    current = ""

    def limit() -> int:
        return max(8, int(first_width)) if first_width is not None and not lines else width

    # (кусок, приклеен ли к предыдущему без пробела): куски разрезанного длинного слова.
    words: list[tuple[str, bool]] = []
    for word in str(text or "").split():
        pieces = _split_long_word(word, metrics, width) if metrics.horizontalAdvance(word) > width else [word]
        words.extend((piece, index > 0) for index, piece in enumerate(pieces))
    for word, glued in words:
        glue = "" if glued or not current else " "
        candidate = current + glue + word
        if current and metrics.horizontalAdvance(candidate) > limit():
            lines.append(current)
            current = word
        elif not current and metrics.horizontalAdvance(word) > limit():
            # Слово не лезет в укороченную первую строку — начнём со следующей.
            lines.append("")
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines


def split_service_title(name: str) -> tuple[str, str]:
    """«YouTube (иногда может не работать…)» → («YouTube», «Иногда может не работать…»).

    Пояснение в скобках стоит в каталоге со строчной: в одну строку с
    названием это продолжение фразы. На плитке оно уезжает на отдельную
    строку и становится самостоятельной подписью — со строчной там оно
    выглядело оборванным. Заглавную ставим здесь, а не в каталоге: тот
    приходит из zapret и при слиянии вернул бы строчную.
    """
    text = str(name or "").strip()
    if text.endswith(")") and " (" in text:
        head, _, tail = text.partition(" (")
        note = tail[:-1].strip()
        if head.strip():
            return head.strip(), note[:1].upper() + note[1:]
    return text, ""
