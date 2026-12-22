# -*- coding: utf-8 -*-
"""Главный экран: сетка настраиваемых плиток поверх подсистем Gammadrilon.

Экран — витрина приложения: десять плиток показывают то, что чаще всего нужно
увидеть сразу (загрузка, лимиты, питание, DNS, обход DPI), и по клику уводят в
полную вкладку. Своей логики у плитки нет: цифры берутся из общего снимка
`gd_metrics`, действия — у существующих экранов (`host._ensure_page(...)`).

Раскладку хранит `gd_dashboard` (строки по 12 колонок, высоты S/M/L); здесь
только отрисовка, режим «Правка» и запись изменений на диск.
"""
from __future__ import annotations

import copy
from typing import Any

from PyQt5.QtCore import QPoint, Qt, QTimer, pyqtSignal, pyqtSlot
from PyQt5.QtGui import QKeySequence
from PyQt5.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

import gd_cs2
import gd_dashboard as model
import gd_i18n as i18n
import gd_metrics
import gd_presets
import gd_theme as th
from gd_gamma_ui import gamma_action

#: куда ведёт плитка: полный экран подсистемы
TAB_FOR = {
    "w.cpu": "tab.cpu",
    "w.gpu": "tab.gpu",
    "w.ram": "tab.utils",
    "w.power": "tab.cpu",
    "w.gpu_limit": "tab.gpu",
    "w.cs2": "tab.cs2",
    "w.gamma": "tab.gamma",
    "w.dns": "tab.dns",
    "w.zapret": "tab.zapret",
    "w.rules": "tab.rules",
    "w.journal": "tab.utils",
}

TILE_CLASSES: dict[str, type] = {}


def _dash() -> str:
    """Прочерк для «данных нет» — один на весь экран."""
    return "—"


def _repolish(widget: QWidget) -> None:
    """Перечитать QSS после смены свойства (иначе [edit="true"] не применится)."""
    widget.style().unpolish(widget)
    widget.style().polish(widget)


def _chips(
    items: list[tuple[str, str, bool]],
    on_pick,
) -> tuple[QHBoxLayout, dict[str, QPushButton]]:
    """Ряд сегментов-кнопок: (ключ, подпись, выбрана) → (layout, кнопки)."""
    row = QHBoxLayout()
    row.setSpacing(th.SPACE_XS)
    row.setContentsMargins(0, 0, 0, 0)
    buttons: dict[str, QPushButton] = {}
    for key, label, checked in items:
        button = QPushButton(label)
        button.setObjectName("Segment")
        button.setCheckable(True)
        button.setChecked(checked)
        button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        button.clicked.connect(lambda _=False, k=key: on_pick(k))
        row.addWidget(button, 1)
        buttons[key] = button
    return row, buttons


def _select_only(buttons: dict[str, QPushButton], key: str) -> None:
    """Оставить выбранным один сегмент из ряда.

    Кнопки в `_chips` независимые: без этого клик по второму профилю оставлял
    подсвеченным первый, и на плитке «горели» сразу несколько пресетов.
    """
    for name, button in buttons.items():
        button.setChecked(name == key)


class RowWidget(QWidget):
    """Строка сетки: раскладывает плитки по 12 колонкам вручную.

    `QHBoxLayout` тянет плитки пропорционально stretch, но учитывает их
    minimumSizeHint: плитка с кнопкой внутри оказывается шире соседки с тем же
    весом, и сетка перестаёт быть сеткой. Ручная раскладка держит колонки честно.
    """

    def __init__(self, items, height: int, parent=None):
        super().__init__(parent)
        self.setObjectName("Root")
        self.items: list[list] = [[tile, int(cols)] for tile, cols in items]
        # S/M/L задаёт желаемую высоту. Ручная сетка должна сама оставить место
        # под заголовок, отступы и кнопки с учётом текущего стиля Qt.
        floor = int(height)
        for tile, _cols in self.items:
            tile.setParent(self)
            tile.show()
            floor = max(floor, tile.sizeHint().height())
        self._base_height = floor
        self.setFixedHeight(floor)

    def set_widths(self, widths: list[int]) -> None:
        """Обновить ширины колонок без пересборки строки."""
        for index, width in enumerate(widths):
            if index < len(self.items):
                self.items[index][1] = int(width)
        self._layout_tiles()

    def resizeEvent(self, event):  # noqa: N802 — имя из Qt
        super().resizeEvent(event)
        self._layout_tiles()

    def _layout_tiles(self) -> None:
        if not self.items:
            return
        gap = th.PAGE_SPACING
        count = len(self.items)
        usable = max(self.width() - gap * (count - 1), 0)
        total = sum(max(int(cols), 1) for _tile, cols in self.items) or 1
        widths = [int(round(usable * max(int(cols), 1) / total)) for _tile, cols in self.items]
        widths[-1] += usable - sum(widths)      # остаток округления — последней
        x = 0
        for (tile, _cols), width in zip(self.items, widths):
            width = max(width, 1)
            self._fit_height(tile, width)
            tile.setGeometry(x, 0, width, self.height())
            x += width + gap

    def _fit_height(self, tile: Tile, width: int) -> None:
        """Поднять строку, если на этой ширине текст плитки перенёсся.

        `sizeHint` при сборке считает ширину «по умолчанию», а узкое окно ломает
        строки иначе. `heightForWidth` даёт нужную высоту под фактическую ширину;
        пол строки (S/M/L и минимум каталога) остаётся нижней границей.
        """
        need = self._base_height
        h = tile.heightForWidth(width) if tile.hasHeightForWidth() else -1
        if h > 0:
            need = max(need, int(h))
        if need != self.height():
            self.setFixedHeight(need)


class ClickableLabel(QPushButton):
    """Заголовок плитки: клик открывает полный раздел."""

    def __init__(self, text):
        super().__init__(text)
        self.setFlat(True)
        self.setAccessibleName(text)


class NoWheelCombo(QComboBox):
    """Список, который не листается колесом мыши.

    На плитке «Обход DPI» колесо над списком стратегий молча меняло стратегию:
    человек листал страницу, а получал другое значение. Событие не принимаем —
    оно уходит родителю, и страница прокручивается как обычно.
    """

    def wheelEvent(self, event):  # noqa: N802 — имя из Qt
        event.ignore()


class ProfileSelector(QWidget):
    """В узкой плитке те же идентификаторы доступны списком, без обрезанных кнопок."""

    def __init__(self, items, on_pick, title):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self._pick = on_pick
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.strip = QWidget()
        row, self.chips = _chips(items, on_pick)
        self.strip.setLayout(row)
        layout.addWidget(self.strip)
        self.combo = NoWheelCombo()
        self.combo.setAccessibleName(title)
        self.combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.combo.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.combo.addItem(title, None)
        for key, name, _ in items:
            self.combo.addItem(name, key)
            self.chips[key].toggled.connect(self._sync)
        self.combo.activated[int].connect(self._activate)
        layout.addWidget(self.combo)
        self.combo.hide()

    def _activate(self, index):
        key = self.combo.itemData(index)
        self._sync()
        if key is not None:
            self._pick(key)

    def _sync(self):
        selected = next((k for k, button in self.chips.items() if button.isChecked()), None)
        self.combo.setCurrentIndex(max(0, self.combo.findData(selected)))

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        count = len(self.chips)
        need = max((b.sizeHint().width() for b in self.chips.values()), default=0)
        compact = self.width() < need * count + th.SPACE_XS * (count - 1)
        self.strip.setVisible(not compact)
        self.combo.setVisible(compact)


class ClickableText(QLabel):
    """Подсказка-ссылка: переносится по словам, но работает и с клавиатуры.

    Заголовок плитки делает то же самое кнопкой (`ClickableLabel`), а здесь нужен
    многострочный текст — `QPushButton` перенос строк не умеет.
    """

    clicked = pyqtSignal()

    def __init__(self, text: str = ""):
        super().__init__(text)
        self.setWordWrap(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)

    def mouseReleaseEvent(self, event):  # noqa: N802 — имя из Qt
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):  # noqa: N802 — имя из Qt
        if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.clicked.emit()
            return
        super().keyPressEvent(event)


