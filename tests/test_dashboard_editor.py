# -*- coding: utf-8 -*-
"""Редактор главного экрана: заметный ресайз, отмена перемещения, охрана строк."""
from __future__ import annotations

import copy
import os
import sys
from pathlib import Path
from types import SimpleNamespace as NS

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import main as _gd_main  # noqa: E402,F401 — QT_PLUGIN_PATH
from PyQt5.QtCore import QEvent, Qt  # noqa: E402
from PyQt5.QtGui import QKeyEvent  # noqa: E402
from PyQt5.QtWidgets import QApplication  # noqa: E402

import gd_dashboard as model  # noqa: E402
import gd_dashboard_ui as ui  # noqa: E402

_APP = QApplication.instance() or QApplication([])


def _board(monkeypatch, tmp_path, layout=None):
    monkeypatch.setattr(model, "layout_path", lambda: tmp_path / "dashboard.json")
    layout = layout or model.default_layout()
    assert model.save_layout(layout)
    monkeypatch.setattr(ui.gd_metrics, "start", lambda: None)
    board = ui.DashboardWidget(NS(config={"settings": {}, "presets": []}))
    board._timer.stop()
    board._on_tick = lambda: None
    return board


def test_drag_move_then_undo_restores_model_and_saved_file(monkeypatch, tmp_path):
    board = _board(monkeypatch, tmp_path)
    board.set_edit(True)
    before = copy.deepcopy(board.layout_model)
    assert not board.btn_undo.isEnabled()
    assert board.btn_undo.isVisible() or not board.isVisible()

    tile = board._tiles["w.gamma"]
    board._drag_tile = tile
    board._drop_target = (1, 0)
    board.drag_drop()

    assert board.layout_model != before
    assert model.load_layout(tmp_path / "dashboard.json") == board.layout_model
    assert board.btn_undo.isEnabled()

    board.undo_layout()

    assert board.layout_model == before
    assert model.load_layout(tmp_path / "dashboard.json") == before
    assert not board.btn_undo.isEnabled()
    board.close()


def test_ctrl_z_undoes_last_move_only_while_editing(monkeypatch, tmp_path):
    board = _board(monkeypatch, tmp_path)
    before = copy.deepcopy(board.layout_model)
    board.set_edit(True)
    board._drag_tile = board._tiles["w.gamma"]
    board._drop_target = (1, 0)
    board.drag_drop()
    assert board.layout_model != before

    board.set_edit(False)
    board.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Z, Qt.ControlModifier))
    assert board.layout_model != before, "вне правки Ctrl+Z не должен менять раскладку"

    board.set_edit(True)
    event = QKeyEvent(QEvent.KeyPress, Qt.Key_Z, Qt.ControlModifier)
    board.keyPressEvent(event)
    assert board.layout_model == before
    assert event.isAccepted()
    board.close()


def test_resize_handle_is_wide_badge_counts_columns_and_undo_restores(monkeypatch, tmp_path):
    layout = {"version": 1, "rows": [
        {"h": "M", "tiles": [{"id": "w.gamma", "w": 7}, {"id": "w.cpu", "w": 5}]},
    ]}
    board = _board(monkeypatch, tmp_path, layout=layout)
    board.set_edit(True)
    before = copy.deepcopy(board.layout_model)
    tile = board._tiles["w.cpu"]
    assert tile.handle.width() == 10
    assert not tile.handle.isHidden()
    assert tile.resize_badge.isHidden()

    board.begin_resize(tile)
    assert not tile.resize_badge.isHidden()
    assert "из 12" in tile.resize_badge.text()

    board.resize_preview(tile, 200)
    assert board.layout_model != before
    assert tile.resize_badge.text().startswith("Ширина:")
    assert model.load_layout(tmp_path / "dashboard.json") == before, (
        "живой предпросмотр не должен писать файл до отпускания ручки")

    board.end_resize()
    assert board.layout_model != before
    assert model.load_layout(tmp_path / "dashboard.json") == board.layout_model
    assert board._tiles["w.cpu"].resize_badge.isHidden()
    assert board.btn_undo.isEnabled()

    board.undo_layout()
    assert board.layout_model == before
    assert model.load_layout(tmp_path / "dashboard.json") == before
    board.close()


def test_save_failure_is_reported_instead_of_silent_success(monkeypatch, tmp_path):
    board = _board(monkeypatch, tmp_path)
    board.set_edit(True)
    before = copy.deepcopy(board.layout_model)
    monkeypatch.setattr(model, "save_layout", lambda layout, path=None: False)

    board._drag_tile = board._tiles["w.gamma"]
    board._drop_target = (1, 0)
    board.drag_drop()

    assert board.layout_model != before
    assert "не сохранена" in board.hint.text()
    assert not board.hint.isHidden()
    board.close()


def test_row_height_floor_and_dynamic_fit_never_go_below_base(monkeypatch, tmp_path):
    board = _board(monkeypatch, tmp_path)
    board.show()
    for width in (520, 720, 1280):
        board.resize(width, 800)
        _APP.processEvents()
        for row in board._row_widgets:
            assert row.height() >= row._base_height
            for tile, _cols in row.items:
                assert tile.geometry().bottom() < row.height()
    board.close()
