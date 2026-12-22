# -*- coding: utf-8 -*-
"""Регрессии панели «Утилиты»: тихий час, таймер, сброс и кнопки сброса."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import main  # noqa: E402
import gd_extra_ui as ui  # noqa: E402
import gd_i18n as i18n  # noqa: E402
import gd_profiles  # noqa: E402

_APP = None


def app():
    global _APP
    from PyQt5.QtWidgets import QApplication

    _APP = QApplication.instance() or QApplication([])
    return _APP


def make_panel(monkeypatch, tmp_path, host=None, quiet=None):
    app()
    quiet_file = tmp_path / "quiet_hour.json"
    monkeypatch.setattr(gd_profiles, "quiet_path", lambda: quiet_file)
    if quiet is not None:
        assert gd_profiles.save_quiet(quiet)
    monkeypatch.setattr(ui.gd_extra, "timer_ms", lambda: 15.6)
    monkeypatch.setattr(ui.gd_paths, "mode_note", lambda: "")
    return ui.ExtraPanel(host=host)


def _quiet_tick_window():
    return NS(_reset_running=False, is_quitting=False, _quiet_cpu_worker=None,
              _quiet_apply=Mock(), _quiet_release=Mock())


def test_pause_controls_call_host_and_show_remaining(monkeypatch, tmp_path):
    state = {"remaining": 125}
    host = NS(
        automation_pause_remaining=lambda: state["remaining"],
        pause_automation=lambda minutes: state.update(remaining=int(minutes) * 60),
        resume_automation=lambda: state.update(remaining=0),
    )
    panel = make_panel(monkeypatch, tmp_path, host=host)

    assert "осталось 2 мин 05 с" in panel.lbl_pause.text()
    assert panel.btn_pause_resume.isEnabled()
    panel._pause_buttons[1].click()       # 30 минут
    assert state["remaining"] == 1800
    assert "осталось 30 мин 00 с" in panel.lbl_pause.text()
    panel.btn_pause_resume.click()
    assert state["remaining"] == 0
    assert "активны" in panel.lbl_pause.text()
    assert not panel.btn_pause_resume.isEnabled()
    panel.deleteLater()


def test_pause_card_is_safe_without_host(monkeypatch, tmp_path):
    panel = make_panel(monkeypatch, tmp_path, host=None)
    assert "главного окна" in panel.lbl_pause.text()
    assert not panel.btn_pause_resume.isEnabled()
    assert all(not button.isEnabled() for button in panel._pause_buttons)
    panel.deleteLater()


@pytest.mark.parametrize("start,end", [
    ("25:99", "08:00"),
    ("abc", "08:00"),
    ("23:00", "24:00"),
    ("23:00", "7:5"),
])
def test_quiet_rejects_invalid_schedule_without_saving(monkeypatch, tmp_path, start, end):
    panel = make_panel(monkeypatch, tmp_path, quiet={
        "enabled": True, "start": "23:00", "end": "08:00", "applied": True})
    panel.ed_start.setText(start)
    panel.ed_end.setText(end)
    panel.ed_start.editingFinished.emit()

    saved = gd_profiles.load_quiet()
    assert saved == {"enabled": True, "start": "23:00", "end": "08:00", "applied": True}
    assert panel.lbl_quiet.text() == i18n.t(
        "Ошибка: {v0}", v0=i18n.t("ЧЧ:ММ, например 23:30"))
    assert panel.ed_start.text() == start
    assert panel.chk_quiet.isChecked()
    panel.deleteLater()


def test_quiet_empty_time_fields_fall_back_to_defaults(monkeypatch, tmp_path):
    panel = make_panel(monkeypatch, tmp_path, quiet={
        "enabled": True, "start": "22:00", "end": "07:00", "applied": True})
    panel.ed_start.setText("")
    panel.ed_end.setText("")
    panel.ed_start.editingFinished.emit()

    saved = gd_profiles.load_quiet()
    assert (saved["start"], saved["end"]) == ("23:00", "08:00")
    assert saved["applied"] is True
    panel.deleteLater()


def test_quiet_uncheck_keeps_applied_so_main_releases(monkeypatch, tmp_path):
    panel = make_panel(monkeypatch, tmp_path, quiet={
        "enabled": True, "start": "00:00", "end": "23:59", "applied": True})
    panel.chk_quiet.setChecked(False)

    saved = gd_profiles.load_quiet()
    assert saved["enabled"] is False
    assert saved["applied"] is True, "applied нужен main._quiet_tick для возврата яркости и ЭКО"

    window = _quiet_tick_window()
    main.MainWindow._quiet_tick(window)
    window._quiet_apply.assert_not_called()
    window._quiet_release.assert_called_once()
    assert window._quiet_release.call_args.args[0]["enabled"] is False
    panel.deleteLater()


def test_quiet_schedule_edit_keeps_applied_and_does_not_reapply(monkeypatch, tmp_path):
    panel = make_panel(monkeypatch, tmp_path, quiet={
        "enabled": True, "start": "23:00", "end": "08:00", "applied": True})
    panel.ed_start.setText("22:00")
    panel.ed_end.setText("07:00")
    panel.ed_end.editingFinished.emit()

    saved = gd_profiles.load_quiet()
    assert (saved["start"], saved["end"]) == ("22:00", "07:00")
    assert saved["applied"] is True

    window = _quiet_tick_window()
    monkeypatch.setattr(gd_profiles, "in_window", lambda data: True)
    main.MainWindow._quiet_tick(window)
    window._quiet_apply.assert_not_called()
    window._quiet_release.assert_not_called()

    monkeypatch.setattr(gd_profiles, "in_window", lambda data: False)
    main.MainWindow._quiet_tick(window)
    window._quiet_release.assert_called_once()
    panel.deleteLater()


@pytest.mark.parametrize("target", [True, False])
def test_timer_refusal_reverts_checkbox(monkeypatch, tmp_path, target):
    import gd_toast

    panel = make_panel(monkeypatch, tmp_path)
    record = Mock()
    toast = Mock()
    monkeypatch.setattr(ui.gd_journal, "record", record)
    monkeypatch.setattr(gd_toast, "show_toast", toast)
    monkeypatch.setattr(ui.gd_extra, "set_timer_resolution", lambda enabled: (False, 156250))

    panel.chk_timer.blockSignals(True)
    panel.chk_timer.setChecked(not target)
    panel.chk_timer.blockSignals(False)
    panel.chk_timer.setChecked(target)

    assert panel.chk_timer.isChecked() is (not target)
    assert record.call_count == 1
    assert toast.call_args.args == (i18n.t("toast.timer_failed"), "warn")
    assert panel.lbl_net.text() == i18n.t(
        "Не удалось изменить точность таймера: система отказала (сейчас {v0}).",
        v0=i18n.t("{v0} мс", v0=15.625))
    panel.deleteLater()


def test_timer_success_keeps_checkbox_state(monkeypatch, tmp_path):
    import gd_toast

    panel = make_panel(monkeypatch, tmp_path)
    monkeypatch.setattr(ui.gd_journal, "record", Mock())
    monkeypatch.setattr(gd_toast, "show_toast", Mock())
    monkeypatch.setattr(ui.gd_extra, "set_timer_resolution", lambda enabled: (True, 5000))

    panel.chk_timer.setChecked(True)
    assert panel.chk_timer.isChecked()
    panel.deleteLater()


@pytest.mark.parametrize("flag", ["_reset_running", "is_quitting"])
def test_reset_refusal_shows_outcome_instead_of_hanging(monkeypatch, tmp_path, flag):
    host = NS(reset_everything=Mock(), **{flag: True})
    confirm = Mock(return_value=True)
    monkeypatch.setattr(ui.gd_dialog, "confirm", confirm)
    panel = make_panel(monkeypatch, tmp_path, host=host)

    panel._reset_all()

    confirm.assert_not_called()
    host.reset_everything.assert_not_called()
    expected = (i18n.t("Сброс не выполнен") + " — " + i18n.t("занято: операция уже выполняется")
                if flag == "_reset_running" else i18n.t("Сброс не выполнен"))
    assert panel.lbl_prof.text() == expected
    assert not panel._reset_pending
    assert not panel._reset_watchdog.isActive()
    panel.deleteLater()


def test_reset_accepted_async_then_finishes(monkeypatch, tmp_path):
    host = NS(_reset_running=False, is_quitting=False)
    callbacks = []

    def reset_everything(on_done=None):
        host._reset_running = True
        callbacks.append(on_done)

    host.reset_everything = reset_everything
    monkeypatch.setattr(ui.gd_dialog, "confirm", Mock(return_value=True))
    panel = make_panel(monkeypatch, tmp_path, host=host)

    panel._reset_all()
    assert panel.lbl_prof.text() == i18n.t("Возвращаю изменения…")
    assert panel._reset_pending
    assert panel._reset_watchdog.isActive()
    assert len(callbacks) == 1

    host._reset_running = False
    callbacks[0]({"done": ["CPU"], "errors": [], "ok": True})
    assert "CPU" in panel.lbl_prof.text()
    assert not panel._reset_pending
    assert not panel._reset_watchdog.isActive()
    panel.deleteLater()


def test_reset_without_callback_times_out(monkeypatch, tmp_path):
    host = NS(reset_everything=Mock(return_value=None))
    monkeypatch.setattr(ui.gd_dialog, "confirm", Mock(return_value=True))
    panel = make_panel(monkeypatch, tmp_path, host=host)

    panel._reset_all()
    assert panel.lbl_prof.text() == i18n.t("Возвращаю изменения…")
    assert panel._reset_pending
    assert panel._reset_watchdog.isActive()

    panel._reset_timed_out()
    assert panel.lbl_prof.text() == i18n.t("Сброс не выполнен")
    assert not panel._reset_pending
    panel.deleteLater()


def test_reset_exception_reports_error(monkeypatch, tmp_path):
    host = NS(reset_everything=Mock(side_effect=RuntimeError("нет связи")))
    monkeypatch.setattr(ui.gd_dialog, "confirm", Mock(return_value=True))
    panel = make_panel(monkeypatch, tmp_path, host=host)

    panel._reset_all()
    assert "нет связи" in panel.lbl_prof.text()
    assert not panel._reset_pending
    assert not panel._reset_watchdog.isActive()
    panel.deleteLater()


def test_both_reset_buttons_are_distinct_and_wired(monkeypatch, tmp_path):
    calls = []

    def reset_everything(on_done=None):
        calls.append("all")
        assert on_done is not None
        on_done({"done": ["CPU"], "errors": [], "ok": True})

    def reset_app_settings():
        calls.append("settings")
        return True, "reset ok"

    host = NS(_reset_running=False, is_quitting=False,
              reset_everything=reset_everything, config={},
              reset_app_settings=reset_app_settings)
    monkeypatch.setattr(ui.gd_dialog, "confirm", Mock(return_value=True))
    monkeypatch.setattr(ui.QMessageBox, "question", Mock(return_value=ui.QMessageBox.Yes))
    panel = make_panel(monkeypatch, tmp_path, host=host)

    assert panel.btn_reset.text() == i18n.t("Сбросить всё")
    assert panel.btn_reset_defaults.text() == i18n.t("Сбросить к умолчанию")
    assert panel.btn_reset is not panel.btn_reset_defaults

    panel.btn_reset.click()
    panel.btn_reset_defaults.click()
    assert calls == ["all", "settings"]
    panel.deleteLater()
