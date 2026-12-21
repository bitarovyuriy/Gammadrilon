# -*- coding: utf-8 -*-
"""З7 ревью 3.6.3: плитка CS2 показывает частичное применение по can_revert."""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import main as _gd_main  # noqa: E402,F401 — выставляет QT_PLUGIN_PATH до PyQt5
from PyQt5.QtWidgets import QApplication, QWidget  # noqa: E402

import gd_dashboard_ui as dash  # noqa: E402
import gd_i18n as i18n  # noqa: E402

_APP = QApplication.instance() or QApplication([])


class FakePage:
    def __init__(self):
        self.toggles = 0

    def toggle(self):
        self.toggles += 1
        return True


class FakeBoard(QWidget):
    host = None

    def __init__(self, page):
        super().__init__()
        self.page = page
        self.opened = []

    def ensure_page(self, key):
        return self.page

    def open_tab(self, key):
        self.opened.append(key)


class _NoTimer:
    @staticmethod
    def singleShot(ms, fn):  # noqa: N802 — имя из Qt
        pass


def _tile(monkeypatch, snapshot, page=None):
    page = page or FakePage()
    board = FakeBoard(page)
    monkeypatch.setattr(dash.gd_cs2, "snapshot", lambda: snapshot)
    monkeypatch.setattr(dash, "QTimer", _NoTimer)
    return dash.Cs2Tile("w.cs2", board), page, board


def test_partial_cs2_tile_shows_partial_and_reverts(monkeypatch):
    monkeypatch.setattr(i18n, "_current", "ru")
    snapshot = {
        "items": {"game_mode": True, "game_dvr": False, "fs_opt": False},
        "managed_items": ["game_mode", "game_dvr"],
        "can_revert": True,
        "missing_power": None,
    }
    tile, page, board = _tile(monkeypatch, snapshot)

    tile.refresh_slow()

    assert tile.value.text() == "ЧАСТИЧНО"
    assert tile.value.text() != "ВЫКЛ"
    assert tile.btn.text() == "Выключить"
    assert tile.btn.text() != "Включить"
    assert tile.line.text() == i18n.t("w.cs2.count", v0=1, v1=3)
    assert tile.state.text() == ""

    tile.btn.click()

    assert page.toggles == 1
    assert board.opened == []


def test_partial_without_backup_offers_apply(monkeypatch):
    monkeypatch.setattr(i18n, "_current", "ru")
    snapshot = {
        "items": {"game_mode": True, "game_dvr": False},
        "managed_items": ["game_mode", "game_dvr"],
        "can_revert": False,
        "missing_power": None,
    }
    tile, page, _board = _tile(monkeypatch, snapshot)

    tile.refresh_slow()

    assert tile.value.text() == "ВЫКЛ"
    assert tile.btn.text() == "Включить"

    tile.btn.click()

    assert page.toggles == 1
