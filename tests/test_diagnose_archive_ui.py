# -*- coding: utf-8 -*-
"""Диагностика: предпросмотр состава архива до сохранения."""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import main as _gd_main  # noqa: E402,F401 — выставляет QT_PLUGIN_PATH до PyQt5
from PyQt5.QtWidgets import QApplication, QDialog, QLabel, QPushButton, QWidget  # noqa: E402

import gd_diagnose_ui as ui  # noqa: E402
import gd_i18n as i18n  # noqa: E402
import gd_support  # noqa: E402

_APP = QApplication.instance() or QApplication([])


def _plan():
    return [
        {"name": "diagnose.txt", "kind": "report", "size": 64, "redacted": True, "optional": False},
        {"name": "info.txt", "kind": "report", "size": 128, "redacted": True, "optional": False},
        {"name": "gammadrilon.log", "kind": "log", "size": 2048, "redacted": True, "optional": True},
    ]


def test_preview_dialog_lists_files_and_optional_choice():
    dialog = ui.ArchivePreviewDialog(_plan())
    assert dialog.windowTitle() == i18n.t("Состав архива")
    assert not dialog._checks["diagnose.txt"].isEnabled()
    assert dialog._checks["diagnose.txt"].isChecked()
    assert dialog._checks["gammadrilon.log"].isEnabled()
    assert dialog.selected_names() == {"diagnose.txt", "info.txt", "gammadrilon.log"}

    dialog._checks["gammadrilon.log"].setChecked(False)
    assert dialog.selected_names() == {"diagnose.txt", "info.txt"}
    dialog.deleteLater()


class _FakeDiagnose(QWidget):
    def __init__(self):
        super().__init__()
        self.btn_archive = QPushButton()
        self.lbl_status = QLabel()
        self._items = [{"key": "x", "title": "X", "status": "ok", "detail": "d", "action": ""}]
        self._archive_worker = None

    save_archive = ui.DiagnoseWidget.save_archive
    _archive_preview_done = ui.DiagnoseWidget._archive_preview_done
    _archive_done = ui.DiagnoseWidget._archive_done


def _wire(monkeypatch):
    page = _FakeDiagnose()
    jobs = []
    monkeypatch.setattr(ui.gd_bg, "is_running", lambda worker: False)
    monkeypatch.setattr(ui.gd_bg, "submit",
                        lambda fn, done, parent=None: jobs.append((fn, done)) or object())
    monkeypatch.setattr(gd_support, "preview", lambda items=None: _plan())
    return page, jobs


def test_save_archive_previews_then_builds_only_checked(monkeypatch):
    page, jobs = _wire(monkeypatch)
    captured = []

    def fake_build(items=None, include=None, destination=None):
        captured.append({"items": items, "include": set(include or ())})
        return True, "support.zip"

    monkeypatch.setattr(gd_support, "build", fake_build)

    def accept_without_log(self):
        self._checks["gammadrilon.log"].setChecked(False)
        return QDialog.Accepted

    monkeypatch.setattr(ui.ArchivePreviewDialog, "exec_", accept_without_log)

    page.save_archive()
    assert not page.btn_archive.isEnabled()
    assert "Готовлю состав архива" in page.lbl_status.text()
    plan_job, plan_done = jobs.pop()
    plan_done(plan_job())
    assert not page.btn_archive.isEnabled()
    assert "Собираю архив" in page.lbl_status.text()

    build_job, build_done = jobs.pop()
    result = build_job()
    assert captured == [{"items": page._items, "include": {"diagnose.txt", "info.txt"}}]
    assert result == (True, "support.zip")
    build_done(result)
    assert page.btn_archive.isEnabled()
    assert "Архив готов" in page.lbl_status.text()


def test_cancelled_preview_writes_nothing(monkeypatch):
    page, jobs = _wire(monkeypatch)
    built = []
    monkeypatch.setattr(gd_support, "build", lambda *a, **k: built.append(1) or (True, "x"))
    monkeypatch.setattr(ui.ArchivePreviewDialog, "exec_", lambda self: QDialog.Rejected)

    page.save_archive()
    plan_job, plan_done = jobs.pop()
    plan_done(plan_job())

    assert built == []
    assert jobs == []
    assert page.btn_archive.isEnabled()
    assert "отменена" in page.lbl_status.text()


def test_preview_failure_restores_button(monkeypatch):
    page, jobs = _wire(monkeypatch)

    def boom(items=None):
        raise RuntimeError("диск")

    monkeypatch.setattr(gd_support, "preview", boom)

    page.save_archive()
    job, done = jobs.pop()
    done(job())

    assert page.btn_archive.isEnabled()
    assert "диск" in page.lbl_status.text()
