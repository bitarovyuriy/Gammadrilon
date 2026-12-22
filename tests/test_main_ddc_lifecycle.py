# -*- coding: utf-8 -*-
"""Ревью 3.6.3, К3 и З6: полный путь DDC и жизненный цикл разделов «Утилит»."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace as NS

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# main до PyQt5: выставляет путь к плагинам на не-ASCII пути
import main as gd_main  # noqa: E402
import gd_bg  # noqa: E402
import gd_extra  # noqa: E402
import gd_i18n as i18n  # noqa: E402
import gd_profiles  # noqa: E402
import gd_rules  # noqa: E402

from PyQt5.QtCore import Qt  # noqa: E402
from PyQt5.QtWidgets import QApplication, QComboBox, QLabel, QSlider  # noqa: E402

# QApplication держим в модульной переменной: локальный объект соберёт GC
_APP = QApplication.instance() or QApplication([])

import gd_utils_ui  # noqa: E402


# --- К3: сохранённый второй монитор DDC --------------------------------------

class _FakeMonitor:
    def __init__(self, description: str, level):
        self.description = description
        self.supported = True
        self.level = level
        self.reads = 0

    def brightness(self):
        self.reads += 1
        return self.level


class _FakeDdc:
    def __init__(self, monitors, problem: str = ""):
        self.monitors = monitors
        self.problem = problem


class _DdcHost:
    """Мини-окно с настоящими виджетами и методами MainWindow по DDC."""

    _ddc_probe_done = gd_main.MainWindow._ddc_probe_done
    _fill_ddc_pick = gd_main.MainWindow._fill_ddc_pick
    _picked_ddc_monitor = gd_main.MainWindow._picked_ddc_monitor
    _activate_ddc_monitor = gd_main.MainWindow._activate_ddc_monitor
    _ddc_level_read = gd_main.MainWindow._ddc_level_read
    _ddc_failed = gd_main.MainWindow._ddc_failed
    on_ddc_monitor_picked = gd_main.MainWindow.on_ddc_monitor_picked
    set_value_text = staticmethod(gd_main.MainWindow.set_value_text)

    def __init__(self, settings=None):
        self.config = {"settings": dict(settings or {})}
        self.ddc_pick = QComboBox()
        self.ddc_pick.currentIndexChanged.connect(self.on_ddc_monitor_picked)
        self.ddc_slider = QSlider(Qt.Horizontal)
        self.ddc_slider.setRange(0, 100)
        self.ddc_slider.setEnabled(False)
        self.ddc_hint = QLabel()
        self.ddc_value = QLabel()
        self._ddc = None
        self._ddc_monitor = None
        self._ddc_loading = True
        self._ddc_pending = None
        self._ddc_last_ok = 0
        self.saved = 0

    def bind_text(self, widget, key: str) -> None:
        widget.setText(i18n.t(key))

    def _save_config(self) -> None:
        self.saved += 1


def test_saved_second_ddc_monitor_is_selected_and_gets_async_brightness(monkeypatch):
    first = _FakeMonitor("Первый", 40)
    second = _FakeMonitor("Второй", 73)
    ddc = _FakeDdc([first, second])
    jobs = []
    monkeypatch.setattr(gd_bg, "submit", lambda fn, done, **kw: jobs.append((fn, done)))
    host = _DdcHost({"ddc_monitor": 1})

    gd_main.MainWindow._ddc_probe_done(host, (ddc, first, first.brightness()))

    assert host.ddc_pick.currentIndex() == 1
    assert host.ddc_pick.currentText() == "Второй"
    assert host._ddc_monitor is second
    assert not host.ddc_slider.isEnabled()
    assert len(jobs) == 1, "восстановление выбора не должно запускать лишнее чтение"
    assert host.saved == 0, "пересборка списка не выбор пользователя"

    monitor, level = jobs[0][0]()
    assert monitor is second
    assert level == 73
    jobs[0][1]((monitor, level))

    assert host._ddc_monitor is second
    assert host._ddc_last_ok == 73
    assert host._ddc_pending == 73
    assert host.ddc_slider.value() == 73
    assert host.ddc_slider.isEnabled()
    assert host.ddc_hint.text() == "Экран: Второй"
    assert second.reads == 1
    assert first.reads == 1


def test_saved_second_ddc_monitor_wins_even_if_first_cannot_report(monkeypatch):
    first = _FakeMonitor("Первый", None)
    second = _FakeMonitor("Второй", 60)
    ddc = _FakeDdc([first, second])
    jobs = []
    monkeypatch.setattr(gd_bg, "submit", lambda fn, done, **kw: jobs.append((fn, done)))
    host = _DdcHost({"ddc_monitor": 1})

    gd_main.MainWindow._ddc_probe_done(host, (ddc, first, None))

    assert host._ddc_monitor is second
    assert len(jobs) == 1
    monitor, level = jobs[0][0]()
    assert monitor is second and level == 60
    jobs[0][1]((monitor, level))
    assert host.ddc_slider.value() == 60
    assert host._ddc_last_ok == 60
    assert host.ddc_slider.isEnabled()


def test_ddc_combo_choice_reads_selected_monitor(monkeypatch):
    first = _FakeMonitor("Первый", 30)
    second = _FakeMonitor("Второй", 80)
    ddc = _FakeDdc([first, second])
    jobs = []
    monkeypatch.setattr(gd_bg, "submit", lambda fn, done, **kw: jobs.append((fn, done)))
    host = _DdcHost({"ddc_monitor": 0})

    gd_main.MainWindow._ddc_probe_done(host, (ddc, first, 30))
    assert host._ddc_monitor is first
    assert host.ddc_slider.value() == 30
    assert not jobs

    host.ddc_pick.setCurrentIndex(1)

    assert host.config["settings"]["ddc_monitor"] == 1
    assert host.config["settings"]["ddc_monitor_key"] == "второй"
    assert host.saved == 1
    assert host._ddc_monitor is second
    assert len(jobs) == 1
    monitor, level = jobs[0][0]()
    assert monitor is second and level == 80
    jobs[0][1]((monitor, level))
    assert host.ddc_slider.value() == 80
    assert host.ddc_slider.isEnabled()
    assert host.ddc_hint.text() == "Экран: Второй"


# --- З6: жизненный цикл внутренних разделов «Утилит» -------------------------

def _make_utils(monkeypatch, tmp_path):
    monkeypatch.setattr(gd_bg, "submit", lambda *a, **k: None)
    monkeypatch.setattr(gd_bg, "is_running", lambda *a, **k: False)
    monkeypatch.setattr(gd_rules, "_base_dir", lambda: tmp_path)
    monkeypatch.setattr(gd_rules, "load_rules", lambda: [])
    monkeypatch.setattr(gd_rules, "recovery_note", lambda: "")
    monkeypatch.setattr(gd_rules, "recent_fires", lambda: [])
    monkeypatch.setattr(gd_extra, "timer_ms", lambda: 15.6)
    monkeypatch.setattr(gd_profiles, "load_quiet", lambda: {})
    return gd_utils_ui.UtilsWidget(standalone=False, host=None)


def test_real_internal_tab_switching_drives_section_lifecycle(monkeypatch, tmp_path):
    utils = _make_utils(monkeypatch, tmp_path)
    tabs = utils._tabs

    assert utils.section_widget("games") is None
    assert utils.section_widget("rules") is None

    tabs.setCurrentIndex(utils.SECTION_INDEX["games"])
    games = utils.section_widget("games")
    assert games is not None
    assert type(games).__name__ == "Cs2Widget"
    assert games._timer.isActive(), "Cs2Widget.activate() должен запускать таймер игры"

    tabs.setCurrentIndex(utils.SECTION_INDEX["rules"])
    rules = utils.section_widget("rules")
    assert rules is not None
    assert type(rules).__name__ == "RulesWidget"
    assert not games._timer.isActive(), "уход с вкладки обязан останавливать таймер CS2"
    assert utils.section_widget("games") is games

    tabs.setCurrentIndex(utils.SECTION_INDEX["games"])
    assert utils.section_widget("games") is games
    assert games._timer.isActive(), "возврат на вкладку снова активирует раздел"

    utils.deactivate()
    assert not games._timer.isActive()
    utils.activate()
    assert games._timer.isActive()

    utils.deactivate()
    utils.deleteLater()
    _APP.processEvents()


def test_rule_log_result_updates_rules_section_through_section_widget(monkeypatch, tmp_path):
    fires = []
    logged = []

    def log_fire(rule, result):
        logged.append((rule, result))
        fires.insert(0, {
            "ts": "2026-12-21T10:30:00",
            "rule": rule.get("name"),
            "action": "CPU",
            "result": result,
        })

    monkeypatch.setattr(gd_bg, "submit", lambda *a, **k: None)
    monkeypatch.setattr(gd_bg, "is_running", lambda *a, **k: False)
    monkeypatch.setattr(gd_rules, "_base_dir", lambda: tmp_path)
    monkeypatch.setattr(gd_rules, "load_rules", lambda: [])
    monkeypatch.setattr(gd_rules, "recovery_note", lambda: "")
    monkeypatch.setattr(gd_rules, "recent_fires", lambda: list(fires))
    monkeypatch.setattr(gd_rules, "log_fire", log_fire)
    monkeypatch.setattr(gd_extra, "timer_ms", lambda: 15.6)
    monkeypatch.setattr(gd_profiles, "load_quiet", lambda: {})

    utils = gd_utils_ui.UtilsWidget(standalone=False, host=None)
    utils.show_section("rules")
    page = utils.section_widget("rules")
    assert page is not None
    assert page.log.count() == 1
    assert "Пока ничего" in page.log.item(0).text()

    rule = {"name": "Игровой режим"}
    result = "«Игровой режим»: профиль CPU применён"
    host = NS(_utils_page=utils)

    gd_main.MainWindow._log_rule_result(host, rule, result)

    assert logged == [(rule, result)]
    assert page.log.count() == 1
    text = page.log.item(0).text()
    assert "Игровой режим" in text
    assert "профиль CPU применён" in text
    assert "Пока ничего" not in text

    utils.deleteLater()
    _APP.processEvents()