class ResizeHandle(QFrame):
    """Ручка у правого края плитки: тянет ширину, соседи отдают колонки."""

    def __init__(self, tile: "Tile"):
        super().__init__(tile)
        self.tile = tile
        self.setObjectName("TileResize")
        self.setCursor(Qt.SizeHorCursor)
        self.setToolTip(i18n.t("home.resize_hint"))
        self._start_x: int | None = None

    def mousePressEvent(self, event):  # noqa: N802 — имя из Qt
        if event.button() == Qt.LeftButton:
            self._start_x = event.globalPos().x()
            self.tile.board.begin_resize(self.tile)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):  # noqa: N802 — имя из Qt
        if self._start_x is not None and event.buttons() & Qt.LeftButton:
            self.tile.board.resize_preview(self.tile, event.globalPos().x() - self._start_x)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802 — имя из Qt
        if self._start_x is not None:
            self._start_x = None
            self.tile.board.end_resize()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class Tile(QFrame):
    """Плитка главного экрана: заголовок, значение, при нужде — управление."""

    #: имя класса в каталоге (заполняется декоратором ниже)
    tile_id = ""

    def __init__(self, tile_id: str, board: "DashboardWidget"):
        super().__init__(board)
        self.tile_id = tile_id
        self.board = board
        self.host = board.host
        self._editing = False
        self._press: QPoint | None = None

        self.setObjectName("Card")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(th.SPACE_M, th.SPACE_M, th.SPACE_M, th.SPACE_M)
        outer.setSpacing(th.SPACE_XS)

        head = QHBoxLayout()
        head.setSpacing(th.SPACE_S)
        head.setContentsMargins(0, 0, 0, 0)
        self.title = ClickableLabel(i18n.t(tile_id))
        self.title.setObjectName("CardLabel")
        self.title.setCursor(Qt.PointingHandCursor)
        self.title.clicked.connect(self._activate)
        self.state = QLabel("")
        self.state.setObjectName("Hint")
        head.addWidget(self.title)
        head.addStretch(1)
        head.addWidget(self.state)
        outer.addLayout(head)

        self.body = QVBoxLayout()
        self.body.setSpacing(th.SPACE_XS)
        self.body.setContentsMargins(0, 0, 0, 0)
        outer.addLayout(self.body, 1)

        self.build()

        self.handle = ResizeHandle(self)
        self.handle.setFixedWidth(10)
        self.handle.hide()
        self.resize_badge = QLabel("", self)
        self.resize_badge.setObjectName("ResizeBadge")
        self.resize_badge.hide()

    # -- каркас ------------------------------------------------------------
    def build(self) -> None:
        """Содержимое плитки — у каждого виджета своё."""

    def update_metrics(self, snap: dict[str, Any]) -> None:
        """Живые данные из общего снимка метрик (раз в секунду)."""

    def refresh_slow(self) -> None:
        """Медленный источник: служба, файлы правил, журнал (раз в 5 секунд)."""

    # -- режим правки ------------------------------------------------------
    def set_edit(self, editing: bool) -> None:
        self._editing = editing
        self.setProperty("edit", "true" if editing else "false")
        _repolish(self)
        for button in self.findChildren(QPushButton):
            button.setEnabled(not editing)
        self.handle.setVisible(editing)
        if not editing:
            self.resize_badge.hide()
        if hasattr(self, "selector"):
            self.selector.combo.setEnabled(not editing)
        self.setCursor(Qt.OpenHandCursor if editing else Qt.ArrowCursor)

    def show_resize_width(self, columns: int | None) -> None:
        """Показать на плитке число колонок во время перетаскивания ручки."""
        if columns is None:
            self.resize_badge.hide()
            return
        self.resize_badge.setText(i18n.t("home.width_cols", v0=int(columns)))
        self.resize_badge.adjustSize()
        self._place_resize_badge()
        self.resize_badge.show()
        self.resize_badge.raise_()

    def _place_resize_badge(self) -> None:
        if not self.resize_badge.text():
            return
        self.resize_badge.move(
            max(self.width() - self.resize_badge.width() - 18, 8),
            max(self.height() - self.resize_badge.height() - 16, 8),
        )

    def resizeEvent(self, event):  # noqa: N802 — имя из Qt
        super().resizeEvent(event)
        width = max(self.handle.width(), 10)
        self.handle.setGeometry(self.width() - width - 2, 6, width,
                                max(self.height() - 12, 10))
        self._place_resize_badge()

    def mousePressEvent(self, event):  # noqa: N802 — имя из Qt
        if self._editing and event.button() == Qt.LeftButton:
            self._press = event.pos()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):  # noqa: N802 — имя из Qt
        if self._editing and self._press is not None and event.buttons() & Qt.LeftButton:
            if (event.pos() - self._press).manhattanLength() > 6:
                self.board.drag_move(self, event.globalPos())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802 — имя из Qt
        if self._editing and self._press is not None:
            self._press = None
            self.board.drag_drop()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    # -- действия ----------------------------------------------------------
    def _activate(self) -> None:
        if self._editing:
            return
        key = TAB_FOR.get(self.tile_id)
        if key:
            self.board.open_tab(key)

    def _menu(self, pos: QPoint) -> None:
        menu = QMenu(self)
        key = TAB_FOR.get(self.tile_id)
        if key and not self._editing:
            menu.addAction(i18n.t("home.open"), lambda: self.board.open_tab(key))
        row_index = self.board.row_of(self.tile_id)
        if row_index is not None:
            height_menu = menu.addMenu(i18n.t("home.height"))
            current = self.board.row_height(row_index)
            for code in ("S", "M", "L"):
                action = height_menu.addAction(i18n.t(f"home.h_{code}"))
                action.setCheckable(True)
                action.setChecked(current == code)
                action.triggered.connect(
                    lambda _=False, r=row_index, c=code: self.board.set_row_height(r, c)
                )
        menu.addSeparator()
        menu.addAction(i18n.t("home.remove"), lambda: self.board.remove_tile(self.tile_id))
        menu.exec_(self.mapToGlobal(pos))


def _tile(tile_id: str):
    """Регистрация класса плитки в каталоге отрисовки."""

    def wrap(cls):
        TILE_CLASSES[tile_id] = cls
        cls.tile_id = tile_id
        return cls

    return wrap


@_tile("w.cpu")
class CpuTile(Tile):
    """Загрузка и частота процессора."""

    def build(self) -> None:
        self.value = QLabel(_dash())
        self.value.setObjectName("Value")
        self.line = QLabel(i18n.t("w.cpu.hint"))
        self.line.setWordWrap(True)
        self.line.setObjectName("Hint")
        self.body.addWidget(self.value)
        self.body.addStretch(1)
        self.body.addWidget(self.line)

    def update_metrics(self, snap: dict[str, Any]) -> None:
        cpu = snap.get("cpu") or {}
        load = cpu.get("load_pct")
        self.value.setText(i18n.t("{v0:.0f} %", v0=load) if load is not None else _dash())
        parts = []
        if cpu.get("mhz"):
            parts.append(i18n.t("{v0:.2f} ГГц", v0=cpu["mhz"] / 1000))
        if cpu.get("temp_c"):
            parts.append(i18n.t("w.gpu.temp", v0=cpu["temp_c"]))
        if cpu.get("vrm_c"):
            parts.append(i18n.t("w.vrm.temp", v0=cpu["vrm_c"]))
        # Держим число с единицей вместе даже при переносе строки с температурой VRM.
        self.line.setText(" · ".join(part.replace(" ", "\u00a0") for part in parts) or i18n.t("home.no_data"))


