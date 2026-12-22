# -*- coding: utf-8 -*-
"""Несколько мониторов: подпись ползунка и привязка настроек к устройству."""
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
import gd_bg  # noqa: E402
import gd_ddc  # noqa: E402
import gd_gamma_ui as gamma_ui  # noqa: E402
import gd_i18n as i18n  # noqa: E402

from PyQt5.QtCore import Qt  # noqa: E402
from PyQt5.QtWidgets import QApplication, QComboBox, QLabel, QSlider  # noqa: E402

_APP = QApplication.instance() or QApplication([])


class _Panel:
    def __init__(self, description: str, device_id: str, level, index: int):
        self.description = description
        self.device_id = device_id
        self.level = level
        self.index = index
        self.supported = True
        self.reads = 0

    def brightness(self):
        self.reads += 1
        return self.level


class _Ddc:
    def __init__(self, monitors):
        self.monitors = monitors
        self.problem = ""


class _Host:
    _ddc_probe_done = gd_main.MainWindow._ddc_probe_done
    _fill_ddc_pick = gd_main.MainWindow._fill_ddc_pick
    _picked_ddc_monitor = gd_main.MainWindow._picked_ddc_monitor
    _activate_ddc_monitor = gd_main.MainWindow._activate_ddc_monitor
    _ddc_level_read = gd_main.MainWindow._ddc_level_read
    _ddc_failed = gd_main.MainWindow._ddc_failed
    on_ddc_monitor_picked = gd_main.MainWindow.on_ddc_monitor_picked
    set_value_text = staticmethod(gd_main.MainWindow.set_value_text)

    def __init__(self, settings=None, monitors=()):
        self.config = {"settings": dict(settings or {})}
        self._ddc = _Ddc(list(monitors))
        self.ddc_pick = QComboBox()
        self.ddc_pick.currentIndexChanged.connect(self.on_ddc_monitor_picked)
        self.ddc_slider = QSlider(Qt.Horizontal)
        self.ddc_slider.setRange(0, 100)
        self.ddc_slider.setEnabled(False)
        self.ddc_hint = QLabel()
        self.ddc_value = QLabel()
        self._ddc_monitor = None
        self._ddc_loading = True
        self._ddc_pending = None
        self._ddc_last_ok = None
        self.saved = 0

    def bind_text(self, widget, key: str) -> None:
        widget.setText(i18n.t(key))

    def _save_config(self) -> None:
        self.saved += 1


def test_monitor_key_prefers_device_and_separates_duplicates():
    dell = NS(description="DELL U2720Q", device_id=r"MONITOR\DEL\123")
    lg = NS(description="LG 27GL850", device_id=r"MONITOR\GSM\456")
    assert gd_ddc.monitor_key(dell) == r"monitor\del\123"
    assert gd_ddc.monitor_key(dell) != gd_ddc.monitor_key(lg)

    bare_a = NS(description="Generic PnP Monitor")
    bare_b = NS(description="Generic PnP Monitor")
    assert gd_ddc.monitor_key(bare_a, [bare_a, bare_b]) == "generic pnp monitor#1"
    assert gd_ddc.monitor_key(bare_b, [bare_a, bare_b]) == "generic pnp monitor#2"
    assert gd_ddc.monitor_key(NS(description="", device_id="")) == ""


def test_reconnected_screen_is_found_by_key_not_by_old_index(monkeypatch):
    dell = _Panel("DELL U2720Q", r"MONITOR\DEL\123", 64, 1)
    lg = _Panel("LG 27GL850", r"MONITOR\GSM\456", 20, 0)
    # Порядок после переподключения другой: старый индекс 1 указывает на LG.
    monitors = [lg, dell]
    host = _Host({"ddc_monitor": 1, "ddc_monitor_key": r"MONITOR\DEL\123"}, monitors)
    jobs = []
    monkeypatch.setattr(gd_bg, "submit", lambda fn, done, **kw: jobs.append((fn, done)))

    gd_main.MainWindow._ddc_probe_done(host, (_Ddc(monitors), lg, lg.brightness()))

    assert host.ddc_pick.currentIndex() == 1
    assert host.ddc_pick.currentText() == "DELL U2720Q"
    assert host._ddc_monitor is dell
    assert len(jobs) == 1 and host.saved == 0
    monitor, level = jobs[0][0]()
    assert monitor is dell and level == 64
    jobs[0][1]((monitor, level))
    assert host.ddc_slider.value() == 64
    assert host.ddc_slider.isEnabled()
    assert host.ddc_hint.text() == "Экран: DELL U2720Q"


