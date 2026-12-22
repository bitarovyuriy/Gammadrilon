# -*- coding: utf-8 -*-
"""Изолированная проверка UI журнала и id записи (без рабочего профиля)."""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Отдельный профиль под $TMPDIR и offscreen — до импорта main.
_PROFILE = tempfile.mkdtemp(prefix="gd-journal-undo-")
_ENV_NAMES = ("LOCALAPPDATA", "ProgramData")
for _name in _ENV_NAMES:
    os.environ[_name] = _PROFILE
os.environ["GD_PORTABLE"] = "0"
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["GD_QUIET"] = "1"

import main  # noqa: E402,F401  — должен импортироваться до PyQt5/QApplication

from PyQt5.QtCore import Qt  # noqa: E402
from PyQt5.QtTest import QTest  # noqa: E402
from PyQt5.QtWidgets import QApplication, QWidget  # noqa: E402

import gd_journal  # noqa: E402
import gd_journal_ui  # noqa: E402

_APP = QApplication.instance() or QApplication([])


class _Parent(QWidget):
    """Минимальный контроллер: только контракт can_undo_change/undo_change."""

    def __init__(self, path: Path, allowed=None, on_undo=None):
        super().__init__()
        self.path = path
        self.allowed = set(allowed or ())
        self.on_undo = on_undo
        self.can_calls = []
        self.undo_calls = []
        self.last_finished = None

    def can_undo_change(self, entry):
        self.can_calls.append(entry)
        return entry.get("id") in self.allowed

    def undo_change(self, entry, finished):
        self.undo_calls.append((entry, finished))
        if self.on_undo is not None:
            self.on_undo(self, entry, finished)


def _write(path: Path, entries: list[dict]) -> None:
    path.write_text(
        "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries),
        encoding="utf-8",
    )


def _entry(**kw) -> dict:
    base = {
        "ts": "2026-01-01T12:04:00",
        "kind": "timer",
        "target": "цель",
        "before": "100",
        "after": "50",
        "why": "ручная правка",
        "source": "трей",
        "reversible": True,
    }
    base.update(kw)
    return base


def test_record_adds_id_to_returned_and_written_entry(monkeypatch, tmp_path):
    path = tmp_path / "journal.jsonl"
    monkeypatch.setattr(gd_journal, "journal_path", lambda: path)

    first = gd_journal.record("timer", "первый", why="причина")
    second = gd_journal.record("timer", "второй")

    assert re.fullmatch(r"[0-9a-f]{32}", first["id"])
    assert re.fullmatch(r"[0-9a-f]{32}", second["id"])
    assert first["id"] != second["id"]
    saved = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [e["id"] for e in saved] == [first["id"], second["id"]]

    # Старая запись без id читается без ошибок.
    path.write_text(json.dumps(_entry(target="старая")) + "\n", encoding="utf-8")
    report = gd_journal.read_report()
    assert report["broken"] == 0
    assert report["items"][0]["target"] == "старая"
    assert "id" not in report["items"][0]


def test_dialog_row_shows_source_before_after_reason_and_undo_status(monkeypatch, tmp_path):
    path = tmp_path / "journal.jsonl"
    monkeypatch.setattr(gd_journal, "journal_path", lambda: path)
    _write(path, [_entry()])
    parent = _Parent(path, allowed={"0123456789abcdef0123456789abcdef"})

    dlg = gd_journal_ui.JournalDialog(parent)
    try:
        text = dlg.list.item(0).text()
        assert text.count("трей") == text.count("ручная правка") == 1
        assert text.count("100") == text.count("50") == 1
        assert "\nдо: 100\nпосле: 50" in text.lower()
        assert "отмена" in text.lower()
        assert "недоступна" in text

        entry = _entry(id="a" * 32)
        _write(path, [entry])
        parent.allowed = {"a" * 32}
        dlg.reload()
        text = dlg.list.item(0).text()
        assert "трей" in text and "100" in text and "50" in text
        assert "ручная правка" in text
        assert "доступна" in text
        assert "недоступна" not in text
    finally:
        dlg.close()
        dlg.deleteLater()