@_tile("w.gpu")
class GpuTile(Tile):
    """Загрузка, температура и лимит видеокарты."""

    def build(self) -> None:
        self.value = QLabel(_dash())
        self.value.setObjectName("Value")
        self.line = QLabel(i18n.t("w.gpu.hint"))
        self.line.setWordWrap(True)
        self.line.setObjectName("Hint")
        self.body.addWidget(self.value)
        self.body.addStretch(1)
        self.body.addWidget(self.line)

    def update_metrics(self, snap: dict[str, Any]) -> None:
        gpu = snap.get("gpu")
        if not gpu:
            self.value.setText(_dash())
            self.line.setText(i18n.t("home.no_data"))
            return
        util = gpu.get("util")
        self.value.setText(i18n.t("{v0:.0f} %", v0=util) if util is not None else _dash())
        parts = []
        if gpu.get("temp") is not None:
            parts.append(i18n.t("w.gpu.temp", v0=gpu["temp"]))
        if gpu.get("pl") is not None:
            parts.append(i18n.t("w.gpu.limit", v0=gpu["pl"]))
        self.line.setText(" · ".join(parts) or i18n.t("home.no_data"))


@_tile("w.ram")
class RamTile(Tile):
    """Занятая память и переход к очистке."""

    def build(self) -> None:
        self.value = QLabel(_dash())
        self.value.setObjectName("Value")
        self.line = QLabel(i18n.t("w.ram.hint"))
        self.line.setObjectName("Hint")
        self.body.addWidget(self.value)
        self.body.addStretch(1)
        self.body.addWidget(self.line)
        self.clean = QPushButton(i18n.t("w.ram.clean"))
        self.clean.setObjectName("SmallButton")
        self.clean.clicked.connect(lambda: self.board.open_tab("tab.utils"))
        self.body.addWidget(self.clean, 0, Qt.AlignRight)

    def update_metrics(self, snap: dict[str, Any]) -> None:
        percent = snap.get("ram")
        if percent is None:
            self.value.setText(_dash())
            self.line.setText(i18n.t("home.no_data"))
            return
        self.value.setText(i18n.t("{v0:.0f} %", v0=percent))
        try:
            import psutil

            mem = psutil.virtual_memory()
            self.line.setText(
                i18n.t("w.ram.used", v0=mem.used / 1024**3, v1=mem.total / 1024**3)
            )
        except Exception:  # noqa: BLE001 — без psutil показываем только процент
            self.line.setText(i18n.t("w.ram.hint"))


@_tile("w.power")
class PowerTile(Tile):
    """Профиль питания CPU: ЭКО / НОРМА / БУСТ."""

    PROFILES = (("eco", "ЭКО"), ("normal", "НОРМА"), ("boost", "БУСТ"))

    def build(self) -> None:
        self._confirmed = ""
        self._reading = False
        self._stale = False
        self.value = QLabel(i18n.t("w.power.none"))
        self.value.setObjectName("Value")
        self.body.addWidget(self.value)
        self.body.addStretch(1)
        self.selector = ProfileSelector(
            [(pid, i18n.t(name), False) for pid, name in self.PROFILES], self._pick, i18n.t("Профиль CPU"))
        self.chips = self.selector.chips
        self.body.addWidget(self.selector)

    def _pick(self, profile: str) -> None:
        # Выбор — не результат: до повторного чтения остаётся подтверждённая кнопка.
        _select_only(self.chips, self._confirmed)
        page = self.board.ensure_page("tab.cpu")
        if page is not None:
            page.apply_profile(profile, source=i18n.t("Главный экран"))

    def refresh_slow(self) -> None:
        import gd_bg
        import gd_power

        if self._reading:
            return
        self._reading = True
        self._stale = False
        # Не привязываем поток к плитке: при смене языка Qt удаляет старую сетку.
        if gd_bg.submit(gd_power.state_snapshot, self._read_done) is None:
            self._reading = False

    def _read_done(self, snap) -> None:
        self._reading = False
        if not self._stale:
            self.show_snapshot(snap)

    def show_snapshot(self, snap) -> None:
        self._stale = True  # ответ начатого до записи опроса уже устарел
        self._confirmed = (snap.get("profile") or "") if isinstance(snap, dict) else ""
        _select_only(self.chips, self._confirmed)
        if self._confirmed:
            self.value.setText(i18n.t(self._confirmed.upper()))
            self.state.setText(i18n.t("w.power.hint"))
        else:
            self.value.setText(i18n.t("w.power.none") if isinstance(snap, dict) else _dash())
            self.state.setText("")


@_tile("w.gpu_limit")
class GpuLimitTile(Tile):
    """Лимит мощности GPU и быстрые профили."""

    PROFILES = (("quiet", "Тихий"), ("default", "Дефолт"), ("game", "Игровой"), ("max", "Макс"))

    _confirmed = ""
    _pending: str | None = None
    _has_failure = False
    _page = None

    def build(self) -> None:
        self._confirmed = ""
        self._pending = None
        self._has_failure = False
        self._page = None
        self.value = QLabel(_dash())
        self.value.setObjectName("Value")
        self.line = QLabel(i18n.t("w.gpu_limit.hint"))
        self.line.setObjectName("Hint")
        self.body.addWidget(self.value)
        self.body.addWidget(self.line)
        self.body.addStretch(1)
        self.selector = ProfileSelector(
            [(name, i18n.t(label), False) for name, label in self.PROFILES], self._pick, i18n.t("Лимит GPU"))
        self.chips = self.selector.chips
        self.body.addWidget(self.selector)

    def _pick(self, profile: str) -> None:
        # профиль один: подсвечиваем выбранный и снимаем остальные
        self._has_failure = False
        self.line.setToolTip("")
        previous_pending = self._pending
        self._pending = profile
        _select_only(self.chips, profile)
        page = self.board.ensure_page("tab.gpu")
        self._page = page
        applied = False
        if page is not None:
            if not getattr(self, "_subscribed", False):
                # страница сообщает итог применения: «задача запущена» ≠ «применилось»
                page.profile_result.connect(self._on_result)
                self._subscribed = True
            applied = page.apply_profile(profile, source=i18n.t("Главный экран")) is not False
        if not applied:
            # применить не удалось (нет страницы, занят драйвер, нет данных) —
            # кнопка не должна гореть, будто профиль включён. Если первый запрос
            # ещё в работе, возвращаем подсветку к нему, а не гасим всё.
            if self._pending == profile:
                self._pending = previous_pending
            _select_only(self.chips, self._pending or self._confirmed or "")
            self._show_failure(page)

    def _show_failure(self, page) -> None:
        """Показать реальную причину отказа из страницы GPU (или общей заглушкой)."""
        failure = None
        getter = getattr(page, "profile_failure", None) if page is not None else None
        if callable(getter):
            try:
                failure = getter()
            except Exception:  # noqa: BLE001 — подсказка не должна ломать клик
                failure = None
        if isinstance(failure, dict) and failure.get("reason"):
            reason = str(failure["reason"])
            self.line.setText(i18n.t("Профиль не применён: {v0}", v0=reason))
            detail = str(failure.get("detail") or "")
            self.line.setToolTip(detail)
        else:
            self.line.setText(i18n.t("Профиль не применён: видеокарта не ответила."))
            self.line.setToolTip("")
        self._has_failure = True

    def _on_result(self, name: str, ok: bool) -> None:
        """Итог применения профиля со страницы GPU."""
        if self._pending == name:
            self._pending = None
        if ok:
            self._confirmed = name
            self._has_failure = False
            self.line.setToolTip("")
            self.line.setText(i18n.t("w.gpu_limit.hint"))
        else:
            self._show_failure(getattr(self, "_page", None))
        # результат пришёл — подсветка показывает подтверждённый профиль,
        # даже если второй клик был отклонён, пока первый запрос был в работе
        _select_only(self.chips, self._pending or self._confirmed or "")

    def update_metrics(self, snap: dict[str, Any]) -> None:
        gpu = snap.get("gpu")
        limit = (gpu or {}).get("pl")
        page = getattr(self.host, "_gpu_page", None)
        if page is not None and not self._pending:
            self._confirmed = page.current_profile() or ""
            _select_only(self.chips, self._confirmed if limit is not None else "")
        self.value.setText(
            i18n.t("{v0:.0f} Вт", v0=limit) if limit is not None else i18n.t("home.no_data")
        )
        if getattr(self, "_has_failure", False):
            return              # причина отказа держится до следующего клика/успеха
        if gpu and gpu.get("temp") is not None:
            self.line.setText(i18n.t("w.gpu.temp", v0=gpu["temp"]))
        else:
            self.line.setText(i18n.t("w.gpu_limit.hint"))