def test_foreign_model_is_not_bound_automatically_and_slider_waits_for_choice(monkeypatch):
    lg = _Panel("LG 27GL850", r"MONITOR\GSM\456", 30, 0)
    monitors = [lg]
    host = _Host({"ddc_monitor": 1, "ddc_monitor_key": r"MONITOR\DEL\123"}, monitors)
    jobs = []
    monkeypatch.setattr(gd_bg, "submit", lambda fn, done, **kw: jobs.append((fn, done)))

    gd_main.MainWindow._ddc_probe_done(host, (_Ddc(monitors), lg, lg.brightness()))

    assert host._ddc_monitor is None
    assert host._ddc_pending is None
    assert not host.ddc_slider.isEnabled()
    assert not host.ddc_pick.isHidden()
    assert host.ddc_pick.count() == 1 and host.ddc_pick.currentIndex() == -1
    assert "не найден" in host.ddc_hint.text()
    assert not jobs, "чужой экран не должен автоматически получать чтение/настройку"

    # Пресет с сохранённой яркостью DDC не применяется к чужой модели.
    applied = []
    monkeypatch.setattr(gamma_ui, "set_backlight", lambda *a, **k: applied.append(a))
    fake = NS(
        config={"presets": [{"name": "Ночь", "ddc": 40, "brightness": 1.0,
                             "contrast": 1.0, "gamma": 1.0, "temperature": 6500,
                             "shadow": 0}]},
        preset_combo=NS(blockSignals=Mock(), setCurrentIndex=Mock()),
        shadow_slider=NS(blockSignals=Mock(), setValue=Mock()),
        _cancel_cat_vision=lambda: None,
        animate_to=Mock(), set_status=Mock(),
        _reset_running=False, _change_locked=False,
        _auto_prev_index=0, _auto_display=None, current_preset_index=0,
        _gamma_origin=("UI", False),
        _ddc_monitor=host._ddc_monitor, _ddc_pending=host._ddc_pending,
    )
    gamma_ui.GammaControls.apply_preset_by_index(fake, 0)
    assert not applied, "настройка DDC не должна уйти на другую модель"

    # Человек сам выбрал этот экран — теперь привязка сохраняется под его ключ.
    host.ddc_pick.setCurrentIndex(0)
    assert host.saved == 1
    assert host.config["settings"]["ddc_monitor"] == 0
    assert host.config["settings"]["ddc_monitor_key"] == r"monitor\gsm\456"
    assert host._ddc_monitor is lg and len(jobs) == 1
    monitor, level = jobs[0][0]()
    assert monitor is lg and level == 30
    jobs[0][1]((monitor, level))
    assert host.ddc_slider.value() == 30 and host.ddc_slider.isEnabled()
    assert host.ddc_hint.text() == "Экран: LG 27GL850"


def test_single_screen_without_saved_key_is_selected_and_labelled(monkeypatch):
    panel = _Panel("DELL U2720Q", r"MONITOR\DEL\123", 45, 0)
    host = _Host({}, [panel])
    monkeypatch.setattr(gd_bg, "submit", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("одного экрана не нужно перечитывать")))

    gd_main.MainWindow._ddc_probe_done(host, (_Ddc([panel]), panel, 45))

    assert host._ddc_monitor is panel
    assert host.ddc_pick.currentIndex() == 0
    assert host.ddc_pick.isHidden()
    assert host.ddc_slider.isEnabled() and host.ddc_slider.value() == 45
    assert host.ddc_hint.text() == "Экран: DELL U2720Q"


def test_monitor_without_description_is_still_shown_by_number():
    panel = _Panel("", "", 50, 2)
    assert gamma_ui.monitor_title(panel, 2) == "Монитор 3"
    assert gamma_ui.monitor_hint_text(panel, 2) == "Экран: Монитор 3"


def test_gamma_scope_and_screen_hint_are_in_the_ui():
    source = Path(gd_main.__file__).read_text(encoding="utf-8")
    assert "Действует на все экраны: программная коррекция изображения." in source
    assert "ddc_monitor_key" in gd_main.SETTINGS_NOT_TRANSFERABLE
