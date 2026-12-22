# -*- coding: utf-8 -*-
"""Окно «Журнал изменений» (ТЗ 5.5): что менялось, было → стало, чем вызвано."""
from __future__ import annotations

import html
import os
import sys
import threading

# --- PyQt5 и не-ASCII путь к venv (exit 127 без traceback) ---
try:
    import sysconfig as _sysconfig

    _site = _sysconfig.get_paths().get("purelib", "")
    _qt_plugins = os.path.join(_site, "PyQt5", "Qt5", "plugins")
    if _site and not _site.isascii() and os.path.isdir(_qt_plugins):
        os.environ.setdefault("QT_PLUGIN_PATH", _qt_plugins)
except Exception:  # noqa: BLE001
    pass

from PyQt5 import sip
from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtGui import QKeySequence
from PyQt5.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QVBoxLayout,
)

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import gd_journal  # noqa: E402
import gd_dialog  # noqa: E402
import gd_theme as th  # noqa: E402
import gd_i18n as i18n  # noqa: E402


class JournalDialog(QDialog):
    undoResult = pyqtSignal(bool, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._undo_busy = False
        self.undoResult.connect(self._apply_undo_result)
        self.setWindowTitle(i18n.t("Gammadrilon — журнал изменений"))
        self.resize(760, 500)

        root = QVBoxLayout(self)
        root.setContentsMargins(*th.DIALOG_MARGINS)
        root.setSpacing(th.DIALOG_SPACING)

        title = QLabel(i18n.t("Что произошло"))
        title.setObjectName("Title")
        root.addWidget(title)

        hint = QLabel(
            i18n.t("Изменения экрана и питания. Отмена доступна в этой сессии, если параметры не изменились снова.")
        )
        hint.setObjectName("Hint")
        hint.setWordWrap(True)
        root.addWidget(hint)

        # честное состояние самого журнала: путь, число записей, доступность записи
        self.lbl_status = QLabel("")
        self.lbl_status.setObjectName("Hint")
        self.lbl_status.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setVisible(False)
        root.addWidget(self.lbl_status)

        self.list = QListWidget()
        self.list.setObjectName("JournalList")
        self.list.setAlternatingRowColors(False)
        self.list.setSelectionMode(QListWidget.SingleSelection)
        self.list.setWordWrap(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setResizeMode(QListWidget.Adjust)
        self.list.itemSelectionChanged.connect(self._update_controls)
        self.list.currentItemChanged.connect(lambda *_: self._update_controls())
        # правый клик по записи: скопировать её или путь к файлу журнала —
        # отсюда строки уходят в письмо или отчёт без перепечатки руками
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._menu)
        root.addWidget(self.list, 1)

        self.empty = QLabel(i18n.t("Пока пусто — изменений не было."))
        self.empty.setObjectName("Hint")
        self.empty.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        root.addWidget(self.empty, 1)

        row = QHBoxLayout()
        btn_copy = QPushButton(i18n.t("Скопировать путь"))
        btn_copy.setObjectName("Segment")
        btn_copy.setToolTip(i18n.t(
            "Путь к файлу журнала в буфер обмена — его можно вставить в проводник или письмо."))
        btn_copy.clicked.connect(self._copy_path)
        btn_refresh = QPushButton(i18n.t("Обновить"))
        btn_refresh.setObjectName("Segment")
        btn_refresh.clicked.connect(self.reload)
        self.btn_undo = QPushButton(i18n.t("Отменить изменение"))
        self.btn_undo.setObjectName("Segment")
        self.btn_undo.setToolTip(i18n.t(
            "Отменить выбранное изменение, если контроллер подтвердит возможность отката."))
        self.btn_undo.clicked.connect(self._undo_selected)
        btn_clear = QPushButton(i18n.t("Очистить журнал"))
        btn_clear.setObjectName("Segment")
        btn_clear.clicked.connect(self._clear)
        self.btn_clear = btn_clear
        btn_close = QPushButton(i18n.t("Закрыть"))
        btn_close.setObjectName("PrimaryButton")
        btn_close.clicked.connect(self.accept)
        row.addWidget(btn_refresh)
        row.addWidget(btn_copy)
        row.addWidget(self.btn_undo)
        row.addWidget(btn_clear)
        row.addStretch(1)
        row.addWidget(btn_close)
        root.addLayout(row)

        self.reload()

    def reload(self):
        self.list.clear()
        report = gd_journal.read_report(200)
        # read_report уже отбрасывает не-объекты; фильтр здесь — страховка от
        # мусора в чужом/подменённом ответе: одна битая запись не должна
        # ломать отрисовку всего списка
        items = [e for e in report["items"] if isinstance(e, dict)]
        for e in items:
            eligible = self._can_undo(e)
            it = QListWidgetItem(self._entry_text(e, eligible))
            it.setData(Qt.UserRole, e)
            it.setToolTip("<qt>" + html.escape(it.text()).replace("\n", "<br>") + "</qt>")
            self.list.addItem(it)
        self.empty.setVisible(not items)
        self.list.setVisible(bool(items))
        self._update_controls()

        ok, err = gd_journal.probe()
        self._probe_ok = ok
        if not ok:
            self._show_note(i18n.t(
                "Журнал недоступен для записи: {v0}. Новые изменения в него не попадут.",
                v0=err), ok=False)
        elif report["broken"]:
            self._show_note(i18n.t("повреждено строк: {v0} — они пропущены.",
                                   v0=report["broken"]), ok=False)
        else:
            self._show_note(i18n.t("файл журнала: {v0} · записей: {v1}",
                                   v0=str(gd_journal.journal_path()),
                                   v1=report["total"]), ok=True)

    def _show_note(self, text: str, ok: bool = True):
        self.lbl_status.setStyleSheet(f"color: {th.MUTED if ok else th.WARN};")
        self.lbl_status.setText(text)
        self.lbl_status.setVisible(bool(text))

    # -- выборочная отмена записи -------------------------------------------
    @staticmethod
    def _field_text(value) -> str:
        if isinstance(value, str):
            return value if value else "—"
        if value is None:
            return "—"
        try:
            return str(value)
        except Exception:  # noqa: BLE001
            return "?"

    def _entry_text(self, entry: dict, eligible: bool) -> str:
        status = i18n.t("доступна") if eligible else i18n.t("недоступна")
        source = entry.get("source")
        if source == "UI":
            source = i18n.t("вручную")
        detail = i18n.t(
            "источник: {v0} · отмена: {v1}\nдо: {v2}\nпосле: {v3}",
            v0=self._field_text(source), v1=status,
            v2=self._field_text(entry.get("before")), v3=self._field_text(entry.get("after")),
        )
        why = entry.get("why")
        if why and why != entry.get("target"):
            detail += "\n" + i18n.t("причина: {v0}", v0=self._field_text(why))
        return f"{gd_journal.heading(entry)} · {detail}"

    def _can_undo(self, entry) -> bool:
        """Отмена доступна только по подтверждению контроллера для точной записи."""
        if not isinstance(entry, dict):
            return False
        ident = entry.get("id")
        if not isinstance(ident, str) or not ident.strip():
            return False
        if entry.get("reversible") is not True:
            return False
        parent = self.parent()
        can_undo = getattr(parent, "can_undo_change", None)
        undo = getattr(parent, "undo_change", None)
        if not callable(can_undo) or not callable(undo):
            return False
        try:
            return can_undo(entry) is True
        except Exception:  # noqa: BLE001
            return False

    def _selected_entry(self):
        item = self.list.currentItem()
        if item is None:
            selected = self.list.selectedItems()
            item = selected[0] if selected else None
        if item is None:
            return None
        return item.data(Qt.UserRole)

    def _update_controls(self):
        if not hasattr(self, "btn_undo") or not hasattr(self, "btn_clear"):
            return
        self.btn_clear.setEnabled(not self._undo_busy)
        if self._undo_busy:
            self.btn_undo.setEnabled(False)
        else:
            self.btn_undo.setEnabled(self._can_undo(self._selected_entry()))

    def _undo_selected(self):
        if self._undo_busy:
            return
        entry = self._selected_entry()
        if not self._can_undo(entry):
            return
        parent = self.parent()
        undo = getattr(parent, "undo_change", None)
        if not callable(undo):
            self._show_note(i18n.t("Отмена недоступна."), ok=False)
            return
        self._undo_busy = True
        self._update_controls()
        state = {"called": False}

        def finished(ok=False, note=""):
            if state["called"]:
                return
            state["called"] = True
            self._deliver_undo_result(bool(ok), str(note or ""))

        try:
            undo(entry, finished)
        except Exception as exc:  # noqa: BLE001
            if not state["called"]:
                state["called"] = True
                self._deliver_undo_result(False, str(exc))

    def _deliver_undo_result(self, ok: bool, note: str):
        try:
            if sip.isdeleted(self):
                return
        except Exception:  # noqa: BLE001
            return
        if threading.current_thread() is threading.main_thread():
            self._apply_undo_result(ok, note)
            return
        try:
            self.undoResult.emit(ok, note)
        except RuntimeError:
            pass

    def _apply_undo_result(self, ok: bool, note: str):
        try:
            if sip.isdeleted(self):
                return
        except Exception:  # noqa: BLE001
            return
        self._undo_busy = False
        self.reload()
        if ok:
            text = (i18n.t("Изменение отменено: {v0}", v0=note)
                    if note else i18n.t("Изменение отменено."))
            self._show_note(text, ok=True)
        else:
            reason = note or i18n.t("причина не указана")
            self._show_note(i18n.t("Отмена не выполнена: {v0}", v0=reason), ok=False)
        self._update_controls()

    def keyPressEvent(self, event):  # noqa: N802 — имя из Qt
        if event.matches(QKeySequence.Undo) or (
            event.modifiers() & Qt.ControlModifier and event.key() == Qt.Key_Z
        ):
            self._undo_selected()
            event.accept()
            return
        super().keyPressEvent(event)

    # -- копирование: строка записи или путь к файлу --------------------------
    def _copy(self, text: str) -> str:
        """Положить текст в буфер и подтвердить это строкой состояния."""
        QApplication.clipboard().setText(text)
        return text

    def _copy_path(self) -> str:
        path = self._copy(str(gd_journal.journal_path()))
        self._show_note(i18n.t("Путь журнала скопирован: {v0}", v0=path), ok=True)
        return path

    def _copy_entry(self, item) -> None:
        if item is None:
            return
        self._copy(item.text())
        self._show_note(i18n.t("Запись скопирована в буфер обмена."), ok=True)

    def _menu(self, pos) -> None:
        item = self.list.itemAt(pos)
        menu = QMenu(self)
        act_entry = menu.addAction(i18n.t("Скопировать запись"))
        act_entry.setEnabled(item is not None)
        act_entry.triggered.connect(lambda: self._copy_entry(item))
        act_path = menu.addAction(i18n.t("Скопировать путь журнала"))
        act_path.triggered.connect(self._copy_path)
        menu.exec_(self.list.viewport().mapToGlobal(pos))

    def _clear(self):
        if self._undo_busy:
            return
        if not gd_dialog.confirm(
            self,
            i18n.t("Очистить журнал"),
            i18n.t("Удалить все записи журнала?"),
            confirm_text=i18n.t("Очистить"),
            destructive=True,
        ):
            return
        cleared = gd_journal.clear()
        self.reload()
        if not cleared:
            self._show_note(i18n.t("не удалось очистить журнал: {v0}",
                                   v0=gd_journal.write_error()), ok=False)
        elif self._probe_ok:
            self._show_note(i18n.t("Журнал очищен."), ok=True)
        # иначе reload() уже показал предупреждение probe() — не прячем его
