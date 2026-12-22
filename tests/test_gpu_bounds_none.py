# -*- coding: utf-8 -*-
"""К4 ревью 3.6.3: отсутствующие номинал и границы мощности не ломают вкладку GPU."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import main as _gd_main  # noqa: E402,F401 — выставляет QT_PLUGIN_PATH до PyQt5
from PyQt5.QtWidgets import QApplication  # noqa: E402

import gd_bg  # noqa: E402
import gd_gpu_ui  # noqa: E402
import gd_i18n as i18n  # noqa: E402
import gd_metrics  # noqa: E402

_APP = QApplication.instance() or QApplication([])


def _state(**overrides):
    state = {
        "name": "Test GPU", "temp": 40.0, "clock": 1500.0, "clock_mem": None,
        "pl": 300.0, "pl_min": 100.0, "pl_max": 366.0, "pl_default": 300.0,
        "util": 5.0, "mem_used": None, "mem_total": None,
    }
    state.update(overrides)
    return state


def _page(monkeypatch, state):
    monkeypatch.setattr(i18n, "_current", "ru")
    monkeypatch.setattr(gd_bg, "submit", lambda *args, **kwargs: None)
    monkeypatch.setattr(gd_bg, "is_running", lambda worker: False)
    monkeypatch.setattr(gd_metrics, "gpu", lambda: None)
    monkeypatch.setattr(gd_metrics, "gpu_unavailable", lambda: False)
    monkeypatch.setattr(gd_metrics, "gpu_status", lambda: {
        "available": True, "stale": False, "age": 0, "state": state})
    page = gd_gpu_ui.GpuWidget(standalone=False, config={})
    page._tick()
    return page


@pytest.mark.parametrize("mode", ["none", "absent"])
def test_missing_power_bounds_disable_controls_without_exception(monkeypatch, mode):
    state = _state(pl=300.0, pl_min=None, pl_max=None, pl_default=None)
    if mode == "absent":
        for key in ("pl_min", "pl_max", "pl_default"):
            state.pop(key, None)

    page = _page(monkeypatch, state)

    assert page.lbl_pl.text() == i18n.t("{v0:.0f} Вт", v0=300.0)
    assert page.lbl_range.text() == i18n.t("сейчас {v3:.0f} Вт", v3=300.0)
    assert "Номинал" not in page.lbl_range.text()
    assert "диапазон" not in page.lbl_range.text()
    assert not page.sl_pl.isEnabled()
    assert not page.btn_apply.isEnabled()
    assert all(not button.isEnabled() for button in page.profile_btns.values())
    page.deleteLater()


def test_missing_nominal_still_shows_bounds_and_enables_controls(monkeypatch):
    page = _page(monkeypatch, _state(pl=300.0, pl_min=100.0, pl_max=366.0,
                                     pl_default=None))

    expected = (
        i18n.t("диапазон {v1:.0f}–{v2:.0f} Вт", v1=100.0, v2=366.0)
        + " · " + i18n.t("сейчас {v3:.0f} Вт", v3=300.0)
    )
    assert page.lbl_range.text() == expected
    assert "Номинал" not in page.lbl_range.text()
    assert page.sl_pl.isEnabled()
    assert page.btn_apply.isEnabled()
    assert all(button.isEnabled() for button in page.profile_btns.values())
    page.deleteLater()


def test_missing_power_and_bounds_shows_dashes(monkeypatch):
    page = _page(monkeypatch, _state(pl=None, pl_min=None, pl_max=None,
                                     pl_default=None))

    assert page.lbl_pl.text() == "—"
    assert page.lbl_range.text() == ""
    assert not page.sl_pl.isEnabled()
    assert not page.btn_apply.isEnabled()
    page.deleteLater()


def test_profile_rejected_when_driver_reports_no_bounds(monkeypatch):
    page = _page(monkeypatch, _state(pl=300.0, pl_min=None, pl_max=None,
                                     pl_default=None))
    events = []
    page.profile_result.connect(lambda name, ok: events.append((name, ok)))

    result = gd_gpu_ui.GpuWidget._on_profile(page, "game")

    assert result is False
    assert events == [("game", False)]
    assert "границы" in page.bottom_status.text()
    assert gd_gpu_ui.GpuWidget.profile_failure(page)["category"] == "driver"
    page.deleteLater()
