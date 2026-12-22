# -*- coding: utf-8 -*-
"""Gammadrilon v3 — вкладка «Питание GPU» (NVIDIA).

Чтение состояния — напрямую через nvidia-smi (без прав администратора).
Изменение лимита мощности — через elevated-хелпер (`GpuClient`).

Таймера «подтвердите изменение за 12 с» здесь больше нет (живой разбор
12.10.2026): он откатывал лимит тому, кто применил его не из вкладки —
горячей клавише, трею, палитре, правилам и локальному API, — а подтверждать
там некому, поэтому переключатель производительности работал «в никуда».
Теперь применённый лимит держится до кнопки «Вернуть как было», до выхода из
приложения (если снята галочка «не возвращать лимит при выходе») или до
следующего применения. План старта (`settings.gpu_auto_pl`) пишется сразу по
факту применения — «неподтверждённых» значений больше не бывает.

План — «какой лимит должен быть на карте» — сверяется с фактом не только на
старте, но и всю сессию (`check_drift`, зовёт main.py на тике статусбара): сон,
TDR и сброс драйвера возвращают номинал молча, а приложение об этом молчать не
должно. Галочка «применять лимит при запуске» отвечает только за старт —
драйвер внутри сессии приложение трогает лишь по явному действию.
"""
from __future__ import annotations

import os
import sys
import time

# --- PyQt5 и не-ASCII путь (как в main.py) ---------------------------------
try:
    import sysconfig as _sysconfig

    _site = _sysconfig.get_paths().get("purelib", "")
    _qt_plugins = os.path.join(_site, "PyQt5", "Qt5", "plugins")
    if _site and not _site.isascii() and os.path.isdir(_qt_plugins):
        os.environ.setdefault("QT_PLUGIN_PATH", _qt_plugins)
except Exception:  # noqa: BLE001
    pass

from PyQt5.QtCore import Qt, QTimer, pyqtSignal  # noqa: E402
from PyQt5.QtWidgets import (  # noqa: E402
    QButtonGroup,
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import gd_bg  # noqa: E402
import gd_history  # noqa: E402
from gd_history_ui import HistoryChart  # noqa: E402
import gd_devices  # noqa: E402
import gd_gpu  # noqa: E402
import gd_paths  # noqa: E402
import gd_state  # noqa: E402
import gd_theme as th  # noqa: E402
import gd_i18n as i18n  # noqa: E402
from gd_power_ui import make_card  # noqa: E402

PROFILE_ORDER = ("quiet", "default", "game", "max")

#: Известные «перебиватели» лимита мощности: префикс имени процесса → подпись.
_CONFLICT_PROGRAMS = (
    ("msiafterburner", "MSI Afterburner"),
    ("evgaprecision", "EVGA Precision"),
    ("precisionx", "EVGA Precision"),
    ("gputweak", "ASUS GPU Tweak"),
    ("aorusengine", "Gigabyte AORUS Engine"),
    ("firestorm", "Zotac FireStorm"),
)


def _presets_path() -> str:
    """presets.json из gd_paths: портативно — рядом, иначе в ProgramData.

    Нужен только standalone-окну: вкладка внутри main.py получает config и
    save_fn от приложения и файл не трогает.
    """
    return str(gd_paths.config_path())


def _read_setting_file(key: str, default=None):
    """Настройка из presets.json. Нет файла или ключа — честный default."""
    try:
        import json

        with open(_presets_path(), encoding="utf-8") as fh:
            data = json.load(fh)
        return (data.get("settings") or {}).get(key, default)
    except Exception:  # noqa: BLE001 — файла нет или он битый
        return default


def _write_setting_file(key: str, value) -> bool:
    """Записать настройку в presets.json (нужно standalone-окну) — атомарно.

    Тем же способом, что главное окно: обрыв записи не оставит обрезанный
    presets.json. Битый или занятый файл не затираем (пусть решает главное
    окно со своим восстановлением) — честный False. Файла ещё нет — создаём
    минимальный: главное окно дополнит его при следующем старте.
    """
    import json

    path = _presets_path()
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            return False
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError):
        return False
    if not isinstance(data.get("settings"), (dict, type(None))):
        return False
    data.setdefault("settings", {})[key] = value
    return gd_state.write_json_atomic(path, data, indent=4)


def _read_keep_flag_file() -> bool:
    """Настройка «не возвращать лимит при выходе» из файла. Нет файла — включена."""
    return bool(_read_setting_file("gpu_keep_on_exit", True))


def _write_keep_flag_file(on: bool) -> bool:
    return _write_setting_file("gpu_keep_on_exit", bool(on))


def mutation_busy(page):
    return (getattr(page, "_resetting", False) or getattr(page, "_change_locked", False)
            or getattr(page, "_mutating", False) or bool(getattr(page, "_want_profile", None))
            or gd_bg.is_running(getattr(page, "_apply_worker", None))
            or gd_bg.is_running(getattr(page, "_restore_worker", None)))


def _take_request(page):
    request = getattr(page, "_profile_request", None)
    page._profile_request = None
    return request or (None, False)


def _reject_probe(page):
    callback, _ = _take_request(page)
    if callback is not None:
        callback({"ok": False, "error": i18n.t("Операция не начата: занято или нет данных.")})


def _note_failure(page, error: str = "", *, category: str | None = None) -> None:
    """Запомнить причину отказа для плитки на главном (текст может быть пустым)."""
    import gd_gpu_reason

    page._last_failure = gd_gpu_reason.describe(
        error, category=category, conflict=getattr(page, "conflict", None))


def _clear_failure(page) -> None:
    page._last_failure = None


def _submit_change(page, payload, update):
    callback, background = _take_request(page)
    page._mutating = True

    def done(response):
        page._mutating = False
        gd_devices.finish(response, update, callback)

    worker = gd_bg.submit(lambda: gd_devices.perform("gpu", page.client, payload, background=background),
                          done, parent=page)
    if worker is None:
        page._mutating = False
        page._profile_request = callback, background
    return worker


