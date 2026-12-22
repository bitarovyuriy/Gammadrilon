# -*- coding: utf-8 -*-
"""Трей: меню режимов (встроенные и свои) без открытия главного окна."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import main as gd_main  # noqa: E402
from PyQt5.QtWidgets import QApplication  # noqa: E402

import gd_i18n as i18n  # noqa: E402
import gd_tray  # noqa: E402

_APP = QApplication.instance() or QApplication([])


def _tray():
    tray = gd_tray.TrayAssistant(parent=None)
    tray._blink_timer.stop()
    return tray


def test_menu_lists_builtin_and_custom_modes_and_emits_selection():
    tray = _tray()
    requested = []
    tray.modeRequested.connect(requested.append)
    modes = {"normal": i18n.t("Обычный"), "edit": i18n.t("Монтаж"),
             "game": i18n.t("Игра"), "night": i18n.t("Ночь"),
             "eco": i18n.t("Экономия"), "custom1": "Кино"}
    tray.set_modes(modes, active="game")

    assert tray._mode_menu.title() == i18n.t("tray.mode_menu")
    assert [action.text() for action in tray._mode_menu.actions()] == [
        i18n.t("Обычный"), i18n.t("Монтаж"), i18n.t("Игра"),
        i18n.t("Ночь"), i18n.t("Экономия"), "Кино"]
    assert tray._mode_actions["game"].isChecked()
    assert not tray._mode_actions["custom1"].isChecked()

    tray._mode_actions["custom1"].trigger()
    assert requested == ["custom1"]

    tray.set_active_mode("night")
    assert tray._mode_actions["night"].isChecked()
    assert not tray._mode_actions["game"].isChecked()
    tray.hide()
    tray.deleteLater()


def test_menu_about_to_show_signal_and_retranslate_keep_modes():
    tray = _tray()
    shown = []
    tray.menuAboutToShow.connect(lambda: shown.append(1))
    tray._menu.aboutToShow.emit()
    assert shown == [1]

    tray.set_modes([("night", i18n.t("Ночь")), ("custom1", "Кино")], active="night")
    tray.retranslate()
    assert "custom1" in tray._mode_actions
    assert tray._mode_actions["night"].isChecked()
    assert tray._mode_menu.title() == i18n.t("tray.mode_menu")
    tray.hide()
    tray.deleteLater()


def test_main_syncs_modes_and_tray_click_uses_tray_source_without_window():
    config = {"settings": {"modes": [{"id": "custom1", "name": "Кино"}], "mode_apps": []}}
    win = NS(config=config, changes=NS(uid="night", mode=Mock(return_value=True)),
             tray=NS(set_modes=Mock()), show_window=Mock(), _report_failure=Mock())

    gd_main.MainWindow._sync_tray_modes(win)

    modes, active = win.tray.set_modes.call_args.args
    assert modes["edit"] == i18n.t("Монтаж") and modes["custom1"] == "Кино"
    assert active == "night"

    gd_main.MainWindow.on_tray_mode(win, "game")
    win.changes.mode.assert_called_once_with(
        "game", origin=i18n.t("трей"), announce=True)
    assert not win.show_window.called


def test_restore_tray_rebuilds_menu_and_checks_active_mode():
    class FakeTray:
        def __init__(self):
            self.calls = []

        def hide(self):
            self.calls.append("hide")

        def show(self):
            self.calls.append("show")

        def retranslate(self):
            self.calls.append("retranslate")

    win = NS(tray=FakeTray(), status=[],
             set_status=lambda text, **kw: win.status.append(text),
             _sync_tray_modes=Mock())
    gd_main.MainWindow._restore_tray(win)

    assert win.tray.calls == ["hide", "show", "retranslate"]
    assert win._sync_tray_modes.call_count == 1
    assert "Explorer" in win.status[0]


def test_tray_connections_are_wired_in_build_tray_source():
    source = Path(gd_main.__file__).read_text(encoding="utf-8")
    assert "modeRequested.connect(self.on_tray_mode)" in source
    assert "menuAboutToShow.connect(self._sync_tray_modes)" in source
    assert "def on_tray_mode" in source and "def _sync_tray_modes" in source