def test_undo_requires_id_reversible_and_parent_permission(monkeypatch, tmp_path):
    path = tmp_path / "journal.jsonl"
    monkeypatch.setattr(gd_journal, "journal_path", lambda: path)
    _write(path, [_entry(id="b" * 32, reversible=True)])
    parent = _Parent(path, allowed=set())

    dlg = gd_journal_ui.JournalDialog(parent)
    try:
        dlg.list.setCurrentRow(0)
        assert not dlg.btn_undo.isEnabled()

        # cannot trust reversible JSON flag if controller says no
        assert parent.can_calls and parent.can_calls[-1]["id"] == "b" * 32

        # controller allows but entry lacks id
        _write(path, [_entry(reversible=True)])
        parent.allowed = {None, ""}
        dlg.reload()
        dlg.list.setCurrentRow(0)
        assert not dlg.btn_undo.isEnabled()

        # reversible false even if controller allows
        _write(path, [_entry(id="c" * 32, reversible=False)])
        parent.allowed = {"c" * 32}
        dlg.reload()
        dlg.list.setCurrentRow(0)
        assert not dlg.btn_undo.isEnabled()

        # parent without can_undo_change
        bare = QWidget()
        bare_dlg = gd_journal_ui.JournalDialog(bare)
        try:
            bare_dlg.list.setCurrentRow(0)
            assert not bare_dlg.btn_undo.isEnabled()
        finally:
            bare_dlg.close()
            bare_dlg.deleteLater()
    finally:
        dlg.close()
        dlg.deleteLater()


def test_sync_undo_refreshes_list_and_reports_result(monkeypatch, tmp_path):
    path = tmp_path / "journal.jsonl"
    monkeypatch.setattr(gd_journal, "journal_path", lambda: path)
    entry = _entry(id="d" * 32)
    _write(path, [entry])

    def on_undo(parent, got, finished):
        parent.path.write_text(
            json.dumps(_entry(id="e" * 32, kind="restore", target="исходное")) + "\n",
            encoding="utf-8",
        )
        finished(True, "вернули 100")

    parent = _Parent(path, allowed={"d" * 32}, on_undo=on_undo)
    dlg = gd_journal_ui.JournalDialog(parent)
    try:
        dlg.list.setCurrentRow(0)
        assert dlg.btn_undo.isEnabled()
        dlg.btn_undo.click()

        assert len(parent.undo_calls) == 1
        assert parent.undo_calls[0][0]["id"] == "d" * 32
        assert dlg.list.count() == 1
        assert "исходное" in dlg.list.item(0).text()
        assert "вернули 100" in dlg.lbl_status.text()
        assert dlg.btn_clear.isEnabled()
        assert not dlg._undo_busy
    finally:
        dlg.close()
        dlg.deleteLater()


def test_async_undo_locks_controls_and_is_safe_after_close(monkeypatch, tmp_path):
    path = tmp_path / "journal.jsonl"
    monkeypatch.setattr(gd_journal, "journal_path", lambda: path)
    entry = _entry(id="f" * 32)
    _write(path, [entry])
    parent = _Parent(path, allowed={"f" * 32})

    dlg = gd_journal_ui.JournalDialog(parent)
    confirm_calls = []
    monkeypatch.setattr(
        gd_journal_ui.gd_dialog,
        "confirm",
        lambda *a, **k: confirm_calls.append(1) or True,
    )
    try:
        dlg.list.setCurrentRow(0)
        QTest.keyClick(dlg, Qt.Key_Z, Qt.ControlModifier)
        assert len(parent.undo_calls) == 1
        assert not dlg.btn_undo.isEnabled()
        assert not dlg.btn_clear.isEnabled()

        # повторы и очистка заблокированы на время запроса
        dlg._undo_selected()
        dlg._clear()
        assert len(parent.undo_calls) == 1
        assert confirm_calls == []
        assert len(gd_journal.recent()) == 1

        finished = parent.undo_calls[0][1]
        finished(False, "нет прав")
        finished(True, "второй ответ игнорируется")
        assert "нет прав" in dlg.lbl_status.text()
        assert "второй ответ" not in dlg.lbl_status.text()
        assert dlg.btn_clear.isEnabled()
        assert not dlg._undo_busy
    finally:
        dlg.close()
        dlg.deleteLater()

    # Поздний асинхронный ответ после закрытия не должен бросать исключений.
    parent2 = _Parent(path, allowed={"f" * 32})
    dlg2 = gd_journal_ui.JournalDialog(parent2)
    dlg2.list.setCurrentRow(0)
    dlg2._undo_selected()
    pending = parent2.undo_calls[0][1]
    dlg2.close()
    pending(False, "поздно")
    dlg2.deleteLater()
