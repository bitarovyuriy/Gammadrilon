# -*- coding: utf-8 -*-
"""Пауза автоматики: правила не догоняют события за время паузы."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import gd_pause  # noqa: E402
import gd_rules  # noqa: E402
import main as gd_main  # noqa: E402


def test_pause_stores_deadline_without_touching_other_settings():
    config = {"settings": {"auto_profiles_on": True, "modes": [{"id": "x"}]}}

    assert not gd_pause.paused(config, now=1000.0)
    assert gd_pause.start(config, 30, now=1000.0) == 2800.0
    assert gd_pause.paused(config, now=2799.0)
    assert gd_pause.remaining(config, now=1000.0) == 1800
    assert not gd_pause.paused(config, now=2800.0)
    assert gd_pause.remaining(config, now=2800.0) == 0
    assert config["settings"]["auto_profiles_on"] is True
    assert config["settings"]["modes"] == [{"id": "x"}]

    gd_pause.resume(config)
    assert not gd_pause.paused(config) and gd_pause.until(config) == 0


def test_pause_refuses_nonpositive_interval():
    import pytest

    with pytest.raises(ValueError):
        gd_pause.start({"settings": {}}, 0)


class _RuleWindow:
    def __init__(self):
        self.config = {"settings": {"automation_paused_until": 0}}
        self.fired = []

    _rules_tick = gd_main.MainWindow._rules_tick

    def _run_rule_action(self, rule):
        self.fired.append(rule["id"])
        return "ok"

    def _log_rule_result(self, rule, result):
        pass


def test_paused_rules_tick_does_not_replay_started_processes(monkeypatch):
    current = {"already.exe"}
    engine = gd_rules.RuleEngine()
    monkeypatch.setattr(engine, "_running_processes", lambda: set(current))
    engine.prime()

    game = gd_rules.new_rule()
    game["trigger"] = {"type": "process_start", "process": "game.exe"}
    later = gd_rules.new_rule()
    later["trigger"] = {"type": "process_start", "process": "later.exe"}
    rules = [game, later]
    monkeypatch.setattr(gd_rules, "load_rules", lambda: rules)

    window = _RuleWindow()
    window._rule_engine = engine
    gd_pause.start(window.config, 30)

    current.add("game.exe")
    window._rules_tick()
    assert window.fired == [], "запуск во время паузы не должен сработать"

    gd_pause.resume(window.config)
    window._rules_tick()
    assert window.fired == [], "после возобновления старый запуск не догоняется"

    current.add("later.exe")
    window._rules_tick()
    assert window.fired == [later["id"]], "новый запуск после возобновления работает"
    window._rules_tick()
    assert window.fired == [later["id"]]
