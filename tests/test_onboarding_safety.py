# -*- coding: utf-8 -*-
"""Экран первого запуска: безопасность фоновой диагностики и сохранение настроек.

Закрытый во время проверки диалог не должен уничтожать работающий QThread;
тема и автозапуск меняются только по «Понятно»; отказ save_fn не глотается.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import main as _gd_main  # noqa: E402,F401 — выставляет QT_PLUGIN_PATH до PyQt5
from PyQt5.QtWidgets import QApplication, QDialog, QWidget  # noqa: E402

import gd_bg  # noqa: E402
import gd_diagnose  # noqa: E402
import gd_onboarding  # noqa: E402

_APP = QApplication.instance() or QApplication([])


class StubWindow(QWidget):
    """Окно-заглушка с теми же методами, что зовёт gd_onboarding.run."""

    def __init__(self):
        super().__init__()
        self.themes = []
        self.statuses = []

    def apply_theme(self, name):
        self.themes.append(name)

    def set_status(self, text, ok=True):
        self.statuses.append((text, ok))


def _fake_exec(monkeypatch, *, accepted, theme=None, startup=None, done=None):
    """Подменить модальный exec_(): диалог заполняется как руками пользователя."""
    seen = {}

    def exec_(dialog):
        seen["dialog"] = dialog
        seen["initial_theme"] = dialog.theme_combo.currentData()
        seen["initial_startup"] = dialog.chk_startup.isChecked()
        if theme is not None:
            dialog.theme_combo.setCurrentIndex(dialog.theme_combo.findData(theme))
        if startup is not None:
            dialog.chk_startup.setChecked(startup)
        if done is not None:
            dialog.chk.setChecked(done)
        return QDialog.Accepted if accepted else QDialog.Rejected

    monkeypatch.setattr(gd_onboarding.FirstRunDialog, "exec_", exec_)
    return seen


def test_should_show_handles_missing_and_none_settings():
    assert gd_onboarding.should_show({}) is True
    assert gd_onboarding.should_show({"settings": None}) is True
    assert gd_onboarding.should_show({"settings": {}}) is True
    assert gd_onboarding.should_show({"settings": {"first_run_done": True}}) is False


def test_mark_done_repairs_none_settings_and_reports_false_save():
    config = {"settings": None}
    calls = []

    def failing_save(data):
        calls.append(data)
        return False

    result = gd_onboarding.mark_done(config, failing_save)

    assert result is config
    assert config["settings"]["first_run_done"] is True
    assert calls == [config]
    assert "False" in gd_onboarding.last_save_error()


def test_mark_done_reports_save_exception():
    config = {"settings": {}}

    def broken_save(_data):
        raise OSError("диск занят")

    gd_onboarding.mark_done(config, broken_save)

    assert config["settings"]["first_run_done"] is True
    assert gd_onboarding.last_save_error() == "OSError: диск занят"


def test_dialog_starts_with_saved_theme():
    dialog = gd_onboarding.FirstRunDialog(None, theme="light")
    assert dialog.theme_combo.currentData() == "light"

    fallback = gd_onboarding.FirstRunDialog(None, theme="unknown")
    assert fallback.theme_combo.currentData() == "dark"


def test_run_reject_keeps_settings_and_does_not_call_back(monkeypatch):
    config = {"settings": {"theme": "dark", "start_with_windows": False}}
    seen = _fake_exec(monkeypatch, accepted=False, theme="light", startup=True, done=True)
    calls = {"save": 0, "theme": [], "startup": []}

    def save(_data):
        calls["save"] += 1

    shown = gd_onboarding.run(
        config, save,
        startup_fn=lambda on: calls["startup"].append(on),
        apply_theme=lambda name: calls["theme"].append(name))

    assert shown is True
    assert config["settings"] == {"theme": "dark", "start_with_windows": False}
    assert calls == {"save": 0, "theme": [], "startup": []}
    assert seen["initial_theme"] == "dark"


def test_run_accept_applies_and_saves_theme_and_startup(monkeypatch):
    config = {"settings": {"theme": "dark", "start_with_windows": False}}
    _fake_exec(monkeypatch, accepted=True, theme="light", startup=True, done=False)
    saved = []
    themes = []
    startup_calls = []

    shown = gd_onboarding.run(
        config, lambda data: saved.append(dict(data["settings"])),
        startup_fn=lambda on: startup_calls.append(on) or "",
        apply_theme=themes.append)

    assert shown is True
    assert config["settings"]["theme"] == "light"
    assert config["settings"]["start_with_windows"] is True
    assert "first_run_done" not in config["settings"]
    assert themes == ["light"]
    assert startup_calls == [True]
    assert saved == [{"theme": "light", "start_with_windows": True}]


def test_run_uses_window_apply_theme_when_callback_missing(monkeypatch):
    config = {"settings": {"theme": "dark"}}
    _fake_exec(monkeypatch, accepted=True, theme="light", done=False)
    window = StubWindow()

    shown = gd_onboarding.run(config, parent=window)

    assert shown is True
    assert window.themes == ["light"]
    assert config["settings"]["theme"] == "light"


def test_run_force_shows_after_first_run_done(monkeypatch):
    config = {"settings": {"first_run_done": True, "theme": "light"}}
    seen = _fake_exec(monkeypatch, accepted=False)

    assert gd_onboarding.run(config) is False
    assert "dialog" not in seen

    assert gd_onboarding.run(config, force=True) is True
    assert seen["initial_theme"] == "light"


def test_run_accept_marks_done_and_diagnoses_save_failure(monkeypatch):
    config = {"settings": {}}
    _fake_exec(monkeypatch, accepted=True, done=True)
    window = StubWindow()
    saved = []

    def failing_save(data):
        saved.append(data)
        return False

    shown = gd_onboarding.run(
        config, failing_save, parent=window, apply_theme=lambda name: None)

    assert shown is True
    assert config["settings"]["first_run_done"] is True
    assert config["settings"]["theme"] == "dark"
    assert len(saved) == 1
    assert gd_onboarding.last_save_error()
    message, ok = window.statuses[-1]
    assert ok is False
    assert "не сохранены" in message


def test_run_reports_startup_failure_and_keeps_flag(monkeypatch):
    config = {"settings": {"theme": "dark", "start_with_windows": False}}
    _fake_exec(monkeypatch, accepted=True, startup=True, done=False)
    window = StubWindow()
    startup_calls = []

    def failing_startup(on):
        startup_calls.append(on)
        return "нет прав"

    gd_onboarding.run(
        config, parent=window, startup_fn=failing_startup,
        apply_theme=lambda name: None)

    assert startup_calls == [True]
    assert config["settings"]["start_with_windows"] is False
    message, ok = window.statuses[-1]
    assert ok is False
    assert "Автозапуск не изменён" in message
    assert "нет прав" in message


def test_run_handles_none_settings(monkeypatch):
    config = {"settings": None}
    _fake_exec(monkeypatch, accepted=True, done=True, startup=False)

    shown = gd_onboarding.run(config, apply_theme=lambda name: None)

    assert shown is True
    assert config["settings"]["first_run_done"] is True
    assert config["settings"]["theme"] == "dark"


def test_diagnostics_worker_has_no_dialog_parent_and_is_kept(monkeypatch):
    dialog = gd_onboarding.FirstRunDialog(None)
    sentinel = object()
    captured = {}

    def fake_submit(fn, on_done, parent=None):
        captured["fn"] = fn
        captured["done"] = on_done
        captured["parent"] = parent
        return sentinel

    monkeypatch.setattr(gd_bg, "submit", fake_submit)

    dialog._run_diag()

    assert captured["fn"] is gd_diagnose.report_text
    assert captured["parent"] is None
    assert dialog._diag_worker is sentinel
    assert dialog.btn_diag.isEnabled() is False

    captured["done"]("OK  Windows: Windows 11")

    assert dialog.btn_diag.isEnabled() is True
    assert "Windows 11" in dialog.diag.toPlainText()


def test_diagnostics_result_after_dialog_deleted_is_ignored(monkeypatch):
    from PyQt5 import sip

    dialog = gd_onboarding.FirstRunDialog(None)
    captured = {}

    def fake_submit(fn, on_done, parent=None):
        captured["done"] = on_done
        return object()

    monkeypatch.setattr(gd_bg, "submit", fake_submit)
    dialog._run_diag()
    sip.delete(dialog)

    captured["done"]("результат после закрытия")