@_tile("w.gamma")
class GammaTile(Tile):
    """Пресеты гаммы: один клик — и экран как надо."""

    def build(self) -> None:
        self.value = QLabel(_dash())
        self.value.setObjectName("Value")
        self.body.addWidget(self.value)
        # что применено вокруг гаммы: подсветка матрицы и частота. Раньше это
        # было видно только на вкладке — а после автопрофиля хочется проверить
        # с главного экрана, что именно включилось
        self.line = QLabel("")
        self.line.setObjectName("Hint")
        self.line.setWordWrap(True)
        self.body.addWidget(self.line)
        self.body.addStretch(1)
        presets = self._presets()
        items = []
        for preset in presets:
            key = preset["id"]
            items.append((key, str(preset.get("name") or "?"), False))
        if items:
            self.selector = ProfileSelector(items, self._pick, i18n.t("Пресет"))
            self.chips = self.selector.chips
            self.body.addWidget(self.selector)
        else:
            self.chips = {}

    def _presets(self) -> list[dict]:
        host = self.host
        config = getattr(host, "config", None) or {}
        presets = config.get("presets") or []
        return [p for p in presets if isinstance(p, dict)]

    def _pick(self, key: str) -> None:
        index = gd_presets.resolve(self._presets(), {"preset_id": key})
        host = self.host
        if index < 0 or host is None:
            return
        self._sync_checked(-1)
        gamma_action(host, i18n.t("Главный экран"), host.apply_preset_by_index, index)

    def _sync_checked(self, current: int) -> None:
        presets = self._presets()
        selected = presets[current].get("id") if 0 <= current < len(presets) else None
        for key, button in self.chips.items():
            button.setChecked(key == selected)

    def update_metrics(self, snap: dict[str, Any]) -> None:
        host = self.host
        config = getattr(host, "config", None) or {}
        values = getattr(host, "_gamma_applied_values", None)
        ok = getattr(host, "_gamma_applied_ok", False)
        bypass = getattr(host, "_gamma_bypassed", False)
        index = -1
        if bypass and ok:
            self.value.setText(i18n.t("Без коррекции цвета"))
        elif ok and values:
            self.value.setText(i18n.t("Гамма {v0:.2f} · Яркость {v1:.2f}", v0=values[2], v1=values[0]))
            index = getattr(host, "current_preset_index", -1)
            presets = config.get("presets", [])
            if 0 <= index < len(presets):
                preset = presets[index]
                if any(abs(preset.get(key, 0) - value) > 0.001 for key, value in
                       zip(("brightness", "contrast", "gamma", "temperature", "shadow"), values)):
                    index = -1
        else:
            self.value.setText(i18n.t("Не подтверждено"))
        self._sync_checked(index)
        self.line.setText(self._applied_line(host, config, index))

    @staticmethod
    def _applied_line(host, config: dict, index: int) -> str:
        """Короткая строка «что сейчас применено»: пресет, подсветка, частота."""
        parts: list[str] = []
        presets = config.get("presets") or []
        if 0 <= index < len(presets):
            name = str((presets[index] or {}).get("name") or "").strip()
            if name:
                parts.append(name)
        try:
            if getattr(host, "_ddc_monitor", None) is not None:
                level = host._ddc_last_ok if hasattr(host, "_ddc_last_ok") else host.ddc_slider.value()
                if level is not None:
                    parts.append(i18n.t("подсветка {v0}%", v0=level))
        except Exception:  # noqa: BLE001 — плитка не должна падать из-за DDC
            pass
        try:
            import gd_hz

            rate = gd_hz.refresh_rate()
            if rate:
                parts.append(i18n.t("{v0} Гц", v0=rate))
        except Exception:  # noqa: BLE001
            pass
        return " · ".join(parts)


@_tile("w.cs2")
class Cs2Tile(Tile):
    """Рычаг «Оптимизация CS2» прямо с главного экрана: включить и выключить.

    Своей правки у плитки нет: тумблер дёргает экран вкладки (`toggle()`), он
    один знает про бэкап и сохранение настроек. Чтение — `gd_cs2.snapshot()`:
    реестр отвечает мгновенно, фоновый поток здесь не нужен.
    """

    def build(self) -> None:
        self._missing_power = False
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(th.SPACE_S)
        self.value = QLabel(_dash())
        self.value.setObjectName("Value")
        head.addWidget(self.value, 1)
        self.btn = QPushButton(i18n.t("Включить"))
        self.btn.setObjectName("Segment")
        self.btn.clicked.connect(self._toggle)
        head.addWidget(self.btn)
        self.body.addLayout(head)

        self.line = QLabel(i18n.t("w.cs2.hint"))
        self.line.setObjectName("Hint")
        self.line.setWordWrap(True)
        self.body.addWidget(self.line)

    def _toggle(self) -> None:
        if self._missing_power:
            self.board.open_tab("tab.cs2")
            return
        page = self.board.ensure_page("tab.cs2")
        if page is None:
            return
        page.toggle()
        QTimer.singleShot(300, self.refresh_slow)

    def refresh_slow(self) -> None:
        snap = gd_cs2.snapshot()
        items = snap.get("items") or {}
        total = len(items)
        count = sum(1 for value in items.values() if value)
        managed_on, managed_total = gd_cs2.managed_counts(snap)
        # откат возможен только при сохранённой резервной копии — страница живёт
        # по этому же признаку, плитка не должна обещать недоступное действие
        can_revert = bool(snap.get("can_revert"))
        self._missing_power = bool(snap.get("missing_power"))
        on = can_revert and managed_total and managed_on == managed_total
        if self._missing_power:
            self.value.setText(i18n.t("ОТКАТ"))
        elif on:
            self.value.setText(i18n.t("ВКЛ"))
        elif can_revert and managed_on:
            self.value.setText(i18n.t("ЧАСТИЧНО"))
        elif can_revert:
            self.value.setText(i18n.t("ОТКАТ"))
        else:
            self.value.setText(i18n.t("ВЫКЛ"))
        self.btn.setText(i18n.t("Открыть") if self._missing_power else
                         i18n.t("Выключить") if can_revert else i18n.t("Включить"))
        self.line.setText(i18n.t("w.cs2.count", v0=count, v1=total))
        self.state.setText(i18n.t("w.cs2.hint") if on else "")


@_tile("w.dns")
class DnsTile(Tile):
    """Текущий резолвер, замер и переход на вкладку DNS."""

    def build(self) -> None:
        self.value = QLabel(_dash())
        self.value.setObjectName("Value")
        self.line = QLabel(i18n.t("w.dns.hint"))
        self.line.setObjectName("Hint")
        self.body.addWidget(self.value)
        self.body.addStretch(1)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(th.SPACE_XS)
        row.addWidget(self.line, 1)
        self.probe = QPushButton(i18n.t("w.dns.measure"))
        self.probe.setObjectName("SmallButton")
        self.probe.clicked.connect(self._measure)
        row.addWidget(self.probe)
        self.body.addLayout(row)

    def _measure(self) -> None:
        gd_metrics.request_dns()

    def update_metrics(self, snap: dict[str, Any]) -> None:
        dns = snap.get("dns")
        if not dns:
            self.value.setText(i18n.t("w.dns.none"))
            return
        servers = dns.get("servers") or []
        if isinstance(servers, str):
            servers = [servers]
        self.value.setText(", ".join(str(s) for s in servers) or _dash())
        mode = dns.get("mode")
        age = gd_metrics.dns_age()
        parts = [str(mode)] if mode else []
        if age is not None:
            parts.append(i18n.t("{v0:.0f} с", v0=age))
        self.line.setText(" · ".join(parts) or i18n.t("w.dns.hint"))


