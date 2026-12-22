# -*- coding: utf-8 -*-
"""Вкладка «Утилиты» (ТЗ 6.1): очистка standby list и рабочих наборов.

Честные подписи: не «ускорить ПК», а «очистить standby list и рабочие наборы».
Таблица памяти Total / In Use / Modified / Standby / Free — до и после, с дельтой.
Действия требуют прав администратора → выполняются elevated-хелпером.
"""
from __future__ import annotations

import os
import sys

# --- PyQt5 и не-ASCII путь к venv (exit 127 без traceback) ---
try:
    import sysconfig as _sysconfig

    _site = _sysconfig.get_paths().get("purelib", "")
    _qt_plugins = os.path.join(_site, "PyQt5", "Qt5", "plugins")
    if _site and not _site.isascii() and os.path.isdir(_qt_plugins):
        os.environ.setdefault("QT_PLUGIN_PATH", _qt_plugins)
except Exception:  # noqa: BLE001
    pass

from PyQt5.QtCore import QSize, Qt, QTimer
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import gd_bg  # noqa: E402
import gd_boost  # noqa: E402
import gd_journal  # noqa: E402
import gd_memory  # noqa: E402
import gd_state  # noqa: E402
import gd_theme as th  # noqa: E402
import gd_i18n as i18n  # noqa: E402
from gd_power_ui import make_card  # noqa: E402

ROWS = ("Total", "In Use", "Modified", "Standby", "Free")


def human(v):
    if v is None:
        return i18n.t("н/д")
    return i18n.t("{v0:.2f} ГБ", v0=v / 1024 ** 3)


