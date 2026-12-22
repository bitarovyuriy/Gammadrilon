# -*- coding: utf-8 -*-
"""Вкладка «Правила» (ТЗ 5.4): таблица Триггер / Условие / Действие / Вкл + лог.

Редактор правил; применение выполняет главное окно (движок gd_rules), здесь —
список, флажки включения и лог последних срабатываний.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime

# --- PyQt5 и не-ASCII путь к venv (exit 127 без traceback) ---
try:
    import sysconfig as _sysconfig

    _site = _sysconfig.get_paths().get("purelib", "")
    _qt_plugins = os.path.join(_site, "PyQt5", "Qt5", "plugins")
    if _site and not _site.isascii() and os.path.isdir(_qt_plugins):
        os.environ.setdefault("QT_PLUGIN_PATH", _qt_plugins)
except Exception:  # noqa: BLE001
    pass

from PyQt5.QtCore import QSignalBlocker, Qt
from PyQt5.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import gd_rules  # noqa: E402
import gd_presets  # noqa: E402
import gd_theme as th  # noqa: E402
import gd_i18n as i18n  # noqa: E402


class RuleDialog(QDialog):
    """Добавление/правка одного правила."""

    def __init__(self, rule: dict | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle(i18n.t("Правило"))
        self.resize(460, 300)
        self.rule = dict(rule) if rule else gd_rules.new_rule()
        trig = self.rule.get("trigger") or {}
        cond = self.rule.get("condition") or {}
        act = self.rule.get("action") or {}
        # что было выбрано в правиле: профиль CPU/GPU или провайдер DNS — иначе правка
        # правила молча сбрасывала бы выбор на первый пункт списка
        self._want = {"cpu_profile": act.get("profile"), "gpu_profile": act.get("profile"),
                      "set_dns": act.get("dns"),
                      "gamma_preset": act.get("preset_id")}
        if act.get("kind") == "gamma_preset" and "preset_id" not in act:
            presets = getattr(getattr(parent, "host", None), "config", {}).get("presets", [])
            idx = gd_presets.resolve(presets, act)
            self._want["gamma_preset"] = presets[idx].get("id") if idx >= 0 else None

        root = QVBoxLayout(self)
        form = QFormLayout()
        form.setSpacing(8)

        self.name = QLineEdit(self.rule.get("name") or i18n.t("Новое правило"))
        form.addRow(i18n.t("Название"), self.name)

        self.trig_type = QComboBox()
        for key, label in gd_rules.TRIGGER_TYPES.items():
            self.trig_type.addItem(label, key)
        idx = self.trig_type.findData(trig.get("type"))
        if idx >= 0:
            self.trig_type.setCurrentIndex(idx)
        form.addRow(i18n.t("Триггер"), self.trig_type)

        self.trig_param = QLineEdit()
        if trig.get("type") == "schedule":
            self.trig_param.setText(trig.get("at") or "")
        else:
            self.trig_param.setText(trig.get("process") or "")
        form.addRow(i18n.t("Параметр триггера"), self.trig_param)
        self.trig_hint = QLabel()
        self.trig_hint.setObjectName("Hint")
        self.trig_hint.setWordWrap(True)
        form.addRow("", self.trig_hint)

        self.condition = QLineEdit(
            "" if cond.get("load_below") is None else str(cond.get("load_below"))
        )
        self.condition.setPlaceholderText(i18n.t("только если CPU-загрузка ниже, % (пусто — без условия)"))
        form.addRow(i18n.t("Условие"), self.condition)

        self.act_kind = QComboBox()
        for key, label in gd_rules.ACTIONS.items():
            self.act_kind.addItem(label, key)
        idx = self.act_kind.findData(act.get("kind"))
        if idx >= 0:
            self.act_kind.setCurrentIndex(idx)
        form.addRow(i18n.t("Действие"), self.act_kind)

        self.act_profile = QComboBox()
        form.addRow(i18n.t("Профиль"), self.act_profile)
        self._profile_label = form.labelForField(self.act_profile)

        root.addLayout(form)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText(i18n.t("Сохранить"))
        buttons.button(QDialogButtonBox.Cancel).setText(i18n.t("Отмена"))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self.trig_type.currentIndexChanged.connect(self._sync)
        self.act_kind.currentIndexChanged.connect(self._sync)
        self._sync()

    def _sync(self):
        ttype = self.trig_type.currentData()
        if ttype == "process_start":
            self.trig_param.setEnabled(True)
            self.trig_param.setPlaceholderText(i18n.t("имя процесса, например deadlock.exe"))
            self.trig_hint.setText(i18n.t("Сработает, когда процесс появится в системе."))
        elif ttype == "on_battery":
            self.trig_param.setEnabled(False)
            self.trig_param.setPlaceholderText("")
            self.trig_hint.setText(
                i18n.t("Сработает при переходе с сети на батарею. На этой машине батарея не обнаружена — правило будет ждать.")
            )
        else:
            self.trig_param.setEnabled(True)
            self.trig_param.setPlaceholderText(i18n.t("ЧЧ:ММ, например 23:30"))
            self.trig_hint.setText(i18n.t("Сработает раз в сутки, когда время наступит при работающем приложении: пропущенное (приложение было закрыто) не «догоняется»."))

        kind = self.act_kind.currentData()
        self.act_profile.clear()
        host = getattr(self.parent(), "host", None)
        config = getattr(host, "config", None) if host is not None else None
        gamma_presets = []
        if isinstance(config, dict):
            gamma_presets = [(preset.get("id", str(index)), str(preset.get("name") or f"#{index + 1}"))
                             for index, preset in enumerate(config.get("presets") or [])]
        placeholders = {
            "cpu_profile": (gd_rules.CPU_PROFILES, i18n.t("Профиль")),
            "gpu_profile": (gd_rules.GPU_PROFILES, i18n.t("Профиль")),
            "set_dns": (gd_rules.DNS_PROFILES, i18n.t("Провайдер DNS")),
            "gamma_preset": (tuple(gamma_presets), i18n.t("Пресет гаммы")),
        }
        pairs, label = placeholders.get(kind, ((), i18n.t("Профиль")))
        for key, text in pairs:
            self.act_profile.addItem(text, key)
        self.act_profile.setEnabled(bool(pairs))
        self._profile_label.setText(label)
        want = self._want.get(kind)
        if want:
            idx = self.act_profile.findData(want)
            if idx >= 0:
                self.act_profile.setCurrentIndex(idx)
            elif kind == "gamma_preset":
                self.act_profile.setCurrentIndex(-1)
        if kind in gd_rules.ADMIN_ACTIONS:
            self.trig_hint.setText(
                self.trig_hint.text()
                + i18n.t("  Действию нужны права администратора: сработает, только если хелпер "
                         "уже запущен — фоновое правило не показывает запрос UAC.")
            )


class RulesWidget(QWidget):
    def __init__(self, standalone: bool = False):
        super().__init__()
        self.setObjectName("PanelRoot")
        self._standalone = standalone
        self._resetting = False
        self._reset_generation = 0

        root = QVBoxLayout(self)
        root.setContentsMargins(*th.PAGE_MARGINS)
        root.setSpacing(th.PAGE_SPACING)

        head = QHBoxLayout()
        title = QLabel(i18n.t("Правила"))
        title.setObjectName("Title")
        title.setVisible(self._standalone)
        head.addWidget(title)
        head.addStretch(1)
        self.lbl_count = QLabel("")
        self.lbl_count.setObjectName("Hint")
        head.addWidget(self.lbl_count)
        root.addLayout(head)

        hint = QLabel(
            i18n.t("Триггер → условие → действие. Правило применяет профиль само и пишет об этом в журнал изменений (источник — «правило»).")
        )
        hint.setObjectName("Hint")
        hint.setWordWrap(True)
        root.addWidget(hint)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels([i18n.t("Триггер"), i18n.t("Условие"), i18n.t("Действие"), i18n.t("Вкл")])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setShowGrid(False)   # строки разделяют линии из QSS, а не сетка
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.Stretch)
        hh.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        root.addWidget(self.table, 3)

        self.empty_hint = QLabel(i18n.t("Правил пока нет — нажмите «Добавить…»"))
        self.empty_hint.setObjectName("Hint")
        root.addWidget(self.empty_hint)

        # честные сообщения о сохранении/восстановлении (см. `_save`)
        self.lbl_status = QLabel("")
        self.lbl_status.setObjectName("Hint")
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setVisible(False)
        root.addWidget(self.lbl_status)

        brow = QHBoxLayout()
        self.btn_add = QPushButton(i18n.t("Добавить…"))
        self.btn_add.setObjectName("PrimaryButton")
        self.btn_add.clicked.connect(self._add)
        self.btn_edit = QPushButton(i18n.t("Изменить…"))
        self.btn_edit.setObjectName("Segment")
        self.btn_edit.clicked.connect(self._edit)
        self.btn_del = QPushButton(i18n.t("Удалить"))
        self.btn_del.setObjectName("DangerButton")
        self.btn_del.clicked.connect(self._delete)
        brow.addWidget(self.btn_add)
        brow.addWidget(self.btn_edit)
        brow.addWidget(self.btn_del)
        brow.addStretch(1)
        root.addLayout(brow)

        log_hint = QLabel(i18n.t("Лог сработавших правил (последние 100, с временем)"))
        log_hint.setObjectName("Hint")
        root.addWidget(log_hint)
        self.log = QListWidget()
        self.log.setSelectionMode(QListWidget.NoSelection)
        root.addWidget(self.log, 2)

        self._rules: list[dict] = []
        self.reload()
        self.table.itemChanged.connect(self._on_item_changed)

    # -- данные ------------------------------------------------------------
    def set_resetting(self, resetting: bool) -> None:
        self._resetting = resetting
        if resetting:
            self._reset_generation += 1
        else:
            self.reload()
        self.setEnabled(not resetting)

    def reload(self):
        self._rules = gd_rules.load_rules()
        blocker = QSignalBlocker(self.table)
        self.table.setRowCount(len(self._rules))
        for row, rule in enumerate(self._rules):
            presets = getattr(getattr(self, "host", None), "config", {}).get("presets", [])
            trig, cond, act = gd_rules.describe(rule, presets)
            for col, text in ((0, trig), (1, cond), (2, act)):
                it = QTableWidgetItem(text)
                it.setToolTip(text)
                self.table.setItem(row, col, it)
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            chk.setCheckState(Qt.Checked if rule.get("enabled") else Qt.Unchecked)
            self.table.setItem(row, 3, chk)

        del blocker

        self.lbl_count.setText(i18n.t("правил: {v0}", v0=len(self._rules)))
        self.empty_hint.setVisible(not self._rules)
        note = gd_rules.recovery_note()
        if note and not getattr(self, "_recovery_shown", False):
            self._recovery_shown = True      # объясняем восстановление один раз
            self._show_note(note, ok=False)
        self._reload_log()

    def _reload_log(self):
        self.log.clear()
        fires = gd_rules.recent_fires()
        today = datetime.now().strftime("%Y-%m-%d")
        for f in fires:
            stamp = f.get("ts") or ""
            ts = stamp[11:16]
            if stamp[:10] and stamp[:10] != today:
                ts = f"{stamp[8:10]}.{stamp[5:7]} {ts}"   # старые записи — с датой
            self.log.addItem(QListWidgetItem(
                f"{ts}  {f.get('rule')} → {f.get('action')}  ({f.get('result')})"
            ))
        if not fires:
            self.log.addItem(QListWidgetItem(i18n.t("Пока ничего не срабатывало.")))

    def _on_item_changed(self, item):
        if self._resetting or item.column() != 3:
            return
        row = item.row()
        if row >= len(self._rules):
            return
        enabled = item.checkState() == Qt.Checked
        if self._rules[row].get("enabled") != enabled:
            self._rules[row]["enabled"] = enabled
            self._save()

    # -- сохранение ----------------------------------------------------------
    def _save(self) -> bool:
        """Сохранить правила и честно сказать, если запись не прошла.

        Раньше отказ файловой системы молчал: пользователь видел «сохранено»,
        а после перезапуска правила исчезали.
        """
        ok = gd_rules.save_rules(self._rules)
        if ok:
            self._show_note(gd_rules.recovery_note(), ok=False)
        else:
            self._show_note(i18n.t(
                "Правила не сохранены: файл правил недоступен для записи. "
                "Изменение будет потеряно при выходе."), ok=False)
        return ok

    def _show_note(self, text: str, ok: bool = True):
        self.lbl_status.setStyleSheet(f"color: {th.MUTED if ok else th.WARN};")
        self.lbl_status.setText(text)
        self.lbl_status.setVisible(bool(text))

    # -- действия ----------------------------------------------------------
    def _selected(self) -> int | None:
        rows = {i.row() for i in self.table.selectedIndexes()}
        return min(rows) if rows else None

    @staticmethod
    def _apply_dialog(dlg, rule: dict) -> dict:
        """Перенести значения из диалога в правило.

        Один код на «Добавить…» и «Правку»: раньше это были две почти одинаковые
        портянки, и правка легко разъезжалась с добавлением.
        """
        rule["name"] = dlg.name.text().strip() or rule["name"]
        ttype = dlg.trig_type.currentData()
        rule["trigger"] = {"type": ttype}
        if ttype == "schedule":
            rule["trigger"]["at"] = dlg.trig_param.text().strip()
        elif ttype == "process_start":
            rule["trigger"]["process"] = dlg.trig_param.text().strip()
        txt = dlg.condition.text().strip()
        rule["condition"] = {"load_below": int(txt) if txt.isdigit() else None}
        kind = dlg.act_kind.currentData()
        rule["action"] = {"kind": kind}
        if kind in ("cpu_profile", "gpu_profile"):
            rule["action"]["profile"] = dlg.act_profile.currentData()
        elif kind == "set_dns":
            rule["action"]["dns"] = dlg.act_profile.currentData()
        elif kind == "gamma_preset":
            chosen = dlg.act_profile.currentData()
            rule["action"]["preset_id"] = chosen or gd_presets.new_id()
        return rule

    def _add(self):
        if self._resetting:
            return
        generation = self._reset_generation
        dlg = RuleDialog(parent=self)
        if dlg.exec_() == QDialog.Accepted and generation == self._reset_generation:
            self._rules.append(self._apply_dialog(dlg, dlg.rule))
            self._save()
            self.reload()

    def _edit(self):
        if self._resetting:
            return
        generation = self._reset_generation
        row = self._selected()
        if row is None:
            return
        dlg = RuleDialog(self._rules[row], parent=self)
        if dlg.exec_() != QDialog.Accepted or generation != self._reset_generation:
            return
        self._rules[row] = self._apply_dialog(dlg, dlg.rule)
        self._save()
        self.reload()

    def _delete(self):
        if self._resetting:
            return
        row = self._selected()
        if row is None:
            return
        del self._rules[row]
        self._save()
        self.reload()