@_tile("w.zapret")
class ZapretTile(Tile):
    """Обход DPI с управлением: тумблер, стратегия, GameFilter и IPSet.

    Своей логики у плитки нет: действия уходят в экран «Обход DPI»
    (:meth:`ZapretWidget.quick_start` и родня) — он держит хелпер, переосвоение и
    перезапуск winws. Чтение — `gd_zapret.snapshot()` в фоне: на GUI-потоке он
    подвесил бы весь главный экран.
    """

    def build(self) -> None:
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(th.SPACE_S)
        self.value = QLabel(_dash())
        self.value.setObjectName("Value")
        head.addWidget(self.value, 1)
        self.btn_toggle = QPushButton(i18n.t("Включить"))
        self.btn_toggle.setObjectName("Segment")
        self.btn_toggle.clicked.connect(self._toggle)
        head.addWidget(self.btn_toggle)
        self.body.addLayout(head)

        self.line = QLabel(i18n.t("w.zapret.hint"))
        self.line.setObjectName("Hint")
        self.body.addWidget(self.line)

        self.combo = NoWheelCombo()
        self.combo.setToolTip(i18n.t("Стратегия обхода: список general*.bat из папки zapret"))
        # activated, а не currentIndexChanged: программная подстановка текущего
        # значения не должна выглядеть как выбор человека
        self.combo.activated[int].connect(self._pick_strategy)
        self.body.addWidget(self.combo)

        row, self.chips = _chips(
            [("ipset", "IPSet", False), ("tcp", "TCP", False), ("udp", "UDP", False)],
            self._filter_pick,
        )
        self.chips["tcp"].setToolTip(i18n.t("GameFilter TCP: порты игр из general*.bat"))
        self.chips["udp"].setToolTip(i18n.t("GameFilter UDP: порты игр из general*.bat"))
        self.chips["ipset"].setToolTip(i18n.t("IPSet: список адресов lists\\ipset-all.txt"))
        self.body.addLayout(row)

        self._state: dict[str, Any] = {}
        self._worker = None
        self._loading = False
        self._combo_ids: list[str] = []

    # -- данные -------------------------------------------------------------
    def _path(self) -> str:
        """Папка zapret из настроек приложения (та же, что у вкладки)."""
        host = getattr(self.board, "host", None)
        try:
            settings = (getattr(host, "config", {}) or {}).get("settings") or {}
            return str(settings.get("zapret_path") or "")
        except Exception:  # noqa: BLE001 — у тестового хоста конфига может не быть
            return ""

    def refresh_slow(self) -> None:
        import gd_bg
        import gd_zapret

        if gd_bg.is_running(self._worker):
            return
        path = self._path()
        # При перестройке строк плитка удаляется, а снимок ещё может выполняться.
        # gd_bg удерживает поток до завершения, Qt отключает слот удалённой плитки.
        self._worker = gd_bg.submit(lambda: gd_zapret.snapshot(path), self._state_done)

    @pyqtSlot(object)
    def _state_done(self, snap) -> None:
        if not isinstance(snap, dict):
            return
        self._state = snap
        self._render_state()

    def _running(self) -> bool:
        snap = self._state or {}
        return bool(snap.get("ours")) or snap.get("service_zapret") == "RUNNING"

    def _render_state(self) -> None:
        import gd_zapret

        snap = self._state or {}
        active = gd_zapret.active_state(snap)
        running = bool(active.get("running"))
        source = active.get("source")
        if source == "service":
            self.value.setText(i18n.t("w.zapret.service_on"))
        elif source == "process":
            self.value.setText(i18n.t("w.zapret.process_on"))
        elif source == "foreign":
            self.value.setText(i18n.t("w.zapret.foreign_on"))
        else:
            self.value.setText(i18n.t("w.zapret.off"))
        self.btn_toggle.setText(i18n.t("Выключить") if running else i18n.t("Включить"))

        current = str(active.get("strategy") or "")
        strategies = snap.get("strategies") or []
        self._fill_combo(strategies, current)
        names = {str(st.get("id")): str(st.get("name")) for st in strategies}

        bits = []
        if running:
            if current:
                bits.append(i18n.t("w.zapret.active", v0=names.get(current, current)))
            else:
                bits.append(i18n.t("w.zapret.active_unknown"))
        ws = snap.get("youtube_ws") or {}
        if ws.get("supported") and ws.get("mode") and ws.get("mode") != "disabled":
            bits.append(f"YouTube WS {ws['mode']}")
        gf = str(snap.get("game_filter") or "off")
        if gf != "off":
            bits.append("GF " + gf.upper())
        ipset_on = str((snap.get("ipset") or {}).get("mode") or "") == "loaded"
        if ipset_on:
            bits.append("IPSet")
        access = snap.get("access")
        if isinstance(access, dict):
            total = int(access.get("total") or 0)
            passed = int(access.get("passed") or 0)
            if access.get("stale"):
                bits.append(i18n.t("w.zapret.access_stale", v0=passed, v1=total))
            elif passed == total and total > 0:
                bits.append(i18n.t("w.zapret.access_ok", v0=passed, v1=total))
            elif passed > 0:
                bits.append(i18n.t("w.zapret.access_partial", v0=passed, v1=total))
            else:
                bits.append(i18n.t("w.zapret.access_fail", v0=passed, v1=total))
            if (access.get("context") or {}).get("source") == "off":
                bits.append(i18n.t("w.zapret.access_direct"))
        else:
            bits.append(i18n.t("w.zapret.access_none"))
        if not strategies and not self._path():
            bits.append(i18n.t("w.zapret.no_path"))
        self.line.setText("  ·  ".join(bits) if bits else i18n.t("w.zapret.hint"))

        self.chips["tcp"].setChecked(gf in ("tcp", "all"))
        self.chips["udp"].setChecked(gf in ("udp", "all"))
        self.chips["ipset"].setChecked(ipset_on)

    def _fill_combo(self, strategies: list[dict], current: str) -> None:
        ids = [str(st.get("id")) for st in strategies]
        if ids != self._combo_ids:
            self._loading = True
            self.combo.clear()
            if strategies:
                self.combo.addItem(i18n.t("w.zapret.pick"), "")
            for st in strategies:
                self.combo.addItem(str(st.get("name")), str(st.get("id")))
            self._combo_ids = ids
            self._loading = False
        index = self.combo.findData(current) if current else 0
        if index < 0:
            index = 0 if strategies else -1
        if index != self.combo.currentIndex():
            # выбор программы не должен выглядеть как выбор человека
            self._loading = True
            self.combo.setCurrentIndex(index)
            self._loading = False

    # -- действия -----------------------------------------------------------
    def _page(self):
        return self.board.ensure_page("tab.zapret")

    def _toggle(self) -> None:
        page = self._page()
        if page is None:
            return
        snap = self._state or {}
        self.btn_toggle.setEnabled(False)
        if snap.get("service_zapret") == "RUNNING":
            # обход поднят службой — приложению он не принадлежит, гасим службу
            page.quick_service("stop")
        elif self._running():
            page.quick_stop()
        else:
            page.quick_start()
        QTimer.singleShot(2000, self._after_action)

    def _pick_strategy(self, index: int) -> None:
        if self._loading or index < 0:
            return
        strategy_id = self.combo.itemData(index)
        page = self._page()
        if page is None or not strategy_id:
            return
        page.quick_strategy(str(strategy_id))
        snap = self._state or {}
        if snap.get("service_zapret") == "RUNNING" and not snap.get("ours"):
            # обход держит служба: winws у неё свой, новая стратегия заработает
            # только после переустановки службы
            self.line.setText(i18n.t("служба: ставлю выбранную стратегию…"))
            page.quick_service("install")
        QTimer.singleShot(1500, self._after_action)

    def _filter_pick(self, key: str) -> None:
        page = self._page()
        if page is None:
            return
        if key == "ipset":
            page.quick_ipset(self.chips["ipset"].isChecked())
        else:
            page.quick_game_filter(self.chips["tcp"].isChecked(),
                                   self.chips["udp"].isChecked())
        QTimer.singleShot(1500, self._after_action)

    def _after_action(self) -> None:
        self.btn_toggle.setEnabled(True)
        self.refresh_slow()


