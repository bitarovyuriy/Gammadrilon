# -*- coding: utf-8 -*-
"""Профили лимита GPU на главном экране — взаимоисключающие.

Ряд сегментов строится независимыми кнопками, поэтому без отдельной логики
после клика по второму профилю первый оставался подсвеченным: на плитке
горели сразу три-четыре пресета.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtWidgets import QApplication, QPushButton, QWidget  # noqa: E402

import main as _gd_main  # noqa: E402,F401  — выставляет QT_PLUGIN_PATH
import gd_dashboard_ui as dash  # noqa: E402

_APP = QApplication.instance() or QApplication([])


class FakeSignal:
    def __init__(self):
        self.slots = []

    def connect(self, slot):
        self.slots.append(slot)

    def emit(self, name, ok):
        for slot in self.slots:
            slot(name, ok)


class FakePage:
    def __init__(self):
        self.applied = []
        self.profile_result = FakeSignal()

    def apply_profile(self, profile, *, source=None):
        self.source = source
        self.applied.append(profile)


class FakeBoard(QWidget):
    host = None

    def __init__(self, page=None):
        super().__init__()
        self.page = page

    def ensure_page(self, key):
        return self.page


def _buttons(*names):
    buttons = {}
    for name in names:
        button = QPushButton(name)
        button.setCheckable(True)       # как в _chips: иначе setChecked не держится
        buttons[name] = button
    return buttons


def test_only_one_segment_stays_checked():
    buttons = _buttons("quiet", "default", "game", "max")
    for button in buttons.values():
        button.setChecked(True)

    dash._select_only(buttons, "max")

    checked = [name for name, button in buttons.items() if button.isChecked()]
    assert checked == ["max"]


def test_empty_key_clears_all():
    buttons = _buttons("quiet", "max")
    for button in buttons.values():
        button.setChecked(True)

    dash._select_only(buttons, "")

    assert not any(button.isChecked() for button in buttons.values())


def test_pick_marks_one_profile_and_applies_it():
    page = FakePage()
    tile = dash.GpuLimitTile("w.gpu_limit", FakeBoard(page))

    tile._pick("game")

    assert page.applied == ["game"]
    assert page.source == _gd_main.i18n.t("Главный экран")
    checked = [key for key, button in tile.chips.items() if button.isChecked()]
    assert checked == ["game"]

    tile._pick("quiet")

    checked = [key for key, button in tile.chips.items() if button.isChecked()]
    assert checked == ["quiet"], "предыдущий профиль должен погаснуть"


def test_pick_without_page_does_not_leave_lit_button():
    tile = dash.GpuLimitTile("w.gpu_limit", FakeBoard(None))

    tile._pick("max")

    assert not any(button.isChecked() for button in tile.chips.values())


def test_power_tile_rejected_or_pending_click_keeps_last_readback():
    page = FakePage()
    tile = dash.PowerTile("w.power", FakeBoard(page))
    tile.show_snapshot({"profile": "eco"})
    tile.chips["boost"].click()
    assert [k for k, b in tile.chips.items() if b.isChecked()] == ["eco"]
    assert tile.selector.combo.currentData() == "eco"
    page.apply_profile = lambda *a, **kw: False
    tile.chips["normal"].click()
    assert [k for k, b in tile.chips.items() if b.isChecked()] == ["eco"]
    tile.show_snapshot({"profile": "boost"})
    assert [k for k, b in tile.chips.items() if b.isChecked()] == ["boost"]


def test_short_power_and_dns_row_fits_controls_across_resizes():
    # Сохранённая раскладка S, по половине ряда на CPU и DNS.
    board = FakeBoard()
    board.setStyleSheet(_gd_main.build_app_stylesheet())
    cpu = dash.PowerTile("w.power", board)
    dns = dash.DnsTile("w.dns", board)
    cpu.show_snapshot({"profile": "boost"})
    row = dash.RowWidget([(cpu, 6), (dns, 6)], dash.model.ROW_HEIGHTS["S"], board)
    board.resize(726, row.height())
    board.show()
    try:
        for width in (726, 452, 726):
            row.resize(width, row.height())
            _APP.processEvents()
            assert cpu.height() == dns.height() >= cpu.minimumSizeHint().height()
            controls = [cpu.selector.combo] if cpu.selector.combo.isVisible() else list(cpu.chips.values())
            for control in [*controls, dns.probe]:
                assert control.isVisible() and control.height() >= control.minimumSizeHint().height()
                # Кнопки сохраняли полную высоту, но их обрезал родительский селектор.
                while control is not row:
                    parent = control.parentWidget()
                    assert parent.rect().contains(control.geometry())
                    control = parent
    finally:
        board.close()


def test_power_tile_delayed_poll_cannot_undo_new_snapshot(monkeypatch):
    import gd_bg
    import gd_power
    jobs = []
    monkeypatch.setattr(gd_power, "state_snapshot", lambda: {"profile": "normal"})
    monkeypatch.setattr(gd_bg, "submit", lambda fn, done: jobs.append((fn(), done)))
    tile = dash.PowerTile("w.power", FakeBoard(FakePage()))
    tile.refresh_slow()
    tile.show_snapshot({"profile": "boost"})
    assert len(jobs) == 1
    old, deliver = jobs.pop()
    deliver(old)
    assert tile.selector.combo.currentData() == "boost"
    tile.refresh_slow()
    _, deliver = jobs.pop()
    deliver(OSError("unavailable"))
    assert tile.selector.combo.currentData() is None