class GpuWidget(QWidget):
    #: итог применения профиля: (имя профиля, получилось ли). Плитка на
    #: главном экране подсвечивает профиль только по подтверждению.
    profile_result = pyqtSignal(str, bool)

    def __init__(self, standalone: bool = False, config: dict | None = None,
                 save_fn=None):
        super().__init__()
        self.setObjectName("PanelRoot")
        self._standalone = standalone
        if standalone:
            self.setWindowTitle(i18n.t("Gammadrilon — Питание GPU"))
            self.resize(470, 680)

        self.client = gd_gpu.GpuClient()
        self._state = None
        self._pl_dirty = False        # на слайдере — цель пользователя, ещё не применённая
        self._active_profile = None   # имя применённого профиля (для трея/палитры)
        self._apply_worker = None     # фоновое применение лимита (UAC + nvidia-smi)
        self._probe_worker = None     # фоновое чтение состояния при пустых метриках
        self._want_profile = None     # профиль, ждущий состояния драйвера
        self._restore_worker = None   # фоновый откат
        self._resetting = False
        self._pre_apply_pl = None     # лимит до применения — для записи «было → стало»
        self._autostart_checked = False   # проверка автолимита при запуске — один раз
        # Сверка факта с планом внутри сессии (сон, TDR, сброс драйвера):
        self._drift_ready = False     # молчит, пока стартовая проверка не отработала
        self._drift_reported = None   # план, о слетевшем значении которого уже сказали
        self._drift_mute = 0.0        # тишина после своего применения: кэш метрик стареет
        self._last_failure = None     # причина последнего отказа для плитки на главной

        # Настройка «не возвращать лимит при выходе» (settings.gpu_keep_on_exit):
        # config и save_fn передаёт main.py, standalone-окно пишет файл само.
        self._config = config
        self._save_fn = save_fn
        self._keep_on_exit = self._read_keep_on_exit()

        self._build()

        self._sensor_timer = QTimer(self)
        self._sensor_timer.timeout.connect(self._tick)

        if standalone:
            self.activate()

    # -- активация (ленивая вкладка) ---------------------------------------
    def activate(self):
        self._tick()
        self._sensor_timer.start(1000)

    def deactivate(self):
        self._sensor_timer.stop()
        # Приостановка только чтения: применённый лимит живёт на карте и никуда
        # не пропадает — откатывать его при уходе с вкладки больше нечего.

    # -- настройка «не возвращать лимит при выходе» -------------------------
    def _read_keep_on_exit(self) -> bool:
        """Настройка settings.gpu_keep_on_exit. По умолчанию — включена."""
        if self._config is not None:
            try:
                settings = self._config.get("settings") or {}
                return bool(settings.get("gpu_keep_on_exit", True))
            except Exception:  # noqa: BLE001
                return True
        return _read_keep_flag_file()

    def keep_on_exit(self) -> bool:
        """Оставлять ли лимит после выхода приложения (спрашивает main.py)."""
        return bool(self._keep_on_exit)

    def _on_keep_on_exit(self, state):
        """Галочка переключена: пишем настройку и сообщаем её хелперу.

        Хелперу — только в уже живую сессию (`call_existing`): поднимать UAC
        ради галочки нельзя, поэтому при её переключении до первого применения
        флаг уйдёт вместе с командой apply.
        """
        self._keep_on_exit = state == Qt.Checked
        saved = True
        if self._config is not None:
            try:
                self._config.setdefault("settings", {})["gpu_keep_on_exit"] = self._keep_on_exit
                if self._save_fn is not None:
                    saved = self._save_fn(self._config) is not False
            except Exception:  # noqa: BLE001
                saved = False
        else:
            saved = _write_keep_flag_file(self._keep_on_exit)

        on = self._keep_on_exit

        def notify_helper():
            if not self.client.has_session():
                return None
            return self.client.call_existing({"v": 1, "cmd": "keep", "on": on}, timeout=5.0)

        def keep_notified(response):
            if response is not None and not response.get("ok") and on == self._keep_on_exit:
                self._set_status(i18n.t("Помощник не подтвердил настройку: {v0}",
                                        v0=response.get("error") or ""), ok=False)

        gd_bg.submit(
            notify_helper, keep_notified,
            parent=self,
        )
        self._set_status(
            (i18n.t("Лимит останется после выхода приложения.") if on
             else i18n.t("Лимит вернётся к исходному при выходе приложения."))
            if saved else i18n.t("Настройка не сохранена: файл настроек недоступен для записи."),
            ok=saved,
        )

    # -- настройка «применять лимит при запуске» ----------------------------
    def _apply_on_start(self) -> bool:
        """Настройка settings.gpu_apply_on_start. По умолчанию — выключена."""
        if self._config is not None:
            try:
                settings = self._config.get("settings") or {}
                return bool(settings.get("gpu_apply_on_start", False))
            except Exception:  # noqa: BLE001
                return False
        return bool(_read_setting_file("gpu_apply_on_start", False))

    def _on_autostart_changed(self, state):
        """Галочка переключена: пишем настройку (UAC и хелпер здесь не нужны).

        Возврат лимита делает `ensure_autostart_pl` при следующем запуске —
        поднимать UAC ради галочки нельзя (как и у «не возвращать при выходе»).
        """
        on = state == Qt.Checked
        saved = True
        if self._config is not None:
            try:
                self._config.setdefault("settings", {})["gpu_apply_on_start"] = on
                if self._save_fn is not None:
                    self._save_fn(self._config)
            except Exception:  # noqa: BLE001
                pass
        else:
            saved = _write_setting_file("gpu_apply_on_start", on)
        self._set_status(
            (i18n.t("Лимит вернётся при запуске приложения.") if on
             else i18n.t("Лимит не будет применяться при запуске."))
            if saved else i18n.t("Настройка не сохранена: файл настроек недоступен для записи."),
            ok=saved,
        )

    # -- построение --------------------------------------------------------
    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(*th.PAGE_MARGINS)
        root.setSpacing(th.PAGE_SPACING)

        head = QHBoxLayout()
        title = QLabel(i18n.t("Питание GPU"))
        title.setObjectName("Title")
        title.setVisible(self._standalone)
        head.addWidget(title)
        head.addStretch(1)
        self.lbl_gpu = QLabel("—")
        self.lbl_gpu.setObjectName("Hint")
        head.addWidget(self.lbl_gpu)
        root.addLayout(head)

        # Доступность GPU и конфликт с вендорским софтом определяются в фоне:
        # nvidia-smi (timeout 6 с) и psutil.process_iter в GUI-потоке давали паузу.
        import gd_metrics

        self._pending_gpu_probe = gd_metrics.gpu() is None and not gd_metrics.gpu_unavailable()
        self.conflict = None
        self._gpu_warn = QLabel("")
        self._gpu_warn.setObjectName("Hint")
        self._gpu_warn.setWordWrap(True)
        self._gpu_warn.setVisible(False)
        root.addWidget(self._gpu_warn)
        self._conflict_note = QLabel("")
        self._conflict_note.setObjectName("Hint")
        self._conflict_note.setWordWrap(True)
        self._conflict_note.setVisible(False)
        root.addWidget(self._conflict_note)
        self._conflict_worker = gd_bg.submit(self._detect_conflict, self._conflict_done, parent=self)

        # --- профиль ---
        card, lay = make_card(
            i18n.t("ПРОФИЛЬ GPU"),
            i18n.t("Профиль — ярлык над слайдером лимита, а не отдельная настройка: «Тихий» — 150 Вт, «Дефолт» — номинал, «Игровой» — 93 % максимума, «Макс» — максимум драйвера."),
        )
        row = QHBoxLayout()
        row.setSpacing(8)
        self.profile_group = QButtonGroup(self)
        self.profile_btns = {}
        for pid in PROFILE_ORDER:
            b = QPushButton(i18n.t(gd_gpu.GPU_PROFILES[pid]["label"]))
            b.setObjectName("Segment")
            b.setCheckable(True)
            b.clicked.connect(lambda _=False, p=pid: self._ui_profile(p))
            self.profile_group.addButton(b)
            self.profile_btns[pid] = b
            row.addWidget(b)
        lay.addLayout(row)
        self.profile_desc = QLabel(i18n.t("Профиль не применён."))
        self.profile_desc.setObjectName("Hint")
        self.profile_desc.setWordWrap(True)
        lay.addWidget(self.profile_desc)
        root.addWidget(card)

        # --- сейчас ---
        card2, lay2 = make_card(
            i18n.t("СЕЙЧАС"),
            i18n.t("Температура, частота, лимит мощности и загрузка — прямо из драйвера (nvidia-smi), без прав администратора."),
        )
        metrics = QHBoxLayout()
        metrics.setSpacing(th.SPACE_L)
        self.lbl_temp = QLabel("—")
        self.lbl_clk = QLabel("—")
        self.lbl_pl = QLabel("—")
        self.lbl_util = QLabel("—")
        for lbl, cap in ((self.lbl_temp, i18n.t("температура")), (self.lbl_clk, i18n.t("частота")),
                         (self.lbl_pl, i18n.t("лимит")), (self.lbl_util, i18n.t("загрузка"))):
            col = QVBoxLayout()
            col.setSpacing(th.SPACE_XS)
            lbl.setObjectName("SensorValue")
            c = QLabel(cap)
            c.setObjectName("Hint")
            col.addWidget(lbl)
            col.addWidget(c)
            metrics.addLayout(col, 1)
        lay2.addLayout(metrics)
        self.lbl_mem = QLabel("—")
        self.lbl_mem.setObjectName("Hint")
        lay2.addWidget(self.lbl_mem)
        root.addWidget(card2)

        # --- история за 5 минут: нагрузка и температура GPU ---
        card_hist, lay_hist = make_card(
            i18n.t("ИСТОРИЯ GPU — 5 МИНУТ"),
            i18n.t("Графики строятся по фоновым замерам драйвера за последние 5 минут. Нет датчика или GPU не отвечает — линии нет, это не нулевая температура."),
        )
        self.lbl_hist_load = QLabel("—")
        self.lbl_hist_load.setObjectName("Value")
        self.chart_gpu_load = HistoryChart(gd_history.GPU_LOAD, 100.0)
        row_hist_load = QHBoxLayout()
        row_hist_load.addWidget(QLabel(i18n.t("Загрузка GPU")))
        row_hist_load.addStretch(1)
        row_hist_load.addWidget(self.lbl_hist_load)
        lay_hist.addLayout(row_hist_load)
        lay_hist.addWidget(self.chart_gpu_load)
        self.lbl_hist_temp = QLabel("—")
        self.lbl_hist_temp.setObjectName("Value")
        self.chart_gpu_temp = HistoryChart(gd_history.GPU_TEMP, 110.0)
        row_hist_temp = QHBoxLayout()
        row_hist_temp.addWidget(QLabel(i18n.t("Температура GPU")))
        row_hist_temp.addStretch(1)
        row_hist_temp.addWidget(self.lbl_hist_temp)
        lay_hist.addLayout(row_hist_temp)
        lay_hist.addWidget(self.chart_gpu_temp)
        root.addWidget(card_hist)

        # --- лимит мощности ---
        card3, lay3 = make_card(
            i18n.t("ЛИМИТ МОЩНОСТИ"),
            i18n.t("Лимит ставится с правами администратора: при первом применении Windows спросит UAC. Держится до кнопки «Вернуть как было» или до закрытия приложения (см. галочку ниже)."),
        )
        self.lbl_range = QLabel("—")
        self.lbl_range.setObjectName("Hint")
        self.lbl_range.setWordWrap(True)
        lay3.addWidget(self.lbl_range)

        srow = QHBoxLayout()
        srow.setSpacing(12)
        self.sl_pl = QSlider(Qt.Horizontal)
        self.sl_pl.setAccessibleName(i18n.t("Лимит мощности"))
        self.sl_pl.setRange(100, 366)
        self.lbl_pl_val = QLabel("—")
        self.lbl_pl_val.setObjectName("Value")
        srow.addWidget(self.sl_pl, 1)
        srow.addWidget(self.lbl_pl_val)
        lay3.addLayout(srow)
        self.sl_pl.valueChanged.connect(self._on_slider)

        brow = QHBoxLayout()
        brow.setSpacing(8)
        self.btn_apply = QPushButton(i18n.t("Применить"))
        self.btn_apply.setObjectName("PrimaryButton")
        self.btn_apply.clicked.connect(self._on_apply)
        brow.addWidget(self.btn_apply)
        lay3.addLayout(brow)

        self.chk_keep = QCheckBox(i18n.t("Не возвращать лимит при выходе приложения"))
        self.chk_keep.setChecked(self._keep_on_exit)
        self.chk_keep.stateChanged.connect(self._on_keep_on_exit)
        lay3.addWidget(self.chk_keep)
        keep_hint = QLabel(i18n.t("Стоит — лимит остаётся на карте после закрытия (до перезагрузки или кнопки «Вернуть как было»). Снята — при закрытии возвращается к исходному."))
        keep_hint.setObjectName("Hint")
        keep_hint.setWordWrap(True)
        lay3.addWidget(keep_hint)

        self.chk_autostart = QCheckBox(i18n.t("Применять лимит при запуске"))
        self.chk_autostart.setChecked(self._apply_on_start())
        self.chk_autostart.stateChanged.connect(self._on_autostart_changed)
        lay3.addWidget(self.chk_autostart)
        autostart_hint = QLabel(i18n.t("Стоит — при запуске Gammadrilon вернёт лимит к последнему значению (спросит права администратора). Снята — приложение только скажет, что лимит слетел."))
        autostart_hint.setObjectName("Hint")
        autostart_hint.setWordWrap(True)
        lay3.addWidget(autostart_hint)

        root.addWidget(card3)

        self.btn_restore = QPushButton(i18n.t("Вернуть как было"))
        self.btn_restore.setObjectName("Segment")
        self.btn_restore.clicked.connect(self._ui_restore)
        root.addWidget(self.btn_restore)

        root.addStretch(1)
        self.bottom_status = QLabel("")
        self.bottom_status.setObjectName("Hint")
        self.bottom_status.setWordWrap(True)
        root.addWidget(self.bottom_status)

    def _detect_conflict(self) -> str | None:
        """MSI Afterburner, EVGA Precision, GPU Tweak и др. — «перебиватели» лимита."""
        try:
            import psutil

            names = {p.info.get("name", "").lower().replace(" ", "") for p in psutil.process_iter(["name"])}
        except Exception:  # noqa: BLE001
            return None
        for prefix, label in _CONFLICT_PROGRAMS:
            if any(n.startswith(prefix) for n in names):
                return label
        return None

    def _conflict_done(self, name) -> None:
        """Показать предупреждение о вендорском софте (проверка шла в фоне)."""
        if not name:
            return
        self.conflict = name
        try:
            self._conflict_note.setText(i18n.t(
                "Обнаружен {v0}: он тоже управляет лимитом мощности и частотами. Ярлыками пользоваться не стоит — меняйте лимит вручную и следите, чтобы значения не «перебивались».",
                v0=name))
            self._conflict_note.setVisible(True)
        except RuntimeError:      # виджет уже удалён
            pass

    def _set_controls_enabled(self, on: bool) -> None:
        """Включить/заблокировать управление лимитом (например, GPU недоступен)."""
        for btn in getattr(self, "profile_btns", {}).values():
            btn.setEnabled(on)
        for attr in ("sl_pl", "btn_apply", "btn_restore", "chk_keep"):
            w = getattr(self, attr, None)
            if w is not None:
                w.setEnabled(on)

    # -- обновление --------------------------------------------------------
    def _tick(self):
        import gd_metrics

        info = gd_metrics.gpu_status()
        st = info["state"]
        if not info["available"]:
            self.lbl_gpu.setText(i18n.t("GPU не отвечает"))
            age = info["age"]
            self._gpu_warn.setText(
                i18n.t("Последние данные GPU получены {v0:.0f} с назад.", v0=age)
                if age is not None else self._gpu_absent_note())
            self._gpu_warn.setVisible(True)
            self._set_controls_enabled(False)
            self._gpu_stale = True
            for label in (self.lbl_temp, self.lbl_clk, self.lbl_pl, self.lbl_util, self.lbl_mem):
                label.setText("—")
            for attr in ("lbl_hist_load", "lbl_hist_temp"):
                label = getattr(self, attr, None)
                if label is not None:
                    label.setText("—")
            for attr in ("chart_gpu_load", "chart_gpu_temp"):
                chart = getattr(self, attr, None)
                if chart is not None:
                    chart.refresh()
            return
        if info["stale"]:
            self._gpu_warn.setText(i18n.t("Данные GPU устарели: {v0:.0f} с.", v0=info["age"] or 0))
            self._gpu_warn.setVisible(True)
            self._set_controls_enabled(False)
        elif getattr(self, "_gpu_stale", False):
            self._gpu_warn.setVisible(False)
            self._set_controls_enabled(True)
        self._gpu_stale = bool(info["stale"])
        if self._pending_gpu_probe:
            self._pending_gpu_probe = False      # первый ответ пришёл — вкладка живая
            if not info["stale"]:
                self._gpu_warn.setVisible(False)
        self._state = st
        self.lbl_gpu.setText(st.get("name") or "")
        temp = st.get("temp")
        self.lbl_temp.setText(f"{temp:.0f} °C" if temp is not None else "—")
        clock = st.get("clock")
        self.lbl_clk.setText(i18n.t("{v0:.0f} МГц", v0=clock) if clock is not None else "—")
        # границы мощности не всегда приходят вместе с текущей: NVML и разбор
        # nvidia-smi допускают None, и f-строка с :.0f падала бы на каждом тике
        pl = st.get("pl")
        pl_max = st.get("pl_max")
        if pl is None:
            self.lbl_pl.setText("—")
        elif pl_max is None:
            self.lbl_pl.setText(i18n.t("{v0:.0f} Вт", v0=pl))
        else:
            self.lbl_pl.setText(i18n.t("{v0:.0f}/{v1:.0f} Вт", v0=pl, v1=pl_max))
        util = st.get("util")
        self.lbl_util.setText(f"{util:.0f} %" if util is not None else "—")
        hist_load = gd_history.latest(gd_history.GPU_LOAD)
        hist_temp = gd_history.latest(gd_history.GPU_TEMP)
        lbl = getattr(self, "lbl_hist_load", None)
        if lbl is not None:
            lbl.setText(
                f"{hist_load[1]:.0f}%" if hist_load is not None
                else (f"{util:.0f}%" if util is not None else "—"))
        lbl = getattr(self, "lbl_hist_temp", None)
        if lbl is not None:
            lbl.setText(
                f"{hist_temp[1]:.0f}°C" if hist_temp is not None
                else (f"{temp:.0f}°C" if temp is not None else "—"))
        for attr in ("chart_gpu_load", "chart_gpu_temp"):
            chart = getattr(self, attr, None)
            if chart is not None:
                chart.refresh()
        mem = ""
        clock_mem = st.get("clock_mem")
        if clock_mem:
            mem = i18n.t("память {v0:.0f} МГц", v0=clock_mem)
        mem_used, mem_total = st.get("mem_used"), st.get("mem_total")
        if mem_used and mem_total:
            mem += ("  ·  " if mem else "") + i18n.t("VRAM {v0:.1f}/{v1:.1f} ГБ",
                                                      v0=mem_used / 1024,
                                                      v1=mem_total / 1024)
        self.lbl_mem.setText(mem or "—")

        pl_min = st.get("pl_min")
        if pl_min is not None and pl_max is not None:
            self.sl_pl.blockSignals(True)   # смена диапазона — не действие пользователя
            self.sl_pl.setRange(int(pl_min), int(pl_max))
            self.sl_pl.blockSignals(False)
        # Слайдер переписываем, только когда он показывает состояние карты, а не
        # цель пользователя: иначе тик раз в секунду возвращал «ползунок на 300»
        # (живой разбор 12.10.2026) — сдвинутое значение не доживало до «Применить».
        if (not self._pl_dirty and not self.sl_pl.isSliderDown()
                and pl is not None):
            self.sl_pl.blockSignals(True)
            self.sl_pl.setValue(int(pl))
            self.sl_pl.blockSignals(False)
        self.lbl_pl_val.setText(i18n.t("{v0} Вт", v0=self.sl_pl.value()))
        self._update_range_label()

    def _update_range_label(self):
        st = self._state
        if not st:
            return
        cur = st.get("pl")
        nom = st.get("pl_default")
        lo, hi = st.get("pl_min"), st.get("pl_max")
        # каждую часть показываем только если драйвер её сообщил
        parts = []
        if nom is not None:
            parts.append(i18n.t("Номинал {v0:.0f} Вт", v0=nom))
        if lo is not None and hi is not None:
            parts.append(i18n.t("диапазон {v1:.0f}–{v2:.0f} Вт", v1=lo, v2=hi))
        if cur is not None:
            parts.append(i18n.t("сейчас {v3:.0f} Вт", v3=cur))
        self.lbl_range.setText(" · ".join(parts) if parts else "")
        # без границ ползунок и профили бесполезны: не обещаем управление,
        # которого нет (номинал может отсутствовать отдельно от границ)
        has_range = lo is not None and hi is not None
        self.sl_pl.setEnabled(has_range)
        self.btn_apply.setEnabled(has_range)
        for button in getattr(self, "profile_btns", {}).values():
            button.setEnabled(has_range)

    def _on_slider(self, value):
        """Сдвиг слайдера — цель пользователя, а не состояние карты.

        Живой разбор 12.10.2026 («ползунок сам возвращается на 300»): тик метрик
        раз в секунду переписывал слайдер значением драйвера, пока изменение не
        применено, — сдвинутое значение не доживало до кнопки «Применить», а в
        журнал уходило применение прежних 300 Вт (то есть «ничего не менялось»).
        Теперь цель держится до применения (`_pl_dirty`), а не до опроса.
        """
        self._pl_dirty = True
        self.lbl_pl_val.setText(i18n.t("{v0} Вт", v0=value))

    def _tick_later(self, delay_ms: int = 800) -> None:
        """Обновить показания после операции: пусть кэш метрик пере-снимет GPU."""
        import gd_metrics

        gd_metrics.refresh_now("gpu")
        QTimer.singleShot(delay_ms, self._tick)

    # -- действия ----------------------------------------------------------
    def _on_profile(self, name):
        import gd_metrics

        if mutation_busy(self) or name not in gd_gpu.GPU_PROFILES:
            if mutation_busy(self):
                _note_failure(self, category="busy")
            return False
        _clear_failure(self)
        st = self._state or gd_metrics.gpu()
        if not st:
            # Метрик на старте ещё нет. Раньше клик молча ничего не делал; теперь
            # состояние читается в фоне: `nvidia-smi` без NVML ждёт до 8 секунд,
            # и держать его в GUI-потоке нельзя. Ответ придёт в _profile_from_state.
            gd_metrics.refresh_now("gpu")
            if gd_bg.is_running(self._probe_worker):
                _note_failure(self, category="busy")
                return False        # уже спрашиваем драйвер — второй клик не нужен
            self._want_profile = name
            self._probe_worker = gd_bg.submit(gd_gpu.read_state,
                                              self._profile_from_state, parent=self)
            if self._probe_worker is None:
                self._want_profile = None
                _note_failure(self, category="busy")
                return False
            self.profile_desc.setText(i18n.t("Читаю состояние видеокарты…"))
            return True
        return self._apply_profile_state(st, name)

    def _profile_from_state(self, st):
        """Пришло состояние драйвера из фона: применяем отложенный профиль."""
        name, self._want_profile = self._want_profile, None
        if not name:
            return
        if not isinstance(st, dict) or not st:
            _note_failure(self, i18n.t("Видеокарта не ответила: профиль не применён."),
                          category="driver")
            self._set_status(i18n.t("Видеокарта не ответила: профиль не применён."), ok=False)
            self.profile_result.emit(name, False)
            _reject_probe(self)
            return
        if not self._apply_profile_state(st, name):
            _reject_probe(self)

    def _apply_profile_state(self, st, name) -> bool:
        # границы — отдельная возможность драйвера: без обеих профиль не считаем
        target = (gd_gpu.profile_target(st, name)
                  if st.get("pl_min") is not None and st.get("pl_max") is not None else {})
        pl = target.get("pl")
        if pl is None:
            _note_failure(self, i18n.t("Драйвер не сообщил границы лимита: профиль не применён."),
                          category="driver")
            self._set_status(i18n.t("Драйвер не сообщил границы лимита: профиль не применён."),
                             ok=False)
            self.profile_result.emit(name, False)
            return False
        self.sl_pl.setValue(int(pl))
        self.profile_desc.setText(
            i18n.t("Профиль «{v0}» → лимит {v1} Вт. Применяю…", v0=i18n.t(gd_gpu.GPU_PROFILES[name]['label']), v1=pl)
        )
        started = self._apply({"pl": pl}, profile_name=name)
        if started is False:
            self.profile_result.emit(name, False)
        return started

    def _on_apply(self):
        if mutation_busy(self):
            return
        self._source = "UI"
        self._apply({"pl": self.sl_pl.value()})

    def _ui_profile(self, name: str):
        """Клик по профилю в вкладке: источник — UI, а не трей/агент."""
        if mutation_busy(self):
            return
        self._source = "UI"
        self._on_profile(name)

    def _gpu_absent_note(self) -> str:
        """Почему вкладка пуста: NVIDIA нет или nvidia-smi недоступен.

        Для AMD/Intel называем найденный адаптер: пустая вкладка без имени
        выглядит как поломка, а «только мониторинг» — понятное состояние.
        """
        import gd_gpu

        base = i18n.t(
            "NVIDIA GPU или nvidia-smi не найдены. Управление лимитом мощности недоступно."
        )
        info = gd_gpu.adapter_info()
        if info:
            return i18n.t("{v0} Найден адаптер: {v1} — только мониторинг.",
                          v0=base, v1=info["name"])
        return base

    def _apply(self, payload: dict, profile_name=None, autostart: bool = False):
        if mutation_busy(self):
            _note_failure(self, category="busy")
            return False
        _clear_failure(self)
        self.btn_apply.setEnabled(False)
        self.profile_desc.setText(i18n.t("Применяю…"))
        request = {"v": 1, "cmd": "apply", "keep_on_exit": self._keep_on_exit, **payload}
        self._apply_worker = _submit_change(
            self, request, lambda resp: self._apply_done(resp, payload, profile_name, autostart=autostart))
        if self._apply_worker is None:
            self.btn_apply.setEnabled(True)
            _note_failure(self, category="busy")
            return False
        return True

    def _apply_done(self, resp, payload: dict, profile_name, autostart: bool = False):
        self.btn_apply.setEnabled(True)
        ok = bool(resp.get("ok"))
        if ok:
            _clear_failure(self)
        else:
            _note_failure(self, resp.get("error") or "")
        if profile_name:
            # плитка узнаёт итог только отсюда: «запустил задачу» ≠ «применилось»
            self.profile_result.emit(profile_name, ok)
        if resp.get("ok") is None and "ok" in resp:
            self._set_status(resp.get("error") or i18n.t("Результат операции GPU неизвестен. {v0}", v0=""),
                             ok=False)
            self.profile_desc.setText(i18n.t("Изменение GPU не подтверждено."))
            self._tick_later()
            return
        if not resp.get("ok"):
            self._set_status(i18n.t("Драйвер не принял изменение: {v0}", v0=resp.get('error')), ok=False)
            self.profile_desc.setText(i18n.t("Изменение не применено."))
            return
        self._pl_dirty = False       # цель пользователя теперь на карте
        self._active_profile = profile_name
        self._pre_apply_pl = (resp.get("before") or {}).get("pl")
        self._state = resp.get("after") or self._state
        # Лимит применён и держится: подтверждать нечего, а план старта — это и
        # есть применённое значение (раньше он ждал «Оставить», и место на карте
        # занимало значение, которого через 12 с не становилось).
        self._remember_plan(payload["pl"])
        # общий кэш метрик ещё показывает прежнее значение (nvidia-smi читается по
        # TTL) — свою сверку факта с планом на это время глушим
        self._drift_mute = time.monotonic() + 12.0
        self._drift_reported = None
        if autostart:
            self.profile_desc.setText(i18n.t("Лимит {v0} Вт возвращён при запуске.", v0=payload['pl']))
            self._set_status(
                i18n.t("Лимит {v0} Вт возвращён при запуске (настройка «применять при запуске»).",
                       v0=payload['pl']),
                ok=True, color=th.ACCENT)
            why = i18n.t("запуск приложения")
        else:
            self.profile_desc.setText(i18n.t("Лимит {v0} Вт применён.", v0=payload['pl']))
            self._set_status(i18n.t("Применено: лимит {v0} Вт.", v0=payload['pl']),
                             ok=True, color=th.ACCENT)
            why = i18n.t("лимит мощности GPU")
        self._journal("gpu_pl", i18n.t("{v0} Вт", v0=payload['pl']),
                      before=self._pre_apply_pl, after=payload["pl"], why=why, verified=resp)
        self._tick_later()

    def _restore_async(self, on_done):
        self._restore_worker = _submit_change(self, {"v": 1, "cmd": "restore"}, on_done)
        return self._restore_worker is not None

    def _ui_restore(self):
        """Клик «Вернуть исходный лимит» в вкладке: источник — UI."""
        if mutation_busy(self):
            return
        self._source = "UI"
        self._on_restore()

    def _on_restore(self):
        if mutation_busy(self):
            return False
        self.btn_restore.setEnabled(False)
        self._set_status(i18n.t("Возвращаю исходный лимит…"), ok=True)
        if not self._restore_async(self._restore_done):
            self.btn_restore.setEnabled(True)
            return False
        return True

    def _restore_done(self, resp):
        self.btn_restore.setEnabled(True)
        if resp.get("ok"):
            self._pl_dirty = False
            self._remember_plan(None)    # лимит возвращён к исходному — плана нет
            _clear_failure(self)
            # плана больше нет: сверять нечего, а кэш метрик ещё показывает старый
            # лимит — прежний доклад о слетевшем плане снимаем
            self._drift_mute = time.monotonic() + 12.0
            self._drift_reported = None
            self._set_status(i18n.t("Исходный лимит возвращён."), ok=True)
            self.profile_desc.setText(i18n.t("Профиль не применён."))
            self._active_profile = None
            self._state = resp.get("after") or self._state
            self._journal("restore", i18n.t("лимит GPU"), why=i18n.t("возврат исходного лимита"), verified=resp)
            self.profile_group.setExclusive(False)
            for b in self.profile_btns.values():
                b.setChecked(False)
            self.profile_group.setExclusive(True)
        elif resp.get("ok") is None and "ok" in resp:
            self._set_status(resp.get("error") or i18n.t("Результат операции GPU неизвестен. {v0}", v0=""),
                             ok=False)
        else:
            self._set_status(i18n.t("Откат GPU не подтверждён: {v0}", v0=resp.get('error')), ok=False)
        self._tick_later()

    def _set_status(self, text: str, ok: bool = True, color: str | None = None):
        self.bottom_status.setStyleSheet(f"color: {color or (th.MUTED if ok else th.WARN)};")
        self.bottom_status.setText(text)
        self._reveal_status()

    def _reveal_status(self) -> None:
        """Прокрутить страницу к строке статуса.

        Замер `_tmp_gpu_fold.py` (живой разбор 12.10.2026): в компактном окне
        910×700 строка статуса стоит на y=637 при высоте вьюпорта 640 — то есть
        «Применено: лимит 212 Вт.» уходило за нижнюю границу, и результат нажатия
        читался только по тосту. Страница прокручивается вниз ровно настолько,
        чтобы статус был виден целиком.
        """
        try:
            from PyQt5.QtWidgets import QScrollArea

            parent = self.parentWidget()
            while parent is not None and not isinstance(parent, QScrollArea):
                parent = parent.parentWidget()
            if parent is not None:
                parent.ensureWidgetVisible(self.bottom_status, 0, 8)
        except Exception:  # noqa: BLE001
            pass

    def _journal(self, kind: str, target: str, before=None, after=None, why: str = "",
                 toast: tuple | None = None, verified=None):
        """Строка в журнал + тост.

        `toast=(текст, вид)` — когда тост должен отличаться от общей подписи
        «Питание GPU: …» (например, предупреждение о слетевшем лимите).
        """
        try:
            import gd_journal

            source = getattr(self, "_source", "UI")
            if verified is not None:
                gd_devices.record(self, "gpu", verified, target, source, restore=kind == "restore")
            else:
                gd_journal.record(kind, target, before, after, why=why, source=source, reversible=False)
            import gd_toast

            text, tone = toast if toast else (
                i18n.t("toast.gpu", target=target),
                "info" if str(kind).startswith("restore") else "ok")
            gd_toast.show_toast(text, tone)
        except Exception:  # noqa: BLE001
            pass

    # -- внешнее управление (трей, палитра команд) --------------------------
    def set_resetting(self, resetting: bool) -> None:
        self._resetting = resetting
        if resetting:
            name, self._want_profile = self._want_profile, None
            if name:
                _note_failure(self, category="busy")
                self.profile_result.emit(name, False)
                _reject_probe(self)

    def profile_failure(self) -> dict | None:
        """Последний отказ применения профиля: категория, короткая причина, detail."""
        failure = getattr(self, "_last_failure", None)
        return dict(failure) if isinstance(failure, dict) else None

    def reset_completed(self) -> None:
        self._active_profile = None
        self._pl_dirty = False
        self._remember_plan(None)
        self._drift_mute = time.monotonic() + 12.0
        self._drift_reported = None
        self._last_failure = None
        self.profile_desc.setText(i18n.t("Профиль не применён."))
        self.profile_group.setExclusive(False)
        for button in self.profile_btns.values():
            button.setChecked(False)
        self.profile_group.setExclusive(True)
        self._tick_later()

    def apply_profile(self, name: str, source: str = i18n.t("трей"), *, on_done=None, background=False):
        if mutation_busy(self):
            _note_failure(self, category="busy")
            return False
        self._source = source
        self._profile_request = on_done, background
        try:
            accepted = self._on_restore() if name == "restore" else self._on_profile(name)
        except Exception:
            self._profile_request = None
            raise
        if not accepted:
            self._profile_request = None
        return accepted

    def apply_limit(self, watts: int, source: str = i18n.t("трей"),
                    autostart: bool = False):
        """Лимит мощности в ваттах извне: как движение слайдера + «Применить».

        Диапазон берём у драйвера (pl_min/pl_max из nvidia-smi), а не из
        слайдера: вкладка могла ещё не открываться, и границы были бы чужими.
        `autostart=True` — возврат плана при запуске (меняются только подписи).
        """
        if mutation_busy(self):
            self._set_status(i18n.t("занято: операция уже выполняется"), ok=False)
            return
        import gd_metrics

        st = self._state or gd_metrics.gpu() or gd_gpu.read_state() or {}
        lo = st.get("pl_min")
        hi = st.get("pl_max")
        if lo and hi and not (float(lo) <= float(watts) <= float(hi)):
            msg = i18n.t(
                "лимит {v0} Вт вне диапазона драйвера {v1}..{v2} Вт",
                v0=watts, v1=int(lo), v2=int(hi))
            self._set_status(msg, ok=False)   # видно и в самой вкладке, не только вызывающему
            return
        self._source = source
        self.sl_pl.setValue(int(watts))
        self._apply({"pl": int(watts)}, autostart=autostart)

    def _remember_plan(self, pl) -> None:
        """Запомнить «какой лимит должен быть» (settings.gpu_auto_pl) — план старта.

        План — «какой лимит должен быть на карте». Пишется по факту применения
        (вкладка, трей, правила, горячая клавиша, автозапуск) и обнуляется, когда
        лимит возвращён к исходному: кнопкой «Вернуть как было» или откатом при
        выходе. `None` — плана нет.
        """
        if self._config is None:
            return
        try:
            self._config.setdefault("settings", {})["gpu_auto_pl"] = (
                None if pl is None else int(pl))
            if self._save_fn is not None:
                self._save_fn(self._config)
        except Exception:  # noqa: BLE001
            pass

    def _plan_value(self):
        """План («какой лимит должен быть») — settings.gpu_auto_pl. None — плана нет.

        План пишется по факту применения (`_remember_plan`) и обнуляется, когда
        лимит возвращён к исходному, — поэтому «план есть, а факт другой» значит
        ровно одно: применённый лимит слетел без нашего участия.
        """
        settings = {}
        if self._config is not None:
            try:
                settings = self._config.get("settings") or {}
            except Exception:  # noqa: BLE001
                settings = {}
        plan = settings.get("gpu_auto_pl")
        try:
            return None if plan is None else int(plan)
        except (TypeError, ValueError):
            return None

    def ensure_autostart_pl(self) -> None:
        """Старт приложения: держать лимит по настройке «применять при запуске».

        Один раз за сессию, в фоне (nvidia-smi). План — settings.gpu_auto_pl
        (последнее применённое значение):

          * факт совпал с планом — тишина;
          * план слетел (перезагрузка вернула номинал) и галочка включена —
            вернуть план на карту (единственный путь применения, который
            поднимает UAC без клика: так решил пользователь);
          * план слетел, галочка выключена — только честно сказать в журнал и
            статус, драйвер не трогаем.
        """
        if self._autostart_checked:
            return
        self._autostart_checked = True

        plan = self._plan_value()
        if plan is None:
            self._drift_ready = True   # сверять нечего — сторож внутри сессии пуст
            return
        apply_on_start = self._apply_on_start()

        def done(resp):
            try:
                self._autostart_report(resp, plan, apply_on_start)
            finally:
                # стартовый доклад отработал: с этого места факт с планом
                # сверяет check_drift, и второй доклад об одном и том же не придёт
                self._drift_ready = True

        gd_bg.submit(lambda: {"state": gd_gpu.read_state()}, done, parent=self)

    def _autostart_report(self, resp, plan: int, apply_on_start: bool) -> None:
        """Разобрать ответ стартовой проверки: вернуть план или сказать о слетевшем."""
        if getattr(self, "_resetting", False) or self._plan_value() != plan:
            return
        st = (resp or {}).get("state") or {}
        cur = st.get("pl")
        if cur is None:      # GPU не отвечает — молча: это не ошибка старта
            return
        if abs(float(cur) - float(plan)) < 1:
            return           # всё на месте
        if apply_on_start:
            self.apply_limit(plan, source=i18n.t("запуск приложения"),
                             autostart=True)
            return
        # план слетел, а возвращать его не просили — сказать честно
        # (слёт уже заявлен: тик статусбара об этом же промолчит)
        self._drift_reported = plan
        self._journal(
            "gpu_pl", i18n.t("лимит GPU"), before=cur, after=plan,
            why=i18n.t("лимит слетел после перезапуска"),
            toast=(i18n.t("Лимит GPU слетел: был {v0:.0f} Вт, сейчас {v1:.0f} Вт",
                          v0=plan, v1=cur), "warn"))
        self._set_status(
            i18n.t("Лимит GPU слетел: был {v0:.0f} Вт, сейчас {v1:.0f} Вт. "
                   "Включите «Применять лимит при запуске», чтобы возвращать его автоматически.",
                   v0=plan, v1=cur),
            ok=False)

    def check_drift(self) -> None:
        """Не вернула ли система свой лимит внутри сессии? Сказать один раз.

        Сторож нужен для того же, ради чего он есть у гаммы: сон, TDR и сброс
        драйвера возвращают номинал без нашего участия, а приложение раньше
        узнавало об этом, только когда пользователь сам открывал вкладку —
        применённый профиль при этом выглядел рабочим. Драйвер здесь не
        трогаем: возврат лимита — решение пользователя, а не тихий автоповтор.

        Проверка дешёвая: значение пла (и его факт) уже лежат в общем кэше
        метрик, который читает тик статусбара, — подпроцессов не запускаем.
        """
        import gd_metrics

        if not self._drift_ready:
            return                      # стартовая проверка ещё не сказала своего
        if time.monotonic() < self._drift_mute:
            return                      # только что применили: кэш метрик мог отстать
        if self._pl_dirty or self.sl_pl.isSliderDown():
            return                      # цель пользователя ещё не на карте
        if gd_bg.is_running(self._apply_worker) or gd_bg.is_running(self._restore_worker):
            return                      # своя операция в работе — она и расскажет
        plan = self._plan_value()
        if plan is None:
            return                      # плана нет: слетать нечему
        st = gd_metrics.gpu()
        cur = (st or {}).get("pl")
        if cur is None:
            return                      # GPU не отвечает: это не «слетел»
        if abs(float(cur) - float(plan)) < 1:
            self._drift_reported = None  # снова совпало — следующий слёт сообщим
            return
        if self._drift_reported == plan:
            return                      # об этом слёте уже сказали: не повторяемся
        self._drift_reported = plan
        self._active_profile = None      # профиль на карте больше не держится
        self._journal(
            "gpu_pl", i18n.t("лимит GPU"), before=plan, after=cur,
            why=i18n.t("лимит слетел в работе"),
            toast=(i18n.t("Лимит GPU слетел: был {v0:.0f} Вт, сейчас {v1:.0f} Вт",
                          v0=plan, v1=cur), "warn"))
        self._set_status(
            i18n.t("Лимит GPU слетел в работе: было {v0:.0f} Вт, стало {v1:.0f} Вт. "
                   "Система вернула своё значение — примените лимит снова.",
                   v0=plan, v1=cur),
            ok=False)

    def show_applied(self, snapshot: dict) -> None:
        """Временный режим не перезаписывает план автозапуска."""
        self._active_profile = snapshot.get("profile")
        self.profile_group.setExclusive(False)
        for pid, button in self.profile_btns.items():
            button.setChecked(pid == self._active_profile)
        self.profile_group.setExclusive(True)
        self.profile_desc.setText(i18n.t("Лимит {v0} Вт применён.", v0=snapshot["pl"]))

    def current_profile(self):
        return getattr(self, "_active_profile", None)

    def shutdown_for_exit(self) -> None:
        """Выход приложения: решить, откатывать ли лимит.

        Настройка «не возвращать лимит при выходе» (по умолчанию включена)
        оставляет лимит на карте. Снята — лимит возвращается к исходному перед
        закрытием, и «плана» на следующий запуск не остаётся.

        `force` больше не выставляется: «неподтверждённых» изменений не бывает,
        каждое применение сразу становится состоянием карты.
        """
        restore = not self._keep_on_exit
        if restore:
            # Лимит вернётся к исходному — «плана» на следующий запуск нет.
            self._remember_plan(None)
        try:
            self.client.shutdown_async(restore=restore, force=False)
        except Exception:  # noqa: BLE001
            pass

    # -- отдельное окно ----------------------------------------------------
    def closeEvent(self, event):
        if self._standalone:
            self.shutdown_for_exit()
        super().closeEvent(event)


if __name__ == "__main__":
    from PyQt5.QtWidgets import QApplication

    app = QApplication(sys.argv)
    app.setStyleSheet(th.STYLESHEET)
    w = GpuWidget(standalone=True)
    w.show()
    sys.exit(app.exec_())