@_tile("w.rules")
class RulesTile(Tile):
    """Сколько правил заведено и когда последнее срабатывало."""

    def build(self) -> None:
        self.value = QLabel(_dash())
        self.value.setObjectName("Value")
        self.line = QLabel(i18n.t("w.rules.hint"))
        self.line.setObjectName("Hint")
        self.body.addWidget(self.value)
        self.body.addStretch(1)
        self.body.addWidget(self.line)

    def refresh_slow(self) -> None:
        try:
            import gd_rules

            rules = gd_rules.load_rules()
            fires = gd_rules.recent_fires(1)
        except Exception:  # noqa: BLE001 — файл правил не прочитан
            self.value.setText(_dash())
            return
        if not rules:
            self.value.setText(i18n.t("w.rules.empty"))
            self.line.setText("")
            return
        self.value.setText(str(len(rules)))
        stamp = str((fires[0] or {}).get("ts", "")) if fires else ""
        self.line.setText(
            i18n.t("w.rules.fires", v0=stamp.replace("T", " ")[:16]) if stamp else i18n.t("w.rules.hint")
        )


@_tile("w.journal")
class JournalTile(Tile):
    """Последние записи журнала изменений."""

    def build(self) -> None:
        self.value = QLabel(i18n.t("w.journal.empty"))
        self.value.setObjectName("Hint")
        self.value.setWordWrap(True)
        self.body.addWidget(self.value)
        self.body.addStretch(1)

    def refresh_slow(self) -> None:
        try:
            import gd_journal

            entries = gd_journal.recent(3)
        except Exception:  # noqa: BLE001 — журнал не прочитан
            self.value.setText(i18n.t("home.no_data"))
            return
        if not entries:
            self.value.setText(i18n.t("w.journal.empty"))
            return
        self.value.setText("\n".join(gd_journal.human(entry) for entry in entries))


class CatalogDialog(QDialog):
    """Каталог виджетов: галочками выбирается, что стоит на главном экране."""

    def __init__(self, board: "DashboardWidget"):
        super().__init__(board)
        self.board = board
        self.setWindowTitle(i18n.t("home.catalog_title"))
        self.setMinimumWidth(360)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(th.SPACE_L, th.SPACE_L, th.SPACE_L, th.SPACE_L)
        outer.setSpacing(th.SPACE_S)

        title = QLabel(i18n.t("home.catalog_title"))
        title.setObjectName("DialogTitle")
        hint = QLabel(i18n.t("home.catalog_hint"))
        hint.setObjectName("Hint")
        hint.setWordWrap(True)
        outer.addWidget(title)
        outer.addWidget(hint)

        current = set(model.tile_ids(board.layout_model))
        self.boxes: dict[str, QCheckBox] = {}
        for tile_id in model.CATALOG:
            present = tile_id in current
            box = QCheckBox(i18n.t(tile_id))
            box.setChecked(present)
            box.setToolTip(i18n.t(f"{tile_id}.hint"))
            self.boxes[tile_id] = box
            outer.addWidget(box)

        buttons = QHBoxLayout()
        buttons.setSpacing(th.SPACE_S)
        buttons.addStretch(1)
        cancel = QPushButton(i18n.t("Отмена"))
        cancel.setObjectName("GhostButton")
        cancel.clicked.connect(self.reject)
        apply_button = QPushButton(i18n.t("home.done"))
        apply_button.setObjectName("PrimaryButton")
        apply_button.clicked.connect(self.accept)
        buttons.addWidget(cancel)
        buttons.addWidget(apply_button)
        outer.addLayout(buttons)

    def checked_ids(self) -> list[str]:
        return [tile_id for tile_id, box in self.boxes.items() if box.isChecked()]


def setup_issues(host) -> list[tuple[str, str]]:
    """Что не настроено: (текст для человека, ключ вкладки)."""
    config = getattr(host, "config", None) or {}
    settings = config.get("settings") or {}
    issues: list[tuple[str, str]] = []
    if not str(settings.get("zapret_path") or "").strip():
        issues.append((i18n.t("обход (вкладка «Обход»)"), "tab.zapret"))
    if not (settings.get("auto_profiles") or settings.get("mode_apps")):
        issues.append((i18n.t("автопрофили (вкладка «Гамма»)"), "tab.gamma"))
    return issues


def missing_setup(host) -> list[str]:
    """Что в программе ещё не настроено — коротким списком для главного.

    Не ругаемся на то, что зависит от железа (DDC/CI, датчики): там честный
    отказ в диагностике. Здесь только то, что человек включает сам и о чём
    потом забывает — обход и автопрофили.
    """
    return [text for text, _key in setup_issues(host)]


