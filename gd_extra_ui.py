# -*- coding: utf-8 -*-
"""Панель прочих утилит (ТЗ 6.3): таймер, сетевой чек, сброс всего, профили, тихий час."""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

try:
    import sysconfig as _sysconfig

    _site = _sysconfig.get_paths().get("purelib", "")
    _qt_plugins = os.path.join(_site, "PyQt5", "Qt5", "plugins")
    if _site and not _site.isascii() and os.path.isdir(_qt_plugins):
        os.environ.setdefault("QT_PLUGIN_PATH", _qt_plugins)
except Exception:  # noqa: BLE001
    pass

from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QGridLayout,
    QMessageBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import gd_alerts  # noqa: E402
import gd_bg  # noqa: E402
import gd_dialog  # noqa: E402
import gd_extra  # noqa: E402
import gd_journal  # noqa: E402
import gd_paths  # noqa: E402
import gd_profiles  # noqa: E402
import gd_theme as th  # noqa: E402
import gd_i18n as i18n  # noqa: E402
from gd_power_ui import make_card  # noqa: E402

#: страховка панели, если host.reset_everything не позвал on_done
RESET_TIMEOUT_MS = 300_000
_HHMM_RE = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")


def _valid_hhmm(value: str) -> bool:
    return bool(_HHMM_RE.fullmatch(value))