class ProcessPicker(QDialog):
    """Выбор процессов для сжатия рабочих наборов."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(i18n.t("Сжать рабочие наборы"))
        self.resize(480, 520)

        root = QVBoxLayout(self)
        hint = QLabel(
            i18n.t("Отметьте процессы: Windows выгрузит страницы, к которым давно не обращались. Для чужих процессов нужны права администратора.")
        )
        hint.setObjectName("Hint")
        hint.setWordWrap(True)
        root.addWidget(hint)

        self.list = QListWidget()
        self.list.setSelectionMode(QAbstractItemView.NoSelection)
        self._proc_worker = None
        self._err = ""
        loading = QListWidgetItem(i18n.t("Читаю список процессов…"))
        loading.setFlags(Qt.NoItemFlags)
        self.list.addItem(loading)
        # psutil.process_iter — дорогой вызов: список наполняем из фонового потока
        self._proc_worker = gd_bg.submit(
            lambda: gd_memory.list_processes_report(40), self._fill_list, parent=self
        )
        root.addWidget(self.list, 1)

        # отказ чтения списка — не то же самое, что «процессов нет»: говорим текстом
        self.lbl_err = QLabel("")
        self.lbl_err.setObjectName("Hint")
        self.lbl_err.setWordWrap(True)
        self.lbl_err.setVisible(False)
        root.addWidget(self.lbl_err)

        row = QHBoxLayout()
        btn_all = QPushButton(i18n.t("Отметить все"))
        btn_all.setObjectName("Segment")
        btn_all.clicked.connect(lambda: self._set_all(Qt.Checked))
        btn_none = QPushButton(i18n.t("Снять все"))
        btn_none.setObjectName("Segment")
        btn_none.clicked.connect(lambda: self._set_all(Qt.Unchecked))
        self._pick_btns = (btn_all, btn_none)
        row.addWidget(btn_all)
        row.addWidget(btn_none)
        row.addStretch(1)
        root.addLayout(row)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText(i18n.t("Сжать выбранные"))
        buttons.button(QDialogButtonBox.Cancel).setText(i18n.t("Отмена"))
        self._ok_btn = buttons.button(QDialogButtonBox.Ok)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _fill_list(self, rep):
        """Заполнить список после фонового чтения (список + причина отказа)."""
        rows, err = rep if isinstance(rep, tuple) else (rep or [], "")
        self.list.clear()
        self._err = err
        for btn in self._pick_btns:
            btn.setEnabled(not err)
        self._ok_btn.setEnabled(not err)
        self.lbl_err.setVisible(bool(err))
        if err:
            self.lbl_err.setText(
                i18n.t("Список процессов не прочитан: {v0}. Сжать рабочие наборы сейчас "
                       "нельзя.", v0=err))
            it = QListWidgetItem(i18n.t("— список недоступен —"))
            it.setFlags(Qt.NoItemFlags)
            self.list.addItem(it)
            return
        for p in rows:
            it = QListWidgetItem(i18n.t("{v0}  ·  pid {v1}  ·  {v2:.0f} МБ", v0=p['name'], v1=p['pid'], v2=p['rss'] / 1024 ** 2))
            it.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            it.setCheckState(Qt.Unchecked)
            it.setData(Qt.UserRole, p["pid"])
            self.list.addItem(it)
        if not rows:
            # пусто — это не «отказ»: список честно пуст
            it = QListWidgetItem(i18n.t("Процессов не нашлось."))
            it.setFlags(Qt.NoItemFlags)
            self.list.addItem(it)

    def _set_all(self, state):
        for i in range(self.list.count()):
            self.list.item(i).setCheckState(state)

    def selected_pids(self) -> list[int]:
        out = []
        for i in range(self.list.count()):
            it = self.list.item(i)
            if it.checkState() == Qt.Checked:
                out.append(it.data(Qt.UserRole))
        return out


class SectionTabs(QTabWidget):
    """Прокрутка ограничена открытым разделом, даже когда соседний намного длиннее."""

    def _size(self, minimum):
        page = self.currentWidget()
        tabs = self.tabBar().sizeHint()
        if page is None:
            return tabs
        body = page.minimumSizeHint() if minimum else page.sizeHint()
        return QSize(max(tabs.width(), body.width()), tabs.height() + body.height())

    def minimumSizeHint(self):  # noqa: N802
        return self._size(True)

    def sizeHint(self):  # noqa: N802
        return self._size(False)

    def heightForWidth(self, width):  # noqa: N802
        page = self.currentWidget()
        if page is None:
            return self.tabBar().sizeHint().height()
        height = max(page.minimumSizeHint().height(), page.heightForWidth(width))
        return self.tabBar().sizeHint().height() + height


class UtilsWidget(QWidget):
    def __init__(self, standalone: bool = False, host=None):
        super().__init__()
        self.setObjectName("PanelRoot")
        self._standalone = standalone
        self.host = host

        self.client = None
        self._sensors = None
        # PDH-запрос живёт до конца виджета; при удалении C++-объекта закрываем
        # его через destroyed (слот не трогает Qt-методы, поэтому безопасен).
        self.destroyed.connect(lambda *_args: self._close_sensors())
        self._before = None
        self._worker = None       # фоновая очистка standby
        self._ws_worker = None    # фоновое сжатие рабочих наборов
        self._init_worker = None  # фоновое создание сенсоров/GpuClient (первый вход)
        self._boost = gd_boost.HelperBoost()

        root = QVBoxLayout(self)
        root.setContentsMargins(*th.PAGE_MARGINS)
        root.setSpacing(th.PAGE_SPACING)

        head = QHBoxLayout()
        title = QLabel(i18n.t("Утилиты"))
        title.setObjectName("Title")
        title.setVisible(self._standalone)
        head.addWidget(title)
        head.addStretch(1)
        root.addLayout(head)

        # Разделы вместо простыни: на 1280x860 страница не влезала в окно и
        # карточки обрезались. Вкладки держат каждый блок на своём месте, а
        # тяжёлые разделы (игры, правила) собираются при первом заходе.
        self._tabs = SectionTabs()
        self._tabs.setObjectName("SubTabs")
        self._tabs.setDocumentMode(True)
        # стрелки прокрутки вкладок появлялись, хотя места хватает:
        # убираем их, чтобы все пять названий были видны.
        # Цвета и отступы вкладок живут в общей теме (gd_theme, QTabWidget#SubTabs):
        # локальный стиль на виджете перебивал тему и делал вкладки белыми.
        self._tabs.setUsesScrollButtons(False)

        def _section(title: str) -> QVBoxLayout:
            page = QWidget()
            box = QVBoxLayout(page)
            box.setContentsMargins(0, 8, 0, 0)
            box.setSpacing(th.PAGE_SPACING)
            self._tabs.addTab(page, i18n.t(title))
            return box

        self._tab_mem = _section("Память")
        self._tab_sys = _section("Система")
        self._tab_games = _section("Игры")
        self._tab_rules = _section("Правила")
        self._tab_keys = _section("Клавиши")
        root.addWidget(self._tabs, 1)

        self._section_widgets: dict = {}
        self._lazy_built = {"games": False, "rules": False, "keys": False}
        self._tabs.currentChanged.connect(self._section_changed)

        # --- память ---
        card, lay = make_card(
            i18n.t("ПАМЯТЬ — ОЧИСТКА И БУСТ"),
            tip=i18n.t(
                "Очистка standby list выгружает страницы, к которым давно не обращались: "
                "файловый кэш наполнится заново сам, программы не закрываются. Буст не трогает "
                "кэш игры — он сжимает рабочие наборы браузеров, мессенджеров и Steam, понижает "
                "приоритет их страниц и включает EcoQoS; всё возвращается при выключении буста "
                "и после падения приложения."),
        )
        grid = QGridLayout()
        grid.setHorizontalSpacing(th.SPACE_L)
        grid.setVerticalSpacing(th.SPACE_S)
        for column in range(3):
            grid.setColumnStretch(column, 1)
        self.value_labels = {}
        self.delta_labels = {}
        for i, key in enumerate(ROWS):
            name = QLabel(key)
            name.setObjectName("Hint")
            val = QLabel("—")
            val.setObjectName("Value")
            delta = QLabel("")
            delta.setObjectName("Hint")
            metric = QVBoxLayout()
            metric.setSpacing(0)
            metric.addWidget(name)
            metric.addWidget(val)
            metric.addWidget(delta)
            row, column = divmod(i, 3)
            grid.addLayout(metric, row, column)
            self.value_labels[key] = val
            self.delta_labels[key] = delta
        lay.addLayout(grid)

        brow = QHBoxLayout()
        self.btn_purge = QPushButton(i18n.t("Очистить standby list"))
        self.btn_purge.setObjectName("PrimaryButton")
        self.btn_purge.clicked.connect(self._purge)
        self.btn_ws = QPushButton(i18n.t("Сжать рабочие наборы…"))
        self.btn_ws.setObjectName("Segment")
        self.btn_ws.clicked.connect(self._pick_and_empty)
        brow.addWidget(self.btn_purge)
        brow.addWidget(self.btn_ws)
        brow.addStretch(1)
        lay.addLayout(brow)

        # статус прав — внутри карточки, а не обрезанным хвостом в шапке
        self.lbl_admin = QLabel("")
        self.lbl_admin.setObjectName("Hint")
        self.lbl_admin.setWordWrap(True)
        lay.addWidget(self.lbl_admin)


        self._tab_mem.addWidget(card)

        # --- автоочистка ---
        card2, lay2 = make_card(
            i18n.t("АВТООЧИСТКА"),
            tip=i18n.t(
                "Как в ISLC: если standby больше первого порога И свободной памяти меньше "
                "второго — очищать автоматически."),
        )
        arow = QHBoxLayout()
        self.chk_auto = QCheckBox(i18n.t("Включить автоочистку"))
        self.chk_auto.stateChanged.connect(self._save_auto)
        arow.addWidget(self.chk_auto)
        if self.host is not None:
            allow = QPushButton(i18n.t("Разрешить до выхода"))
            allow.clicked.connect(self._allow_auto)
            self.chk_auto.toggled.connect(allow.setEnabled)
            self._allow_button = allow
            arow.addWidget(allow)
        arow.addStretch(1)
        lay2.addLayout(arow)

        thresholds = QGridLayout()
        thresholds.setHorizontalSpacing(th.SPACE_S)
        thresholds.setVerticalSpacing(th.SPACE_XS)
        thresholds.addWidget(QLabel(i18n.t("Standby больше")), 0, 0)
        self.sp_standby = QSpinBox()
        self.sp_standby.setRange(64, 32768)
        self.sp_standby.setSuffix(i18n.t(" МБ"))
        self.sp_standby.setValue(gd_memory.AUTO_DEFAULTS["standby_mb"])
        self.sp_standby.valueChanged.connect(self._save_auto)
        thresholds.addWidget(self.sp_standby, 0, 1)
        thresholds.addWidget(QLabel(i18n.t("и свободно меньше")), 1, 0)
        self.sp_free = QSpinBox()
        self.sp_free.setRange(64, 32768)
        self.sp_free.setSuffix(i18n.t(" МБ"))
        self.sp_free.setValue(gd_memory.AUTO_DEFAULTS["free_mb"])
        self.sp_free.valueChanged.connect(self._save_auto)
        thresholds.addWidget(self.sp_free, 1, 1)
        thresholds.setColumnStretch(2, 1)
        lay2.addLayout(thresholds)
        self.lbl_auto = QLabel(i18n.t("Автоочистка выключена."))
        self.lbl_auto.setObjectName("Hint")
        self.lbl_auto.setWordWrap(True)
        lay2.addWidget(self.lbl_auto)
        self._tab_mem.addWidget(card2)

        # --- игровой буст ---
        # Смысл: не чистить всё подряд, а усмирить фон — браузеры, мессенджеры
        # и Steam держат гигабайты в активных страницах, и именно их выгодно
        # вытеснить, не трогая кэш игры.
        # буст — часть той же карточки: человек ищет «что сделать с памятью»
        # в одном месте, а не бегает между двумя блоками.
        sep_boost = QLabel(i18n.t("ИГРОВОЙ БУСТ"))
        sep_boost.setObjectName("CardLabel")
        lay.addWidget(sep_boost)
        lay_boost = lay
        boost_row = QHBoxLayout()
        self.btn_boost = QPushButton(i18n.t("Включить игровой буст"))
        self.btn_boost.setObjectName("PrimaryButton")
        self.btn_boost.clicked.connect(self._toggle_boost)
        boost_row.addWidget(self.btn_boost)
        self.btn_smart = QPushButton(i18n.t("Сжать фоновые процессы"))
        self.btn_smart.setObjectName("Segment")
        self.btn_smart.clicked.connect(self._smart_trim)
        boost_row.addWidget(self.btn_smart)
        boost_row.addStretch(1)
        lay_boost.addLayout(boost_row)

        self.lbl_boost = QLabel(i18n.t("Буст выключен."))
        self.lbl_boost.setObjectName("Hint")
        self.lbl_boost.setWordWrap(True)
        lay_boost.addWidget(self.lbl_boost)


        # --- запуск вместе с Windows ---
        # Факт (файл в «Автозагрузке»), а не флаг конфига: ярлык могли удалить
        # вручную — тогда галочка честно снята.
        self._startup_host = host if hasattr(host, "set_start_with_windows") else None

        card_run, lay_run = make_card(
            i18n.t("ЗАПУСК ВМЕСТЕ С WINDOWS"),
            tip=i18n.t(
                "Ярлык ложится в «Автозагрузку» пользователя — без окон и запроса прав. "
                "Приложение стартует в трей, настройки экрана применяются как обычно."),
        )
        self.chk_startup = QCheckBox(i18n.t("Запускать вместе с Windows"))
        self.chk_startup.setChecked(self._startup_enabled())
        self.chk_startup.setEnabled(self._startup_host is not None)
        self.chk_startup.stateChanged.connect(self._startup_changed)
        lay_run.addWidget(self.chk_startup)

        # Права администратора при автозапуске: без них лимит GPU, DNS и очистка
        # ОЗУ при каждом старте просят UAC. Галочка включена по умолчанию;
        # действует только вместе с автозапуском.
        self.chk_admin = QCheckBox(i18n.t("Запускать с правами администратора"))
        settings = {}
        if host is not None and isinstance(getattr(host, "config", None), dict):
            settings = host.config.get("settings", {}) or {}
        self.chk_admin.setChecked(bool(settings.get("start_admin", True)))
        self.chk_admin.setEnabled(hasattr(host, "set_start_admin"))
        self.chk_admin.stateChanged.connect(self._admin_changed)
        lay_run.addWidget(self.chk_admin)


        self.lbl_startup = QLabel("")
        self.lbl_startup.setObjectName("Hint")
        self.lbl_startup.setWordWrap(True)
        if self._startup_host is None:
            self.lbl_startup.setText(i18n.t("Автозапуск настраивается из главного окна."))
        lay_run.addWidget(self.lbl_startup)
        self._tab_sys.addWidget(card_run)

        # --- обновления (по желанию) ---
        # Галочка выключена по умолчанию: приложение обещает «без облака», и
        # включать сеть за человека оно не имеет права.
        card_upd, lay_upd = make_card(
            i18n.t("ОБНОВЛЕНИЯ"),
            tip=i18n.t(
                "Запрос уходит на api.github.com не чаще раза в сутки, без версии, "
                "идентификаторов и счётчиков. GitHub видит IP."),
        )
        self._updates_host = host if (host is not None and hasattr(host, "check_updates")) else None

        self.chk_updates = QCheckBox(i18n.t("Проверять при запуске"))
        self.chk_updates.setEnabled(self._updates_host is not None)
        self.chk_updates.stateChanged.connect(self._updates_changed)
        self.btn_updates = QPushButton(i18n.t("Проверить сейчас"))
        self.btn_updates.setObjectName("Segment")
        self.btn_updates.setEnabled(self._updates_host is not None)
        self.btn_updates.clicked.connect(self._check_updates)

        self.btn_install_update = QPushButton(i18n.t("Скачать и обновить"))
        self.btn_install_update.setObjectName("PrimaryButton")
        self.btn_install_update.setEnabled(self._updates_host is not None)
        self.btn_install_update.clicked.connect(self._install_update)
        self.btn_install_update.hide()

        urow = QHBoxLayout()
        urow.addWidget(self.chk_updates)
        urow.addWidget(self.btn_updates)
        urow.addStretch(1)
        lay_upd.addLayout(urow)
        lay_upd.addWidget(self.btn_install_update, 0, Qt.AlignLeft)


        self.lbl_updates = QLabel(i18n.t("Обновления не проверялись."))
        self.lbl_updates.setObjectName("Hint")
        self.lbl_updates.setWordWrap(True)
        self.lbl_updates.setOpenExternalLinks(True)
        if self._updates_host is None:
            self.lbl_updates.setText(i18n.t("Проверка обновлений доступна из главного окна."))
        lay_upd.addWidget(self.lbl_updates)
        self._tab_sys.addWidget(card_upd)
        self._sync_updates()

        # --- прочие утилиты (ТЗ 6.3) ---
        try:
            from gd_extra_ui import ExtraPanel

            self.extra = ExtraPanel(host=host)
            self._tab_sys.addWidget(self.extra)
        except Exception as exc:  # noqa: BLE001
            self.extra = None
            err = QLabel(i18n.t("Панель прочих утилит не загрузилась: {v0}", v0=exc))
            err.setObjectName("Hint")
            err.setWordWrap(True)
            self._tab_sys.addWidget(err)

        self._tab_mem.addStretch(1)
        self._tab_sys.addStretch(1)
        self.status = QLabel("")
        self.status.setObjectName("Hint")
        self.status.setWordWrap(True)
        root.addWidget(self.status)

        self._load_auto()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        if standalone:
            self.activate()

    # -- ленивые разделы -----------------------------------------------------
    def _section_changed(self, index: int):
        """Собрать содержимое раздела при первом заходе, а не на старте вкладки.

        Экран «Игры» поднимает чтение реестра и снимок CS2, «Правила» — файл
        правил: держать это в конструкторе значит задерживать открытие «Утилит»
        на всё, что человек, может быть, и не откроет.
        """
        names = {v: k for k, v in self.SECTION_INDEX.items()}
        key = names.get(index)
        if key is None:
            return
        if key in ("games", "rules", "keys") and not self._lazy_built.get(key):
            self._lazy_built[key] = True
            self._build_section(key)
        # прежний раздел закрываем, новый — открываем: у CS2 от этого зависит
        # таймер слежения за игрой, у правил — чтение журнала
        previous = getattr(self, "_last_section", -1)
        if previous != index:
            if previous >= 0:
                self._section_lifecycle(previous, False)
            self._last_section = index
            self._section_lifecycle(index, True)
            self._tabs.updateGeometry()

    def _build_section(self, key: str):
        box = getattr(self, f"_tab_{key}", None)
        if box is None:
            return
        try:
            if key == "games":
                from gd_cs2_ui import Cs2Widget

                config = getattr(self.host, "config", None) if self.host is not None else None
                save_fn = getattr(self.host, "save_settings", None)
                widget = Cs2Widget(standalone=False, host=self.host,
                                   config=config, save_fn=save_fn)
            elif key == "rules":
                from gd_rules_ui import RulesWidget

                widget = RulesWidget(standalone=False)
                widget.host = self.host
                widget.reload()
                if getattr(self.host, "_reset_running", False):
                    widget.set_resetting(True)
            else:
                from gd_hotkeys_ui import HotkeysPanel

                config = getattr(self.host, "config", None) if self.host is not None else None
                widget = HotkeysPanel(
                    config=config,
                    save_fn=getattr(self.host, "save_settings", None),
                    apply_fn=getattr(self.host, "reload_hotkeys", None),
                )
        except Exception as exc:  # noqa: BLE001
            widget = QLabel(i18n.t("Раздел не загрузился: {v0}", v0=exc))
            widget.setObjectName("Hint")
            widget.setWordWrap(True)
        self._section_widgets[key] = widget
        box.addWidget(widget)
        box.addStretch(1)

    # -- жизненный цикл вкладки -------------------------------------------
    def activate(self):
        if self._sensors is None:
            # Первый вход: сенсоры PDH ждут 150 мс между сборами, а GpuClient
            # разово дёргает nvidia-smi — вместе это >0.2 с прямо в клик.
            # Создаём их в фоне; метки дозаполнит _init_done.
            if not gd_bg.is_running(self._init_worker):
                self._init_worker = gd_bg.submit(self._ensure, self._init_done, parent=self)
        else:
            self._refresh()
        self._sync_startup()
        self._timer.start(2000)
        self._section_lifecycle(self._tabs.currentIndex(), True)
        extra = getattr(self, "extra", None)
        if extra is not None:
            extra.refresh()

    def _init_done(self, _res=None):
        self._init_worker = None
        self._refresh()

    def deactivate(self):
        self._timer.stop()
        self._section_lifecycle(self._tabs.currentIndex(), False)

    def _close_sensors(self):
        """Закрыть PDH-запрос сенсоров (вызывается при закрытии/уничтожении)."""
        sensors = getattr(self, "_sensors", None)
        self._sensors = None
        if sensors is not None:
            try:
                sensors.close()
            except Exception:  # noqa: BLE001 — закрытие не должно ломать выход
                pass

    def closeEvent(self, event):
        self._close_sensors()
        super().closeEvent(event)

    def _section_lifecycle(self, index: int, active: bool) -> None:
        """Передать разделу «вкладку открыли/закрыли».

        Разделы стали внутренними вкладками, и их собственные циклы жизни
        (таймер слежения за игрой у CS2, перечитывание журнала у правил) без
        этого не запускались вовсе.
        """
        names = {v: k for k, v in self.SECTION_INDEX.items()}
        widget = self._section_widgets.get(names.get(index))
        handler = getattr(widget, "activate" if active else "deactivate", None)
        if callable(handler):
            try:
                handler()
            except Exception:  # noqa: BLE001 — раздел не должен ломать вкладку
                pass

    # -- разделы снаружи -----------------------------------------------------
    SECTION_INDEX = {"mem": 0, "sys": 1, "games": 2, "rules": 3, "keys": 4}

    def show_section(self, name: str) -> None:
        """Открыть раздел по имени: плитка главного экрана и трей ведут сюда."""
        index = self.SECTION_INDEX.get(str(name))
        if index is None:
            return
        self._tabs.setCurrentIndex(index)
        self._section_changed(index)

    def section_widget(self, name: str):
        """Виджет раздела (после сборки) — чтобы снаружи звать его методы."""
        return self._section_widgets.get(str(name))

    # -- данные ------------------------------------------------------------
    def _ensure(self):
        if self.client is None:
            import gd_gpu

            self.client = gd_gpu.GpuClient()
        if self._sensors is None:
            self._sensors = gd_memory.MemorySensors()
        return self.client

    def _refresh(self):
        self._ensure()
        snap = self._sensors.sample()
        for key in ROWS:
            self.value_labels[key].setText(human(snap.get(key)))
        self._auto_check(snap)
        self.lbl_admin.setText(i18n.t("действия идут через хелпер с правами администратора"))

    def _tick(self):
        if gd_bg.is_running(self._init_worker):
            return
        self._refresh()

    def _allow_auto(self):
        if not self.chk_auto.isChecked() or getattr(self.host, "_reset_running", False):
            return
        self._allow_button.setEnabled(False)
        client = self.host._rule_client()

        def finished(result):
            self._allow_button.setEnabled(self.chk_auto.isChecked())
            self._set_status(i18n.t("Помощник запущен.") if result is True else
                             i18n.t("Нет разрешения на автоочистку."), ok=result is True)
            if result is True:
                self.host._autoclean.next_try = 0.0
                self.host._autoclean.status = ""

        gd_bg.submit(client.ensure, finished, parent=self)

    def _auto_check(self, snap):
        if not self.chk_auto.isChecked():
            self.lbl_auto.setText(i18n.t("Автоочистка выключена."))
            return
        service = getattr(self.host, "_autoclean", None)
        if service is not None:
            self.lbl_auto.setText(service.status or i18n.t("Фоновая проверка включена. Для очистки разрешите запуск помощника."))
            return
        if snap.get("Free") is None or snap.get("Standby") is None:
            self.lbl_auto.setText(i18n.t("Нет данных о свободной памяти или Standby."))
            return
        standby_mb = (snap.get("Standby") or 0) / 1024 ** 2
        free_mb = (snap.get("Free") or 0) / 1024 ** 2
        # Правило живёт в gd_boost: там же его проверяют тесты, и игровой буст
        # не должен чистить standby по другим условиям, чем автоочистка.
        need = gd_boost.should_purge(free_mb, standby_mb,
                                     self.sp_free.value(), self.sp_standby.value())
        self.lbl_auto.setText(
            i18n.t("Standby {v0:.0f} МБ, свободно {v1:.0f} МБ — ", v0=standby_mb, v1=free_mb)
            + (i18n.t("условие выполнено, очищаю.") if need else i18n.t("условие не выполнено."))
        )
        if need:
            self._purge(auto=True)

    # -- действия ----------------------------------------------------------
    def _purge(self, auto: bool = False):
        # запуск хелпера (UAC) и сама операция долгие — уводим в фон, GUI не мерзнет
        if gd_bg.is_running(self._worker) or gd_bg.is_running(self._init_worker):
            return
        self._ensure()
        before = self._sensors.sample()
        if not auto:
            self.btn_purge.setEnabled(False)
            self._set_status(i18n.t("Идёт очистка…"), ok=True)

        self._worker = gd_bg.submit(
            lambda: self.client.call({"cmd": "purge_standby"}),
            lambda resp: self._purge_done(resp, before, auto),
            parent=self,
        )

    def _purge_done(self, resp, before, auto: bool):
        if not auto:
            self.btn_purge.setEnabled(True)
        if not resp.get("ok"):
            self._set_status(i18n.t("Очистка не выполнена: {v0}", v0=resp.get('error')), ok=False)
            # отказ — тоже событие: в журнале должна быть причина, иначе позже
            # по записи не понять, почему очистка не сработала
            gd_journal.record("memory_purge", "standby list", None, None,
                              why=i18n.t("очистка ОЗУ не удалась: {v0}", v0=resp.get('error')),
                              source=i18n.t("утилиты"), reversible=False)
            return
        data = resp.get("data") or {}
        b = data.get("before") or before
        a = data.get("after") or self._sensors.sample()
        self._show_delta(b, a)
        freed = ((a.get("Free") or 0) - (b.get("Free") or 0)) / 1024 ** 2
        who = i18n.t("правило автоочистки") if auto else i18n.t("вручную")
        self._set_status(
            i18n.t("Standby list очищен ({v0}). Свободная память выросла на {v1:+.0f} МБ. Кэш будет наполняться заново — это нормально.", v0=who, v1=freed),
            ok=True,
        )
        gd_journal.record("memory_purge", "standby list",
                          i18n.t("свободно {v0}", v0=human(b.get('Free'))), i18n.t("свободно {v0}", v0=human(a.get('Free'))),
                          why=i18n.t("очистка standby list"), source=i18n.t("правило") if auto else i18n.t("утилиты"),
                          reversible=False)
        if not auto:
            import gd_toast

            gd_toast.show_toast(i18n.t("toast.purge", mb=freed), "ok")

    def _toggle_boost(self):
        """Включить/выключить игровой буст. Тяжёлая работа — в фоне."""
        if (getattr(getattr(self, "host", None), "_reset_running", False)
                or gd_bg.is_running(getattr(self, "_boost_worker", None))):
            return
        self.btn_boost.setEnabled(False)
        job = self._boost.stop if self._boost.active() else self._boost.start
        self._boost_worker = gd_bg.submit(job, self._boost_done, parent=self)

    def _boost_done(self, result):
        self.btn_boost.setEnabled(True)
        ok, message = result if isinstance(result, tuple) else (False, str(result))
        self._show_boost(message, ok)

    def _show_boost(self, text: str, ok: bool):
        self.lbl_boost.setText(text)
        self._set_status(text, ok=ok)
        self.btn_boost.setText(
            i18n.t("Выключить игровой буст") if self._boost.active()
            else i18n.t("Включить игровой буст")
        )
        gd_journal.record("game_boost", i18n.t("буст"), None, text, why=text,
                          source=i18n.t("утилиты"), reversible=True)

    def _smart_trim(self):
        """Сжать рабочие наборы фонового софта, не трогая standby list."""
        if gd_bg.is_running(self._ws_worker):
            return
        self.btn_smart.setEnabled(False)
        self._set_status(i18n.t("Сжимаю фоновые процессы…"), ok=True)
        self._ws_worker = gd_bg.submit(
            lambda: gd_boost.trim_working_sets(),
            self._smart_trim_done,
            parent=self,
        )

    def _smart_trim_done(self, result):
        self.btn_smart.setEnabled(True)
        if not result.get("ok"):
            text = result.get("message") or i18n.t("Не удалось сжать фоновые процессы.")
            self.lbl_boost.setText(text)
            self._set_status(text, ok=False)
            return
        text = i18n.t(
            "Сжато процессов: {v0}. Освободилось {v1:+.0f} МБ физической памяти. "
            "Кэш игры не тронут.",
            v0=result.get("count", 0), v1=result.get("freed_mb", 0.0),
        )
        self.lbl_boost.setText(text)
        self._set_status(text, ok=True)

    def _pick_and_empty(self):
        if gd_bg.is_running(self._ws_worker) or gd_bg.is_running(self._init_worker):
            return
        dlg = ProcessPicker(self)
        if dlg.exec_() != QDialog.Accepted:
            return
        pids = dlg.selected_pids()
        if not pids:
            self._set_status(i18n.t("Процессы не выбраны."), ok=False)
            return
        self._ensure()
        before = self._sensors.sample()
        self.btn_ws.setEnabled(False)
        self._set_status(i18n.t("Идёт сжатие…"), ok=True)

        self._ws_worker = gd_bg.submit(
            lambda: self.client.call({"cmd": "empty_working_sets", "pids": pids}),
            lambda resp: self._empty_done(resp, before, len(pids)),
            parent=self,
        )

    def _empty_done(self, resp, before, want: int):
        self.btn_ws.setEnabled(True)
        if not resp.get("ok"):
            self._set_status(i18n.t("Сжатие не выполнено: {v0}", v0=resp.get('error')), ok=False)
            gd_journal.record("memory_working_sets", i18n.t("процессов: {v0}", v0=want),
                              None, None,
                              why=i18n.t("сжатие не удалось: {v0}", v0=resp.get('error')),
                              source=i18n.t("утилиты"), reversible=False)
            return
        data = resp.get("data") or {}
        b = data.get("before") or before
        a = data.get("after") or self._sensors.sample()
        self._show_delta(b, a)
        self._set_status(
            i18n.t("Рабочие наборы сжаты: процессов {v0} из {v1}. Вернётся к обычному объёму по мере работы программ.", v0=data.get('count'), v1=want),
            ok=True,
        )
        gd_journal.record("memory_working_sets", i18n.t("процессов: {v0}", v0=data.get('count')),
                          human(b.get("In Use")), human(a.get("In Use")),
                          why=i18n.t("сжатие рабочих наборов"), source=i18n.t("утилиты"), reversible=False)
        import gd_toast

        gd_toast.show_toast(i18n.t("toast.working_sets", count=data.get("count")), "ok")

    def _show_delta(self, before, after):
        for key in ROWS:
            bv, av = before.get(key), after.get(key)
            self.value_labels[key].setText(human(av))
            if bv is None or av is None:
                self.delta_labels[key].setText("")
            else:
                d = (av - bv) / 1024 ** 2
                self.delta_labels[key].setText(i18n.t("{v0:+.0f} МБ", v0=d))

    def _set_status(self, text, ok=True):
        self.status.setStyleSheet(f"color: {th.MUTED if ok else th.WARN};")
        self.status.setText(text)

    # -- автозапуск с Windows ----------------------------------------------
    def _startup_enabled(self) -> bool:
        """Автозапуск включён: файл в «Автозагрузке» есть (спрашиваем окно)."""
        host = self._startup_host
        if host is None:
            return False
        try:
            return bool(host.start_with_windows())
        except Exception:  # noqa: BLE001
            return False

    def _sync_startup(self) -> None:
        """Галочка показывает факт — при открытии вкладки и после отказа."""
        if self._startup_host is None:
            return
        self.chk_startup.blockSignals(True)
        self.chk_startup.setChecked(self._startup_enabled())
        self.chk_startup.blockSignals(False)

    def _admin_changed(self, state):
        host = self.host
        if host is None or not hasattr(host, "set_start_admin"):
            return
        settings = getattr(host, "config", {}).get("settings", {})
        previous = bool(settings.get("start_admin", True))
        err = host.set_start_admin(bool(state))
        if err:
            blocked = self.chk_admin.blockSignals(True)
            self.chk_admin.setChecked(previous)
            self.chk_admin.blockSignals(blocked)
        self.lbl_startup.setText(
            i18n.t("Способ автозапуска не изменён: {v0}", v0=err) if err else ""
        )

    def _startup_changed(self, state) -> None:
        """Галочка переключена: файл автозагрузки + флаг в presets.json."""
        host = self._startup_host
        if host is None:
            return
        on = state == Qt.Checked
        try:
            err = host.set_start_with_windows(on)
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {exc}"
        if err:
            self.lbl_startup.setStyleSheet(f"color: {th.WARN};")
            self.lbl_startup.setText(i18n.t("Автозапуск не изменён: {v0}", v0=err))
            self._sync_startup()      # галочка возвращается к факту, а не к нажатию
            return
        self.lbl_startup.setStyleSheet(f"color: {th.MUTED};")
        self.lbl_startup.setText(i18n.t("Автозапуск включён") if on
                                 else i18n.t("Автозапуск выключен"))

    # -- обновления: галочка и ручная проверка ------------------------------
    def _sync_updates(self) -> None:
        """Галочка — из конфига (факт), а не из памяти виджета."""
        host = self._updates_host
        if host is None:
            return
        try:
            enabled = bool((host.config.get("settings") or {}).get("check_updates", False))
        except Exception:  # noqa: BLE001
            enabled = False
        self.chk_updates.blockSignals(True)
        self.chk_updates.setChecked(enabled)
        self.chk_updates.blockSignals(False)

    def _updates_changed(self, state) -> None:
        """Галочка переключена: хранит её окно, проверка — при следующем запуске."""
        host = self._updates_host
        if host is None:
            return
        on = state == Qt.Checked
        try:
            host.set_check_updates(on)
        except Exception as exc:  # noqa: BLE001
            self.lbl_updates.setStyleSheet(f"color: {th.WARN};")
            self.lbl_updates.setText(i18n.t("Галочка не сохранена: {v0}",
                                            v0=f"{type(exc).__name__}: {exc}"))
            self._sync_updates()      # галочка возвращается к факту, а не к нажатию
            return
        self.lbl_updates.setStyleSheet(f"color: {th.MUTED};")
        self.lbl_updates.setText(i18n.t("Включено: проверю при следующем запуске.") if on
                                 else i18n.t("Выключено: приложение в сеть не ходит."))

    def _check_updates(self) -> None:
        """«Проверить сейчас»: сама проверка идёт в фоне, ответ придёт в подпись."""
        host = self._updates_host
        if host is None:
            return
        self.btn_install_update.hide()
        host.check_updates(silent=False)

    def _install_update(self) -> None:
        """Кнопка есть только у собранной версии и только когда релиз новее."""
        host = self._updates_host
        if host is None or not hasattr(host, "install_update"):
            return
        self.btn_install_update.setEnabled(False)
        try:
            host.install_update()
        finally:
            self.btn_install_update.setEnabled(True)

    def set_update_status(self, text: str, ok: bool = True, url: str = "",
                          can_update: bool = False) -> None:
        """Строка результата: сюда пишут и ручная проверка, и стартовая (тихая)."""
        self.lbl_updates.setStyleSheet(f"color: {th.MUTED if ok else th.WARN};")
        if url:
            text = f'{text} <a href="{url}">{i18n.t("скачать")}</a>'
        self.lbl_updates.setText(text)
        self.btn_install_update.setVisible(bool(can_update))

    # -- автоочистка: настройки ---------------------------------------------
    def _auto_path(self):
        import gd_rules

        return gd_rules._base_dir() / "autoclean.json"

    def _load_auto(self):
        import gd_autoclean
        import gd_profiles

        data = gd_autoclean.settings(gd_profiles._read_autoclean())
        if hasattr(self, "_allow_button"):
            self._allow_button.setEnabled(data["enabled"])
        controls = self.chk_auto, self.sp_standby, self.sp_free
        previous = [control.blockSignals(True) for control in controls]
        try:
            self.chk_auto.setChecked(bool(data.get("enabled")))
            self.sp_standby.setValue(int(data.get("standby_mb", 1024)))
            self.sp_free.setValue(int(data.get("free_mb", 1024)))
        finally:
            for control, blocked in zip(controls, previous):
                control.blockSignals(blocked)

    def _save_auto(self):
        if getattr(self.host, "_reset_running", False):
            return
        data = {
            "enabled": self.chk_auto.isChecked(),
            "standby_mb": self.sp_standby.value(),
            "free_mb": self.sp_free.value(),
        }
        if not gd_state.write_json_atomic(self._auto_path(), data):
            self._set_status(i18n.t(
                "Настройки автоочистки не сохранены: файл недоступен для записи."), ok=False)
            self._load_auto()
        elif getattr(self.host, "_autoclean", None) is not None:
            self.host._autoclean.reload()