class DashboardWidget(QWidget):
    """Главный экран целиком: строка кнопок, сетка плиток, режим правки."""

    def __init__(self, host=None, parent=None):
        super().__init__(parent)
        self.host = host
        self.layout_model: dict[str, Any] = model.load_layout()
        self.editing = False
        self._tiles: dict[str, Tile] = {}
        self._row_widgets: list[QWidget] = []
        self._tick = 0
        self._drag_tile: Tile | None = None
        self._drop_line: QFrame | None = None
        self._drop_target: tuple[int, int] | None = None
        self._resize_tile: Tile | None = None
        self._resize_start = 0
        self._resize_before: dict[str, Any] | None = None
        self._undo_layout: dict[str, Any] | None = None

        self._build_frame()
        self.reload()
        self.set_edit(False)     # в обычном режиме видны только «Правка» и подсказка

        gd_metrics.start()
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._on_tick)
        self._timer.start()

    # -- каркас ------------------------------------------------------------
    def _build_frame(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(*th.PAGE_MARGINS)
        outer.setSpacing(th.PAGE_SPACING)

        if hasattr(self.host, "changes") or hasattr(self.host, "_make_home_page"):
            from gd_modes_ui import ModePanel
            self.modes = ModePanel(self.host)
            outer.addWidget(self.modes)

        bar = QHBoxLayout()
        bar.setSpacing(th.SPACE_S)
        self.hint = QLabel(i18n.t("home.edit_hint"))
        self.hint.setObjectName("Hint")
        self.hint.setWordWrap(True)
        self.hint.setVisible(False)
        bar.addWidget(self.hint, 1)

        self.setup_hint = ClickableText("")
        self.setup_hint.setObjectName("Hint")
        self.setup_hint.setVisible(False)
        self.setup_hint.setCursor(Qt.PointingHandCursor)
        self.setup_hint.clicked.connect(self._goto_setup_issue)
        bar.addWidget(self.setup_hint, 1)
        bar.addStretch(0)

        self.btn_edit = QPushButton(i18n.t("home.edit"))
        self.btn_edit.setObjectName("PanelTool")
        self.btn_edit.setCheckable(True)
        self.btn_edit.clicked.connect(self._toggle_edit)
        self.btn_add = QPushButton(i18n.t("home.add"))
        self.btn_add.setObjectName("PanelTool")
        self.btn_add.clicked.connect(self.open_catalog)
        self.btn_undo = QPushButton(i18n.t("home.undo"))
        self.btn_undo.setObjectName("PanelTool")
        self.btn_undo.setToolTip(i18n.t("home.undo_tip"))
        self.btn_undo.clicked.connect(self.undo_layout)
        self.btn_reset = QPushButton(i18n.t("home.reset"))
        self.btn_reset.setObjectName("PanelTool")
        self.btn_reset.clicked.connect(self.reset_layout)
        bar.addWidget(self.btn_add)
        bar.addWidget(self.btn_undo)
        bar.addWidget(self.btn_reset)
        if hasattr(self, "modes"):
            self.modes.tools.addWidget(self.btn_edit)
        else:
            bar.addWidget(self.btn_edit, 0, Qt.AlignRight)
        outer.addLayout(bar)

        self.rows_host = QWidget()
        self.rows_host.setObjectName("Root")
        self.rows_layout = QVBoxLayout(self.rows_host)
        self.rows_layout.setContentsMargins(0, 0, 0, 0)
        self.rows_layout.setSpacing(th.PAGE_SPACING)
        self.rows_layout.addStretch(1)
        outer.addWidget(self.rows_host, 1)

    # -- отрисовка ---------------------------------------------------------
    def _goto_setup_issue(self) -> None:
        """Клик по подсказке: открыть вкладку первой недонастройки."""
        issues = setup_issues(self.host)
        if not issues:
            return
        key = issues[0][1]
        index = getattr(self.host, "_key_to_index", {}).get(key)
        try:
            if index is not None:
                self.host.tabs.setCurrentIndex(index)
        except Exception:  # noqa: BLE001 — нет вкладок, остаёмся на главной
            pass

    def _refresh_setup_hint(self) -> None:
        missing = missing_setup(self.host)
        if missing:
            self.setup_hint.setText(
                i18n.t("Не настроено: {v0}", v0=" · ".join(missing)))
        self.setup_hint.setVisible(bool(missing) and (self.editing or not hasattr(self, "modes")))

    def reload(self) -> None:
        """Собрать сетку заново из модели раскладки."""
        if hasattr(self, "setup_hint"):
            self._refresh_setup_hint()
        self._clear_rows()
        self._tiles.clear()
        for row in self.layout_model.get("rows", []):
            items = []
            for tile_spec in row.get("tiles", []):
                tile = self._make_tile(str(tile_spec.get("id")))
                if tile is None:
                    continue
                items.append((tile, int(tile_spec.get("w", 4))))
                self._tiles[tile.tile_id] = tile
            row_widget = RowWidget(items, self._row_height(row))
            self.rows_layout.insertWidget(self.rows_layout.count() - 1, row_widget)
            self._row_widgets.append(row_widget)
        self._retranslate_empty()
        power = self._tiles.get("w.power")
        if isinstance(power, PowerTile) and self.isVisible():
            power.refresh_slow()
        self._update_undo_button()

    def _update_undo_button(self) -> None:
        button = getattr(self, "btn_undo", None)
        if button is None:
            return
        button.setVisible(self.editing)
        button.setEnabled(self.editing and self._undo_layout is not None)

    def _row_height(self, row: dict) -> int:
        """Высота строки: S/M/L из модели, но не меньше, чем просит плитка.

        Управляющая плитка (обход DPI) несёт четыре ряда контролов и в короткой
        строке обрезается. Минимум объявлен в каталоге (`CATALOG[...]["min_h"]`),
        модель раскладки про пиксели не знает — это дело отрисовки.
        """
        height = model.ROW_HEIGHTS.get(str(row.get("h") or "M"), 140)
        for tile_spec in row.get("tiles", []):
            need = model.CATALOG.get(str(tile_spec.get("id")), {}).get("min_h")
            if need:
                height = max(height, model.ROW_HEIGHTS.get(str(need), height))
        return height

    def _clear_rows(self) -> None:
        while self.rows_layout.count() > 1:
            item = self.rows_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._row_widgets = []
        if self._drop_line is not None:
            self._drop_line.deleteLater()
            self._drop_line = None

    def _make_tile(self, tile_id: str) -> Tile | None:
        cls = TILE_CLASSES.get(tile_id)
        if cls is None:
            return None
        tile = cls(tile_id, self)
        tile.set_edit(self.editing)
        return tile

    def retranslate(self):
        self.btn_add.setText(i18n.t("home.add"))
        self.btn_undo.setText(i18n.t("home.undo"))
        self.btn_undo.setToolTip(i18n.t("home.undo_tip"))
        self.btn_reset.setText(i18n.t("home.reset"))
        if hasattr(self, "modes"):
            self.modes.retranslate()
        self.reload()
        self.set_edit(self.editing)
        if self.isVisible():
            self._on_tick()

    def _retranslate_empty(self) -> None:
        if self._tiles:
            self.hint.setVisible(self.editing)
            return
        self.hint.setText(i18n.t("home.none"))
        self.hint.setVisible(True)

    # -- метрики -----------------------------------------------------------
    def showEvent(self, event):  # noqa: N802 — имя из Qt
        super().showEvent(event)
        if hasattr(self, "_timer"):
            self._timer.start()
            self._on_tick()
            power = self._tiles.get("w.power")
            if isinstance(power, PowerTile):
                power.refresh_slow()

    def hideEvent(self, event):  # noqa: N802 — имя из Qt
        super().hideEvent(event)
        if hasattr(self, "_timer"):
            self._timer.stop()

    def refresh_applied(self, actual: dict, gpu_profile=None) -> None:
        """Показать подтверждённые значения сразу, без нового опроса устройств."""
        color = self._tiles.get("w.gamma")
        if color is not None and actual.keys() & {"gamma", "ddc", "hz"}:
            color.update_metrics({})
        power = self._tiles.get("w.power")
        if isinstance(power, PowerTile) and "cpu" in actual:
            power.show_snapshot(actual["cpu"])
        if "gpu" in actual:
            for key in ("w.gpu", "w.gpu_limit"):
                tile = self._tiles.get(key)
                if tile is not None:
                    tile.update_metrics(actual)
                if isinstance(tile, GpuLimitTile):
                    tile._confirmed = gpu_profile or ""
                    _select_only(tile.chips, tile._pending or tile._confirmed)

    def _on_tick(self) -> None:
        self._tick += 1
        if hasattr(self, "modes"):
            self.modes.refresh()
        snap = gd_metrics.snapshot()
        for tile in self._tiles.values():
            try:
                tile.update_metrics(snap)
            except Exception:  # noqa: BLE001 — одна плитка не роняет весь экран
                continue
        if self._tick % 5 == 0 and self.isVisible():
            for tile in self._tiles.values():
                try:
                    tile.refresh_slow()
                except Exception:  # noqa: BLE001
                    continue

    # -- режим правки ------------------------------------------------------
    def _toggle_edit(self) -> None:
        self.set_edit(self.btn_edit.isChecked())

    def set_edit(self, editing: bool) -> None:
        self.editing = editing
        self.btn_edit.setChecked(editing)
        self.btn_edit.setText(i18n.t("home.done") if editing else i18n.t("home.edit"))
        self.btn_add.setVisible(editing)
        self.btn_undo.setVisible(editing)
        self.btn_reset.setVisible(editing)
        self._refresh_setup_hint()
        self.hint.setVisible(editing or not self._tiles)
        if self._tiles:
            self.hint.setText(i18n.t("home.edit_hint"))
        for tile in self._tiles.values():
            tile.set_edit(editing)
        if not editing:
            self._hide_drop_line()
        self._update_undo_button()

    # -- перетаскивание ----------------------------------------------------
    def drag_move(self, tile: Tile, global_pos: QPoint) -> None:
        self._drag_tile = tile
        target = self._target_for(global_pos)
        if target is None:
            self._hide_drop_line()
            return
        row_index, position = target
        self._drop_target = target
        self._show_drop_line(row_index, position)

    def drag_drop(self) -> None:
        self._hide_drop_line()
        tile = self._drag_tile
        target = self._drop_target
        self._drag_tile = None
        self._drop_target = None
        if tile is None or target is None:
            return
        row_index, position = target
        source_row = self.row_of(tile.tile_id)
        source_pos = self._index_of(tile.tile_id)
        if source_row == row_index and source_pos is not None and source_pos < position:
            position -= 1
        changed = model.move_tile(self.layout_model, tile.tile_id, row_index, position)
        if changed != self.layout_model:
            self._undo_layout = copy.deepcopy(self.layout_model)
            self.layout_model = changed
            self._persist()
            self.reload()

    def _target_for(self, global_pos: QPoint) -> tuple[int, int] | None:
        if not self._row_widgets:
            return None
        point = self.rows_host.mapFromGlobal(global_pos)
        best_row, best_distance = 0, None
        for index, row_widget in enumerate(self._row_widgets):
            rect = row_widget.geometry()
            if rect.top() <= point.y() <= rect.bottom():
                distance = 0
            else:
                distance = min(abs(point.y() - rect.top()), abs(point.y() - rect.bottom()))
            if best_distance is None or distance < best_distance:
                best_row, best_distance = index, distance
        row_widget = self._row_widgets[best_row]
        local_x = row_widget.mapFromGlobal(global_pos).x()
        position = 0
        for tile, _cols in row_widget.items:
            if local_x > tile.geometry().center().x():
                position += 1
        return best_row, position

    def _show_drop_line(self, row_index: int, position: int) -> None:
        row_widget = self._row_widgets[row_index]
        if self._drop_line is None or self._drop_line.parentWidget() is not row_widget:
            if self._drop_line is not None:
                self._drop_line.deleteLater()
            self._drop_line = QFrame(row_widget)
            self._drop_line.setObjectName("DropLine")
            self._drop_line.setFixedWidth(2)
        line = self._drop_line
        if line is None:  # только что создали; страховка для читателя
            return
        if position <= 0:
            x = 0
        elif position >= len(row_widget.items):
            x = max(row_widget.width() - 2, 0)
        else:
            x = max(row_widget.items[position][0].geometry().x() - th.PAGE_SPACING // 2, 0)
        line.setGeometry(x, 4, 2, max(row_widget.height() - 8, 10))
        line.show()
        line.raise_()

    def _hide_drop_line(self) -> None:
        if self._drop_line is None:
            return
        self._drop_line.hide()

    # -- ширина ------------------------------------------------------------
    def begin_resize(self, tile: Tile) -> None:
        self._resize_tile = tile
        self._resize_start = self._width_of(tile.tile_id)
        self._resize_before = copy.deepcopy(self.layout_model)
        tile.show_resize_width(self._resize_start)

    def resize_preview(self, tile: Tile, dx_pixels: int) -> None:
        if self._resize_tile is not tile:
            self.begin_resize(tile)
        row_widget = tile.parentWidget()
        total = max(row_widget.width(), 1)
        columns = int(round(self._resize_start + dx_pixels / total * model.COLUMNS))
        columns = max(1, min(model.COLUMNS, columns))
        tile.show_resize_width(columns)
        changed = model.set_width(self.layout_model, tile.tile_id, columns)
        if changed != self.layout_model:
            self.layout_model = changed
            self._apply_widths()

    def end_resize(self) -> None:
        if self._resize_tile is None:
            return
        tile = self._resize_tile
        before = self._resize_before
        self._resize_tile = None
        self._resize_before = None
        tile.show_resize_width(None)
        if before is not None and before != self.layout_model:
            self._undo_layout = before
        self._persist()
        self.reload()

    def _apply_widths(self) -> None:
        """Раздать строкам новые ширины без пересборки: тянем ручку живьём."""
        for index, row in enumerate(self.layout_model.get("rows", [])):
            if index >= len(self._row_widgets):
                break
            self._row_widgets[index].set_widths(
                [int(tile.get("w", 4)) for tile in row.get("tiles", [])]
            )

    # -- правки раскладки --------------------------------------------------
    def undo_layout(self) -> None:
        """Вернуть раскладку до последнего перемещения/изменения (один шаг)."""
        if not self.editing or self._undo_layout is None:
            return
        self.layout_model = copy.deepcopy(self._undo_layout)
        self._undo_layout = None
        self._persist()
        self.reload()

    def keyPressEvent(self, a0):  # noqa: N802 — имя из Qt
        if self.editing and a0.matches(QKeySequence.Undo):
            self.undo_layout()
            a0.accept()
            return
        super().keyPressEvent(a0)

    def remove_tile(self, tile_id: str) -> None:
        changed = model.remove_tile(self.layout_model, tile_id)
        if changed != self.layout_model:
            self._undo_layout = copy.deepcopy(self.layout_model)
            self.layout_model = changed
            self._persist()
            self.reload()

    def set_row_height(self, row_index: int, height: str) -> None:
        changed = model.set_row_height(self.layout_model, row_index, height)
        if changed != self.layout_model:
            self._undo_layout = copy.deepcopy(self.layout_model)
            self.layout_model = changed
            self._persist()
            self.reload()

    def open_catalog(self) -> None:
        dialog = CatalogDialog(self)
        if dialog.exec_() != QDialog.Accepted:
            return
        chosen = dialog.checked_ids()
        current = model.tile_ids(self.layout_model)
        changed = self.layout_model
        for tile_id in model.CATALOG:
            if tile_id in chosen and tile_id not in current:
                changed = model.add_tile(changed, tile_id)
            elif tile_id not in chosen and tile_id in current:
                changed = model.remove_tile(changed, tile_id)
        if changed != self.layout_model:
            self._undo_layout = copy.deepcopy(self.layout_model)
            self.layout_model = changed
            self._persist()
            self.reload()

    def reset_layout(self) -> None:
        from gd_dialog import confirm

        if not confirm(
            self,
            i18n.t("home.reset"),
            i18n.t("home.reset_text"),
            confirm_text=i18n.t("home.reset"),
        ):
            return
        default = model.default_layout()
        if default != self.layout_model:
            self._undo_layout = copy.deepcopy(self.layout_model)
        self.layout_model = default
        self._persist()
        self.reload()

    def _persist(self) -> bool:
        ok = bool(model.save_layout(self.layout_model))
        if not ok:
            self.hint.setText(i18n.t("home.save_failed"))
            self.hint.setVisible(True)
        return ok

    # -- сведения о раскладке ----------------------------------------------
    def _width_of(self, tile_id: str) -> int:
        for row in self.layout_model.get("rows", []):
            for tile_spec in row.get("tiles", []):
                if tile_spec.get("id") == tile_id:
                    return int(tile_spec.get("w", 4))
        return 4

    def _index_of(self, tile_id: str) -> int | None:
        row_index = self.row_of(tile_id)
        if row_index is None:
            return None
        for index, tile_spec in enumerate(self.layout_model["rows"][row_index].get("tiles", [])):
            if tile_spec.get("id") == tile_id:
                return index
        return None

    def row_of(self, tile_id: str) -> int | None:
        for index, row in enumerate(self.layout_model.get("rows", [])):
            for tile_spec in row.get("tiles", []):
                if tile_spec.get("id") == tile_id:
                    return index
        return None

    def row_height(self, row_index: int) -> str:
        rows = self.layout_model.get("rows", [])
        if 0 <= row_index < len(rows):
            return str(rows[row_index].get("h", "M"))
        return "M"

    # -- переходы ----------------------------------------------------------
    def open_tab(self, key: str) -> None:
        self.ensure_page(key)
        host = self.host
        handler = getattr(host, "_on_nav_click", None)
        if handler is not None:
            handler(key)

    def ensure_page(self, key: str):
        handler = getattr(self.host, "_ensure_page", None)
        if handler is None:
            return None
        try:
            return handler(key)
        except Exception:  # noqa: BLE001 — экран не собрался, плитка не должна падать
            return None
