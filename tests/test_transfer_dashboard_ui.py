# -*- coding: utf-8 -*-
"""Импорт из «Утилит»: сначала показывает замену и только по подтверждению пишет."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import main as _gd_main  # noqa: E402,F401 — QT_PLUGIN_PATH
from PyQt5.QtWidgets import QApplication  # noqa: E402

import gd_extra_ui as ui  # noqa: E402

_APP = QApplication.instance() or QApplication([])


def _panel(monkeypatch, tmp_path):
    monkeypatch.setattr(ui.gd_extra, "timer_ms", lambda: 15.6)
    monkeypatch.setattr(ui.gd_paths, "mode_note", lambda: "")
    monkeypatch.setattr(ui.gd_profiles, "quiet_path", lambda: tmp_path / "quiet_hour.json")
    host = NS(config={}, _home_page=NS(reload=Mock()))
    return ui.ExtraPanel(host=host), host


def test_import_preview_is_shown_and_cancel_writes_nothing(monkeypatch, tmp_path):
    panel, host = _panel(monkeypatch, tmp_path)
    path = tmp_path / "transfer.json"
    path.write_text("{}", encoding="utf-8")
    plan = {"lines": ["Будут заменены: раскладка виджетов (строк: 2, плиток: 3).",
                      "Перед импортом сохранятся резервные копии: dashboard.before-import.json."]}
    preview = Mock(return_value=(True, plan))
    confirm = Mock(return_value=False)
    importer = Mock(return_value=(True, "импортировано"))
    monkeypatch.setattr(ui.gd_profiles, "preview_import", preview)
    monkeypatch.setattr(ui.gd_dialog, "confirm", confirm)
    monkeypatch.setattr(ui.gd_profiles, "import_all", importer)
    monkeypatch.setattr(ui.QFileDialog, "getOpenFileName", lambda *a: (str(path), ""))

    panel._import()

    preview.assert_called_once_with(str(path))
    title, text = confirm.call_args.args[1], confirm.call_args.args[2]
    assert title == ui.i18n.t("Импорт настроек")
    assert "раскладка виджетов" in text and "резервные копии" in text
    assert confirm.call_args.kwargs["confirm_text"] == ui.i18n.t("Импортировать")
    assert not importer.called and not host._home_page.reload.called
    assert "отменён" in panel.lbl_prof.text()
    panel.deleteLater()


def test_import_after_confirm_reloads_home_widgets(monkeypatch, tmp_path):
    panel, host = _panel(monkeypatch, tmp_path)
    path = tmp_path / "transfer.json"
    path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(ui.gd_profiles, "preview_import",
                        lambda p: (True, {"lines": ["Будут заменены: раскладка виджетов."]}))
    confirm = Mock(return_value=True)
    monkeypatch.setattr(ui.gd_dialog, "confirm", confirm)
    importer = Mock(return_value=(True, "импорт ок: виджеты"))
    monkeypatch.setattr(ui.gd_profiles, "import_all", importer)
    monkeypatch.setattr(ui.QFileDialog, "getOpenFileName", lambda *a: (str(path), ""))

    panel._import()

    assert confirm.called
    importer.assert_called_once_with(str(path), apply_settings=None)
    assert host._home_page.reload.call_count == 1
    assert "импорт ок" in panel.lbl_prof.text()
    panel.deleteLater()


def test_import_preview_failure_stops_before_confirm(monkeypatch, tmp_path):
    panel, host = _panel(monkeypatch, tmp_path)
    path = tmp_path / "bad.json"
    path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(ui.gd_profiles, "preview_import",
                        lambda p: (False, "это не файл настроек Gammadrilon"))
    confirm = Mock()
    importer = Mock()
    monkeypatch.setattr(ui.gd_dialog, "confirm", confirm)
    monkeypatch.setattr(ui.gd_profiles, "import_all", importer)
    monkeypatch.setattr(ui.QFileDialog, "getOpenFileName", lambda *a: (str(path), ""))

    panel._import()

    assert not confirm.called and not importer.called
    assert "не файл настроек" in panel.lbl_prof.text()
    panel.deleteLater()