class ExtraPanel(QWidget):
    """Набор карточек для вкладки «Утилиты». host — главное окно (для сброса и гаммы)."""

    def __init__(self, host=None, parent=None):
        super().__init__(parent)
        self.host = host
        self._reset_pending = False
        self._reset_watchdog = QTimer(self)
        self._reset_watchdog.setSingleShot(True)
        self._reset_watchdog.timeout.connect(self._reset_timed_out)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        # --- таймер ---------------------------------------------------------
        card, c = make_card(i18n.t("ТОЧНОСТЬ СИСТЕМНОГО ТАЙМЕРА"),
                            tip=gd_extra.TIMER_SIGNATURE)
        row = QHBoxLayout()
        self.lbl_timer = QLabel("—")
        self.lbl_timer.setObjectName("Metric")
        self.chk_timer = QCheckBox(i18n.t("Запросить 0.5 мс"))
        self.chk_timer.toggled.connect(self._timer_toggle)
        row.addWidget(self.lbl_timer)
        row.addStretch(1)
        row.addWidget(self.chk_timer)
        c.addLayout(row)
        lay.addWidget(card)

        # --- сетевой чек ----------------------------------------------------
        card2, c2 = make_card(i18n.t("СЕТЕВОЙ ЧЕК — ЧТО РЕАЛЬНО ОБЪЯСНЯЕТ ЛАГИ"),
                              tip=gd_extra.NET_SIGNATURE)
        self.table = QTableWidget(len(gd_extra.TCP_PROBES), 4)
        self.table.setHorizontalHeaderLabels([i18n.t("Узел"), i18n.t("Медиана"), i18n.t("Джиттер"), i18n.t("Потери")])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setShowGrid(False)   # строки разделяют линии из QSS, а не сетка
        self.table.setMaximumHeight(130)
        for i, (h, p) in enumerate(gd_extra.TCP_PROBES):
            self.table.setItem(i, 0, QTableWidgetItem(f"{h}:{p}"))
            for col in (1, 2, 3):
                self.table.setItem(i, col, QTableWidgetItem("—"))
        c2.addWidget(self.table)
        r2 = QHBoxLayout()
        self.btn_probe = QPushButton(i18n.t("Замерить задержку"))
        self.btn_probe.setObjectName("Segment")
        self.btn_probe.clicked.connect(self._probe)
        self.btn_bb = QPushButton(i18n.t("Проверить bufferbloat"))
        self.btn_bb.setObjectName("Segment")
        self.btn_bb.clicked.connect(self._bufferbloat)
        r2.addWidget(self.btn_probe)
        r2.addWidget(self.btn_bb)
        r2.addStretch(1)
        c2.addLayout(r2)
        self.lbl_net = QLabel("—")
        self.lbl_net.setObjectName("Hint")
        self.lbl_net.setWordWrap(True)
        c2.addWidget(self.lbl_net)
        lay.addWidget(card2)

        # --- сброс всего ----------------------------------------------------
        card3, c3 = make_card(
            i18n.t("СБРОСИТЬ ВСЕ ИЗМЕНЕНИЯ GAMMADRILON"),
            tip=i18n.t(
                "Питание CPU и GPU, DNS, правила, автоочистка, точность таймера, гамма — "
                "всё возвращается к состоянию системы по умолчанию."),
        )
        r3 = QHBoxLayout()
        r3.addStretch(1)
        self.btn_reset = QPushButton(i18n.t("Сбросить всё"))
        self.btn_reset.setObjectName("DangerButton")
        self.btn_reset.clicked.connect(self._reset_all)
        r3.addWidget(self.btn_reset)
        c3.addLayout(r3)
        lay.addWidget(card3)

        # --- профили --------------------------------------------------------
        card4, c4 = make_card(
            i18n.t("НАСТРОЙКИ И ПРОФИЛИ — ЭКСПОРТ / ИМПОРТ"),
            tip=i18n.t(
                "Один файл переносит настройки приложения, пресеты гаммы, правила, "
                "«тихий час» и автоочистку; профили CPU/GPU встроенные. Настройки "
                "применятся после перезапуска."),
        )
        r4 = QGridLayout()
        self.btn_export = QPushButton(i18n.t("Экспорт в JSON…"))
        self.btn_export.setObjectName("Segment")
        self.btn_export.clicked.connect(self._export)
        self.btn_import = QPushButton(i18n.t("Импорт из JSON…"))
        self.btn_import.setObjectName("Segment")
        self.btn_import.clicked.connect(self._import)
        # заводские настройки: после экспериментов нужен чистый старт,
        # а прежний файл остаётся копией рядом
        self.btn_reset_defaults = QPushButton(i18n.t("Сбросить к умолчанию"))
        self.btn_reset_defaults.setObjectName("Segment")
        self.btn_reset_defaults.clicked.connect(self._reset_all_settings)
        self.btn_portable = QPushButton(i18n.t("Сделать портативным"))
        self.btn_portable.setObjectName("Segment")
        self.btn_portable.setToolTip(i18n.t(
            "Рядом с программой появится portable.txt: данные и настройки будут "
            "храниться в её папке — удобно унести на флешке."))
        self.btn_portable.clicked.connect(self._make_portable)
        self.btn_open_data = QPushButton(i18n.t("Открыть папку данных"))
        self.btn_open_data.setObjectName("Segment")
        self.btn_open_data.setToolTip(i18n.t(
            "Проводник откроется там, где лежат настройки и журналы."))
        self.btn_open_data.clicked.connect(self._open_data_folder)
        self.btn_suitcase = QPushButton(i18n.t("Чемоданчик…"))
        self.btn_suitcase.setObjectName("Segment")
        self.btn_suitcase.setToolTip(i18n.t(
            "Папка с presets.json и portable.txt: перенести настройки на другой ПК."))
        self.btn_suitcase.clicked.connect(self._make_suitcase)
        for index, button in enumerate((self.btn_export, self.btn_import, self.btn_reset_defaults,
                                         self.btn_portable, self.btn_suitcase, self.btn_open_data)):
            r4.addWidget(button, index // 2, index % 2)
        c4.addLayout(r4)
        self.lbl_prof = QLabel("")
        self.lbl_prof.setObjectName("Hint")
        self.lbl_prof.setWordWrap(True)
        c4.addWidget(self.lbl_prof)
        # где лежат данные и как перейти в портативный режим — рядом с экспортом,
        # потому что переносят обычно «всё сразу»: настройки и рабочие файлы
        self.lbl_paths = QLabel("")
        self.lbl_paths.setObjectName("Hint")
        self.lbl_paths.setWordWrap(True)
        c4.addWidget(self.lbl_paths)
        lay.addWidget(card4)

        # --- тихий час ------------------------------------------------------
        card5, c5 = make_card(i18n.t("ТИХИЙ ЧАС — ЭКО И МИНИМУМ ЯРКОСТИ ПО РАСПИСАНИЮ"))
        r5 = QHBoxLayout()
        self.chk_quiet = QCheckBox(i18n.t("Включён"))
        self.chk_quiet.toggled.connect(self._quiet_changed)
        r5.addWidget(self.chk_quiet)
        r5.addWidget(QLabel(i18n.t("с")))
        self.ed_start = QLineEdit()
        self.ed_start.setMaximumWidth(70)
        self.ed_start.setPlaceholderText("23:00")
        self.ed_start.editingFinished.connect(self._quiet_changed)
        r5.addWidget(self.ed_start)
        r5.addWidget(QLabel(i18n.t("до")))
        self.ed_end = QLineEdit()
        self.ed_end.setMaximumWidth(70)
        self.ed_end.setPlaceholderText("08:00")
        self.ed_end.editingFinished.connect(self._quiet_changed)
        r5.addWidget(self.ed_end)
        r5.addStretch(1)
        c5.addLayout(r5)
        self.lbl_quiet = QLabel("—")
        self.lbl_quiet.setObjectName("Hint")
        self.lbl_quiet.setWordWrap(True)
        c5.addWidget(self.lbl_quiet)
        lay.addWidget(card5)

        # --- пауза автоматики -------------------------------------------------
        card6, c6 = make_card(i18n.t("ПАУЗА АВТОМАТИКИ"))
        r6 = QHBoxLayout()
        r6.setSpacing(th.SPACE_S)
        self._pause_buttons = []
        for minutes in (15, 30, 60):
            button = QPushButton(i18n.t("{v0} мин", v0=minutes))
            button.setObjectName("Segment")
            button.clicked.connect(lambda checked=False, m=minutes: self._pause_automation(m))
            r6.addWidget(button)
            self._pause_buttons.append(button)
        self.btn_pause_resume = QPushButton(i18n.t("Возобновить"))
        self.btn_pause_resume.setObjectName("Segment")
        self.btn_pause_resume.clicked.connect(self._resume_automation)
        r6.addWidget(self.btn_pause_resume)
        r6.addStretch(1)
        c6.addLayout(r6)
        self.lbl_pause = QLabel("")
        self.lbl_pause.setObjectName("Hint")
        self.lbl_pause.setWordWrap(True)
        c6.addWidget(self.lbl_pause)
        lay.addWidget(card6)

        # --- предупреждения о перегреве/нагрузке (по умолчанию выключены) ---
        card7, c7 = make_card(
            i18n.t("ПРЕДУПРЕЖДЕНИЯ О ТЕМПЕРАТУРЕ И НАГРУЗКЕ"),
            i18n.t(
                "Необязательные уведомления: срабатывают, только если значение держится выше порога указанное время, и не чаще выбранного интервала. Настройки не меняют систему."),
        )
        self.chk_alerts = QCheckBox(i18n.t("Включить предупреждения"))
        c7.addWidget(self.chk_alerts)
        alert_grid = QGridLayout()
        alert_grid.setHorizontalSpacing(th.SPACE_M)
        alert_grid.setVerticalSpacing(th.SPACE_XS)
        self.spin_alert_cpu_temp = QSpinBox()
        self.spin_alert_gpu_temp = QSpinBox()
        self.spin_alert_cpu_load = QSpinBox()
        self.spin_alert_gpu_load = QSpinBox()
        self.spin_alert_sustain = QSpinBox()
        self.spin_alert_cooldown = QSpinBox()
        for spin in (self.spin_alert_cpu_temp, self.spin_alert_gpu_temp):
            spin.setRange(40, 115)
        for spin in (self.spin_alert_cpu_load, self.spin_alert_gpu_load):
            spin.setRange(50, 100)
        self.spin_alert_sustain.setRange(5, 600)
        self.spin_alert_cooldown.setRange(1, 60)
        alert_rows = (
            (i18n.t("Температура CPU, °C"), self.spin_alert_cpu_temp),
            (i18n.t("Температура GPU, °C"), self.spin_alert_gpu_temp),
            (i18n.t("Нагрузка CPU, %"), self.spin_alert_cpu_load),
            (i18n.t("Нагрузка GPU, %"), self.spin_alert_gpu_load),
            (i18n.t("Держится, секунд"), self.spin_alert_sustain),
            (i18n.t("Повтор не чаще, минут"), self.spin_alert_cooldown),
        )
        for row_index, (caption, spin) in enumerate(alert_rows):
            alert_grid.addWidget(QLabel(caption), row_index, 0)
            alert_grid.addWidget(spin, row_index, 1)
        c7.addLayout(alert_grid)
        for widget in (self.chk_alerts, self.spin_alert_cpu_temp, self.spin_alert_gpu_temp,
                       self.spin_alert_cpu_load, self.spin_alert_gpu_load,
                       self.spin_alert_sustain, self.spin_alert_cooldown):
            if isinstance(widget, QCheckBox):
                widget.toggled.connect(self._on_alert_settings_changed)
            else:
                widget.valueChanged.connect(self._on_alert_settings_changed)
        lay.addWidget(card7)
        self._pause_timer = QTimer(self)
        self._pause_timer.setInterval(1000)
        self._pause_timer.timeout.connect(self._refresh_pause)

        self.refresh()

    def showEvent(self, a0):  # noqa: N802 - Qt API
        super().showEvent(a0)
        self._refresh_pause()
        self._pause_timer.start()

    def hideEvent(self, a0):  # noqa: N802 - Qt API
        self._pause_timer.stop()
        super().hideEvent(a0)

    def _on_alert_settings_changed(self, *args) -> None:
        """Сохранить пороги предупреждений в настройки приложения."""
        host = self.host
        cfg = getattr(host, "config", None)
        if not isinstance(cfg, dict):
            return
        settings = cfg.setdefault("settings", {})
        settings.update({
            "alerts_enabled": bool(self.chk_alerts.isChecked()),
            "alerts_cpu_temp": int(self.spin_alert_cpu_temp.value()),
            "alerts_gpu_temp": int(self.spin_alert_gpu_temp.value()),
            "alerts_cpu_load": int(self.spin_alert_cpu_load.value()),
            "alerts_gpu_load": int(self.spin_alert_gpu_load.value()),
            "alerts_sustain_sec": int(self.spin_alert_sustain.value()),
            "alerts_cooldown_sec": int(self.spin_alert_cooldown.value()) * 60,
        })
        save = getattr(host, "save_settings", None)
        if callable(save):
            try:
                save()
            except Exception:  # noqa: BLE001 — сбой записи не должен ронять панель
                pass

    # -- данные --------------------------------------------------------------
    def refresh(self):
        ms = gd_extra.timer_ms()
        self.lbl_timer.setText(i18n.t("сейчас: {v0} мс", v0=ms) if ms else i18n.t("н/д"))
        # Длинный путь без пробелов раздвигал сразу все вкладки «Утилит».
        note = gd_paths.mode_note()
        self.lbl_paths.setToolTip(note)
        self.lbl_paths.setText(re.sub(r"([/\\])", r"\1" + "\u200b", note))
        cfg = getattr(self.host, "config", None)
        raw_settings = (cfg.get("settings") if isinstance(cfg, dict) else None) or {}
        alert_cfg = gd_alerts.settings_values(raw_settings)
        for widget in (self.chk_alerts, self.spin_alert_cpu_temp, self.spin_alert_gpu_temp,
                       self.spin_alert_cpu_load, self.spin_alert_gpu_load,
                       self.spin_alert_sustain, self.spin_alert_cooldown):
            widget.blockSignals(True)
        try:
            self.chk_alerts.setChecked(alert_cfg["enabled"])
            self.spin_alert_cpu_temp.setValue(alert_cfg["cpu_temp"])
            self.spin_alert_gpu_temp.setValue(alert_cfg["gpu_temp"])
            self.spin_alert_cpu_load.setValue(alert_cfg["cpu_load"])
            self.spin_alert_gpu_load.setValue(alert_cfg["gpu_load"])
            self.spin_alert_sustain.setValue(alert_cfg["sustain_sec"])
            self.spin_alert_cooldown.setValue(alert_cfg["cooldown_sec"] // 60)
        finally:
            for widget in (self.chk_alerts, self.spin_alert_cpu_temp, self.spin_alert_gpu_temp,
                           self.spin_alert_cpu_load, self.spin_alert_gpu_load,
                           self.spin_alert_sustain, self.spin_alert_cooldown):
                widget.blockSignals(False)
        q = gd_profiles.load_quiet()
        self.chk_quiet.blockSignals(True)
        self.ed_start.blockSignals(True)
        self.ed_end.blockSignals(True)
        self.chk_quiet.setChecked(bool(q.get("enabled")))
        self.ed_start.setText(q.get("start", "23:00"))
        self.ed_end.setText(q.get("end", "08:00"))
        self.chk_quiet.blockSignals(False)
        self.ed_start.blockSignals(False)
        self.ed_end.blockSignals(False)
        active = gd_profiles.in_window(q)
        self.lbl_quiet.setText(
            (i18n.t("Сейчас окно «тихого часа» — применены ЭКО и минимум яркости.") if q.get("applied")
             else i18n.t("Сейчас окно «тихого часа» активно.") if active
             else i18n.t("Вне окна «тихого часа».")))
        self._refresh_pause()

    # -- пауза автоматики -----------------------------------------------------
    def _refresh_pause(self):
        host = self.host
        remaining_fn = getattr(host, "automation_pause_remaining", None)
        if not callable(remaining_fn):
            self.lbl_pause.setText(i18n.t("Пауза доступна из главного окна."))
            for button in self._pause_buttons:
                button.setEnabled(False)
            self.btn_pause_resume.setEnabled(False)
            return
        try:
            remaining = max(0, int(remaining_fn() or 0))
        except Exception:  # noqa: BLE001 — подпись не должна ронять панель
            remaining = 0
        for button in self._pause_buttons:
            button.setEnabled(True)
        if remaining <= 0:
            self.lbl_pause.setText(i18n.t(
                "Автоматика работает: правила и автопрофили активны."))
            self.btn_pause_resume.setEnabled(False)
            return
        minutes, seconds = divmod(remaining, 60)
        self.lbl_pause.setText(i18n.t(
            "Автоматика на паузе: осталось {v0} мин {v1} с. Правила и автопрофили "
            "не переключают параметры.", v0=minutes, v1=f"{seconds:02d}"))
        self.btn_pause_resume.setEnabled(True)

    def _pause_automation(self, minutes: int):
        fn = getattr(self.host, "pause_automation", None)
        if not callable(fn):
            self._refresh_pause()
            return
        try:
            fn(minutes)
        except Exception as exc:  # noqa: BLE001
            self._set_status(self.lbl_pause,
                             i18n.t("Не удалось поставить паузу: {v0}", v0=exc), ok=False)
            return
        self._refresh_pause()

    def _resume_automation(self):
        fn = getattr(self.host, "resume_automation", None)
        if not callable(fn):
            self._refresh_pause()
            return
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            self._set_status(self.lbl_pause,
                             i18n.t("Не удалось возобновить автоматику: {v0}", v0=exc), ok=False)
            return
        self._refresh_pause()

    def _set_status(self, label, text, ok=True):
        label.setStyleSheet(f"color: {th.MUTED if ok else th.WARN};")
        label.setText(text)

    # -- таймер --------------------------------------------------------------
    def _timer_toggle(self, on: bool):
        before = gd_extra.timer_ms()
        ok, actual = gd_extra.set_timer_resolution(bool(on))
        # факт берём из ответа вызова, а не только из повторного чтения: между ними
        # значение могло измениться (например, другой процесс его отпустил)
        ms = gd_extra.ms_from_100ns(actual)
        if ms is None:
            ms = gd_extra.timer_ms()
        self.lbl_timer.setText(i18n.t("сейчас: {v0} мс", v0=ms) if ms else i18n.t("н/д"))
        import gd_toast

        if not ok:
            # запрос не принят системой: тост «0,5 мс» был бы выдуманным успехом
            ExtraPanel._restore_timer_checkbox(self, on)
            self._set_status(
                self.lbl_net,
                i18n.t("Не удалось изменить точность таймера: система отказала "
                       "(сейчас {v0}).",
                       v0=i18n.t("{v0} мс", v0=ms) if ms else i18n.t("н/д")),
                ok=False,
            )
            gd_journal.record("timer", i18n.t("точность системного таймера"),
                              before,
                              ms, why=i18n.t("система отказала в запросе точности таймера"),
                              source=i18n.t("утилиты"), reversible=False)
            gd_toast.show_toast(i18n.t("toast.timer_failed"), "warn")
            return

        if ms is None:
            # запрос мог пройти, но фактическое значение не читается: успех подтвердить нечем
            ExtraPanel._restore_timer_checkbox(self, on)
            self._set_status(self.lbl_net, i18n.t(
                "Точность таймера: запрос принят, но фактическое значение не подтвердилось — "
                "считайте, что оно не изменилось."), ok=False)
            gd_journal.record("timer", i18n.t("точность системного таймера"),
                              before, None,
                              why=i18n.t("не удалось прочитать фактическую точность таймера"),
                              source=i18n.t("утилиты"), reversible=False)
            gd_toast.show_toast(i18n.t("toast.timer_failed"), "warn")
            return

        if on:
            if abs(ms - 0.5) > 0.01:
                # система приняла запрос, но фактическое значение другое — показываем факт
                self._set_status(
                    self.lbl_net,
                    i18n.t("Система дала {v0} мс вместо 0,5 — платформа не поддерживает "
                           "запрошенное значение. Действует, пока приложение запущено.",
                           v0=ms),
                    ok=False,
                )
                gd_toast.show_toast(i18n.t("toast.timer_other", ms=ms), "warn")
            else:
                self._set_status(
                    self.lbl_net,
                    i18n.t("Точность таймера: 0,5 мс — действует, пока приложение "
                           "запущено, и сбрасывается при выходе."),
                    ok=True,
                )
                gd_toast.show_toast(i18n.t("toast.timer_on", ms=ms), "ok")
        else:
            self._set_status(
                self.lbl_net,
                i18n.t("Точность таймера: по умолчанию ({v0} мс).",
                       v0=ms if ms else i18n.t("н/д")),
                ok=True,
            )
            gd_toast.show_toast(i18n.t("toast.timer_off"), "ok")

        gd_journal.record("timer", i18n.t("точность системного таймера"),
                          before, ms,
                          why=i18n.t("точность системного таймера"), source=i18n.t("утилиты"))

    def _restore_timer_checkbox(self, on: bool):
        """Вернуть галочку таймера, если запрос не подтверждён, не запуская сигнал заново."""
        chk = getattr(self, "chk_timer", None)
        if chk is None:
            return
        chk.blockSignals(True)
        try:
            chk.setChecked(not on)
        finally:
            chk.blockSignals(False)

    # -- сеть ----------------------------------------------------------------
    def _probe(self):
        self.btn_probe.setEnabled(False)
        self._set_status(self.lbl_net, i18n.t("Замеряю задержку до узлов…"))
        gd_bg.submit_network_read(
            lambda: {"probe": gd_extra.probe(), "retrans": gd_extra.tcp_retransmit_rate()},
            self._probe_done, parent=self)

    def _probe_done(self, data: dict):
        self.btn_probe.setEnabled(True)
        if data.get("error"):
            self._set_status(self.lbl_net, i18n.t("Ошибка замера: {v0}", v0=data['error']), ok=False)
            return
        for i, (h, p) in enumerate(gd_extra.TCP_PROBES):
            res = data.get("probe", {}).get(f"{h}:{p}", {})
            if res.get("median") is not None:
                self.table.setItem(i, 1, QTableWidgetItem(i18n.t("{v0:.1f} мс", v0=res['median'])))
                self.table.setItem(i, 2, QTableWidgetItem(i18n.t("±{v0:.1f} мс", v0=res['jitter'])))
                self.table.setItem(i, 3, QTableWidgetItem(f"{res['loss_pct']}%"))
            else:
                self.table.setItem(i, 1, QTableWidgetItem(i18n.t("нет ответа")))
                self.table.setItem(i, 2, QTableWidgetItem(""))
                self.table.setItem(i, 3, QTableWidgetItem("100%"))
        rt = data.get("retrans")
        if rt:
            self._set_status(self.lbl_net,
                             i18n.t("Повторно передано сегментов TCP с момента загрузки: {v0}% ({v1} из {v2}). Активных соединений: {v3}.", v0=rt['pct'], v1=rt['retrans_segs'], v2=rt['out_segs'], v3=rt['curr_estab']))
        else:
            self._set_status(self.lbl_net, i18n.t("Замер готов (счётчики TCP недоступны)."))

    def _bufferbloat(self):
        self.btn_bb.setEnabled(False)
        self._set_status(self.lbl_net, i18n.t("Качаю ~5 МБ и параллельно мерю задержку…"))
        gd_bg.submit_network_read(
            lambda: {"bufferbloat": gd_extra.bufferbloat()}, self._bb_done, parent=self)

    def _bb_done(self, data: dict):
        self.btn_bb.setEnabled(True)
        if data.get("error"):
            self._set_status(self.lbl_net, i18n.t("Ошибка: {v0}", v0=data['error']), ok=False)
            return
        bb = data.get("bufferbloat", {})
        load_bytes = bb.get("load_bytes", 0)
        error = bb.get("load_error") or ""
        if error or load_bytes < gd_extra.MIN_LOAD_BYTES:
            self._set_status(self.lbl_net, i18n.t(
                "Bufferbloat: замер не завершён (скачано {v0} КБ{v1}) — класс не посчитан.",
                v0=round(load_bytes / 1024), v1=f" — {error}" if error else "",
            ), ok=False)
            return
        if bb.get("loaded") is None:
            self._set_status(self.lbl_net, i18n.t(
                "Bufferbloat: не удалось измерить задержку во время загрузки — класс не посчитан.",
            ), ok=False)
            return
        if bb.get("idle") is None:
            self._set_status(self.lbl_net, i18n.t(
                "Bufferbloat: базу без нагрузки измерить не удалось (узлы не отвечали) — "
                "класс не посчитан."), ok=False)
            return
        self._set_status(
            self.lbl_net,
            i18n.t("Bufferbloat до ближайшего узла: {v0} → {v1} мс (+{v2} мс), класс {v3}. ", v0=bb['idle'], v1=bb['loaded'], v2=bb['increase'], v3=bb['grade'])
            + (i18n.t("Задержка под нагрузкой почти не растёт.") if bb["grade"] == "A"
               else i18n.t("Задержка заметно растёт под нагрузкой — возможны лаги в звонках/играх.")))

    # -- сброс / профили -----------------------------------------------------
    def _reset_all(self):
        if self.host is None or not hasattr(self.host, "reset_everything"):
            self._set_status(self.lbl_prof, i18n.t("Сброс доступен из главного окна."), ok=False)
            return
        if getattr(self, "_reset_pending", False) or getattr(self.host, "_reset_running", False):
            self._set_status(
                self.lbl_prof,
                i18n.t("Сброс не выполнен") + " — " + i18n.t("занято: операция уже выполняется"),
                ok=False,
            )
            return
        if getattr(self.host, "is_quitting", False):
            self._set_status(self.lbl_prof, i18n.t("Сброс не выполнен"), ok=False)
            return
        ans = gd_dialog.confirm(
            self, i18n.t("Сбросить все изменения"),
            i18n.t("Вернуть питание CPU/GPU, DNS, правила, автоочистку, таймер и гамму к состоянию системы по умолчанию?"),
            confirm_text=i18n.t("Сбросить всё"), destructive=True)
        if not ans:
            return
        self._set_status(self.lbl_prof, i18n.t("Возвращаю изменения…"))
        self._reset_pending = True
        try:
            result = self.host.reset_everything(on_done=self._reset_finished)
        except Exception as exc:  # noqa: BLE001 - исключение не должно оставлять вечный статус
            self._reset_pending = False
            self._set_status(self.lbl_prof, i18n.t("Ошибка: {v0}", v0=str(exc)), ok=False)
            return
        if not self._reset_pending:
            return  # on_done пришёл синхронно, итог уже показан
        if result is False:
            self._reset_pending = False
            self._set_status(self.lbl_prof, i18n.t("Сброс не выполнен"), ok=False)
            return
        # main.reset_everything при отказе (сброс уже идёт/выход) молча выходит;
        # такие случаи выше отсечены по флагам окна, а таймер — страховка от
        # молчаливого игнора on_done в другом host.
        watchdog = getattr(self, "_reset_watchdog", None)
        if watchdog is not None:
            watchdog.start(RESET_TIMEOUT_MS)

    def _reset_timed_out(self):
        if not getattr(self, "_reset_pending", False):
            return
        self._reset_pending = False
        self._set_status(self.lbl_prof, i18n.t("Сброс не выполнен"), ok=False)

    def _reset_finished(self, report):
        self._reset_pending = False
        watchdog = getattr(self, "_reset_watchdog", None)
        if watchdog is not None:
            watchdog.stop()
        text = i18n.t("Сброшено: {v0}", v0=", ".join(report.get("done") or []))
        if report.get("errors"):
            text += ". " + "; ".join(report["errors"])
        self._set_status(self.lbl_prof, text, ok=bool(report.get("ok")))
        self.refresh()

    def _open_data_folder(self):
        """Открыть папку с настройками в Проводнике."""
        from PyQt5.QtCore import QUrl
        from PyQt5.QtGui import QDesktopServices

        folder = gd_paths.ensure(gd_paths.config_path().parent)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _make_suitcase(self):
        """Собрать папку переноса настроек: presets.json + portable.txt."""
        import gd_profiles

        folder = QFileDialog.getExistingDirectory(
            self, i18n.t("Куда положить чемоданчик"), str(Path.home()))
        if not folder:
            return
        ok, message = gd_profiles.make_suitcase(folder, getattr(self.host, "config", None))
        self._set_status(self.lbl_prof, message, ok=ok)

    def _make_portable(self):
        """Включить портативный режим: маркер рядом с программой."""
        import gd_paths

        answer = QMessageBox.question(
            self, i18n.t("Портативный режим"),
            i18n.t("Включить портативный режим? Данные и настройки переедут в папку "
                   "программы, и режим применится после перезапуска."),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        ok, message = gd_paths.make_portable()
        self._set_status(
            self.lbl_prof,
            i18n.t("Портативный режим включён: {v0}. Перезапустите приложение.", v0=message)
            if ok else message,
            ok=ok)

    def _reset_all_settings(self):
        """Вернуть заводские настройки: копия текущего файла остаётся рядом."""
        reset = getattr(self.host, "reset_app_settings", None) if self.host is not None else None
        if reset is None:
            self._set_status(self.lbl_prof, i18n.t("Сброс недоступен в этом окне"), ok=False)
            return
        answer = QMessageBox.question(
            self, i18n.t("Сброс настроек"),
            i18n.t("Вернуть все настройки к заводским? Текущий файл сохранится копией рядом."),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        ok, message = reset()
        self._set_status(self.lbl_prof, message, ok=ok)
        if ok:
            self.refresh()

    def _export(self):
        path, _ = QFileDialog.getSaveFileName(self, i18n.t("Экспорт настроек"), "gammadrilon-settings.json",
                                              "JSON (*.json)")
        if not path:
            return
        # Снимок конфига берём здесь, в GUI-потоке: в фоне читать его нельзя —
        # окно может менять настройки прямо в этот момент (слайдеры, галочки).
        settings = None
        config = getattr(self.host, "config", None) if self.host is not None else None
        if isinstance(config, dict):
            try:
                settings = json.loads(json.dumps(config))
            except (TypeError, ValueError):
                settings = None
        # сбор снимка читает DNS/GPU/правила — уводим в фон, чтобы окно не замирало
        self._set_status(self.lbl_prof, i18n.t("Экспортирую настройки…"))
        gd_bg.submit(lambda: gd_profiles.export_all(path, app_settings=settings),
                     self._export_done, parent=self)

    def _export_done(self, res):
        ok, msg = res if isinstance(res, tuple) else (False, str(res))
        self._set_status(self.lbl_prof, msg, ok=ok)

    def _import(self):
        path, _ = QFileDialog.getOpenFileName(self, i18n.t("Импорт настроек"), "", "JSON (*.json)")
        if not path:
            return
        ok, preview = gd_profiles.preview_import(path)
        if not ok:
            self._set_status(self.lbl_prof, str(preview), ok=False)
            return
        lines = preview.get("lines") if isinstance(preview, dict) else None
        text = "\n".join(lines or [])
        if not gd_dialog.confirm(
            self, i18n.t("Импорт настроек"), text,
            confirm_text=i18n.t("Импортировать"), destructive=True,
        ):
            self._set_status(self.lbl_prof, i18n.t("Импорт отменён — файлы не изменены."))
            return
        # Настройки приложения применяет окно: только оно знает путь конфига и
        # умеет проверить чужой файл по структуре умолчаний.
        apply_settings = getattr(self.host, "import_app_settings", None) if self.host is not None else None
        ok, msg = gd_profiles.import_all(path, apply_settings=apply_settings)
        if ok and getattr(self.host, "_autoclean", None) is not None:
            self.host._autoclean.reload()
            page = getattr(self.host, "_utils_page", None)
            if page is not None:
                page._load_auto()
                rules = page.section_widget("rules")
                if rules is not None and hasattr(rules, "reload"):
                    rules.reload()
        if ok:
            home = getattr(self.host, "_home_page", None)
            if home is not None and hasattr(home, "reload"):
                home.reload()          # импортированная раскладка видна сразу
        self._set_status(self.lbl_prof, msg, ok=ok)
        if ok:
            self.refresh()

    # -- тихий час -----------------------------------------------------------
    def _quiet_changed(self, *_):
        q = gd_profiles.load_quiet()
        start = self.ed_start.text().strip() or "23:00"
        end = self.ed_end.text().strip() or "08:00"
        if not (_valid_hhmm(start) and _valid_hhmm(end)):
            # файл не трогаем; галочку возвращаем к сохранённому состоянию
            self.chk_quiet.blockSignals(True)
            self.chk_quiet.setChecked(bool(q.get("enabled")))
            self.chk_quiet.blockSignals(False)
            self._set_status(
                self.lbl_quiet,
                i18n.t("Ошибка: {v0}", v0=i18n.t("ЧЧ:ММ, например 23:30")),
                ok=False,
            )
            return
        q["enabled"] = self.chk_quiet.isChecked()
        q["start"] = start
        q["end"] = end
        # applied не сбрасываем: пока окно применено (в том числе после снятия
        # галочки или правки расписания), main._quiet_tick должен сам вернуть
        # прежние яркость и ЭКО и не перезаписать _quiet_prev тихими значениями.
        saved = gd_profiles.save_quiet(q)
        self.refresh()
        if not saved:
            # refresh() уже вернул на экран фактические значения из файла —
            # честно объясняем, почему правка не удержалась
            self._set_status(self.lbl_quiet, i18n.t(
                "Настройка «тихий час» не сохранена: файл недоступен для записи."), ok=False)
