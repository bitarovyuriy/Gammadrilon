# -*- coding: utf-8 -*-
"""Устойчивость правил и профилей: повреждённые данные не роняют таблицу и таймер."""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import gd_profiles  # noqa: E402
import gd_rules  # noqa: E402


def _rule(trigger=None, condition=None, action=None, **extra):
    rule = gd_rules.new_rule()
    if trigger is not None:
        rule["trigger"] = trigger
    if condition is not None:
        rule["condition"] = condition
    if action is not None:
        rule["action"] = action
    rule.update(extra)
    return rule


def _use_data_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(gd_rules, "_base_dir", lambda: tmp_path)
    monkeypatch.setattr(gd_rules, "RECOVERY", "")


def test_load_rules_drops_broken_nested_records(tmp_path, monkeypatch):
    _use_data_dir(monkeypatch, tmp_path)
    good = _rule({"type": "process_start", "process": "game.exe"}, {"load_below": 50})
    broken = [
        "мусор",
        42,
        _rule(["process_start"]),
        _rule({"type": ["schedule"]}),
        _rule({"type": "schedule"}, {"load_below": 10**400}),
        _rule({"type": "schedule"}, enabled="false"),
        _rule({"type": "schedule"}, name=["not a name"]),
        _rule({"type": "schedule"}, id={}),
        _rule({"type": "schedule", "at": "23:00"}, {"load_below": "abc"}),
        _rule({"type": "schedule", "at": "23:00"}, {}, 5),
        _rule({"type": "schedule", "at": "23:00"}, "не словарь"),
        _rule({"type": "process_start", "process": ["game.exe"]}),
    ]
    gd_rules.rules_path().write_text(json.dumps([good, *broken], ensure_ascii=False),
                                     encoding="utf-8")

    loaded = gd_rules.load_rules()

    assert loaded == [good], "годное правило остаётся, повреждённые отбрасываются"
    for item in [good, *broken]:
        assert len(gd_rules.describe(item)) == 3, f"describe упал на {item!r}"


def test_string_false_rule_never_fires(tmp_path, monkeypatch):
    _use_data_dir(monkeypatch, tmp_path)
    monkeypatch.setattr(gd_rules, "battery_on_ac", lambda: True)
    engine = gd_rules.RuleEngine()
    engine.prime(datetime(2026, 1, 1, 21, 59, 59), watch_processes=False)
    rule = _rule({"type": "schedule", "at": "22:00"}, {}, enabled="false")

    assert not gd_rules.valid_rule(rule)
    assert engine.evaluate([rule], datetime(2026, 1, 1, 22, 0)) == []


def test_import_rejects_invalid_unicode_before_writing_rules(tmp_path, monkeypatch):
    _use_data_dir(monkeypatch, tmp_path)
    existing = _rule({"type": "schedule", "at": "23:00"})
    assert gd_rules.save_rules([existing])
    path = tmp_path / "in.json"
    path.write_text(json.dumps({"app": gd_profiles.APP_TAG,
                                "rules": [_rule(name="\udfff")]}), encoding="utf-8")

    ok, _ = gd_profiles.import_all(path)

    assert not ok
    assert gd_rules.load_rules() == [existing]


def test_evaluate_skips_damaged_rules_and_runs_valid(tmp_path, monkeypatch):
    _use_data_dir(monkeypatch, tmp_path)
    engine = gd_rules.RuleEngine()
    monkeypatch.setattr(gd_rules, "battery_on_ac", lambda: True)
    monkeypatch.setattr(engine, "_running_processes", set)
    engine.prime(datetime(2026, 1, 1, 21, 59, 59))
    valid = _rule({"type": "schedule", "at": "22:00"}, {})
    damaged = [
        _rule(["schedule"]),
        _rule({"type": "schedule", "at": "22:00"}, {"load_below": "abc"}),
        _rule({"type": "schedule", "at": "22:00"}, {}, 5),
    ]

    fired = engine.evaluate([*damaged, valid, "мусор"], datetime(2026, 1, 1, 22, 0))

    assert [rule for rule, _ in fired] == [valid]
    assert engine._last_check == datetime(2026, 1, 1, 22, 0)


def test_recovery_flag_clears_after_save_and_clean_load(tmp_path, monkeypatch):
    _use_data_dir(monkeypatch, tmp_path)
    gd_rules.rules_path().write_text("{битый json", encoding="utf-8")

    assert gd_rules.load_rules() == []
    assert gd_rules.RECOVERY == "backup"
    assert gd_rules.recovery_note()

    assert gd_rules.save_rules([]) is True
    assert gd_rules.RECOVERY == "", "успешное сохранение снимает пометку о восстановлении"
    assert gd_rules.recovery_note() == ""

    monkeypatch.setattr(gd_rules, "RECOVERY", "backup")
    gd_rules.rules_path().write_text("[]", encoding="utf-8")
    assert gd_rules.load_rules() == []
    assert gd_rules.RECOVERY == "", "чистая загрузка снимает пометку о восстановлении"


def test_new_process_rule_does_not_fire_for_already_running_process(tmp_path, monkeypatch):
    _use_data_dir(monkeypatch, tmp_path)
    current = {"old.exe"}
    engine = gd_rules.RuleEngine()
    monkeypatch.setattr(gd_rules, "battery_on_ac", lambda: True)
    monkeypatch.setattr(engine, "_running_processes", lambda: set(current))
    engine.prime(datetime(2026, 1, 1, 12, 0))
    current.add("game.exe")

    # Холостой тик не читает процессы. При включении первым снимком станет текущее состояние.
    assert engine.evaluate([], datetime(2026, 1, 1, 12, 0, 3)) == []
    assert not engine._seen

    rule = _rule({"type": "process_start", "process": "game.exe"}, {})
    assert engine.evaluate([rule], datetime(2026, 1, 1, 12, 0, 6)) == []
    assert engine.evaluate([rule], datetime(2026, 1, 1, 12, 0, 9)) == []

    # А вот запуск процесса после правила уже считается новым событием.
    current.discard("game.exe")
    engine.evaluate([rule], datetime(2026, 1, 1, 12, 0, 12))
    current.add("game.exe")
    fired = engine.evaluate([rule], datetime(2026, 1, 1, 12, 0, 15))
    assert [item for item, _ in fired] == [rule]


def test_recent_fires_skips_bad_utf8_and_non_dict_records(tmp_path, monkeypatch):
    _use_data_dir(monkeypatch, tmp_path)
    log = gd_rules.log_path()
    good = {"ts": "2026-01-01T10:00:00", "rule": "r", "action": "a", "result": "ok"}
    log.write_text("\n".join([
        json.dumps("строка"),
        json.dumps(5),
        json.dumps(["x"]),
        json.dumps(good),
    ]) + "\n", encoding="utf-8")

    assert gd_rules.recent_fires() == [good]

    log.write_bytes(b"\xff\xfe\x00bad")
    assert gd_rules.recent_fires() == [], "нечитаемый UTF-8 не должен ронять журнал"
    entry = gd_rules.log_fire(_rule(), "ok")
    assert entry["result"] == "ok", "log_fire тоже переживает битый файл"


def test_first_evaluate_uses_passed_now(tmp_path, monkeypatch):
    _use_data_dir(monkeypatch, tmp_path)
    engine = gd_rules.RuleEngine()
    monkeypatch.setattr(gd_rules, "battery_on_ac", lambda: True)
    monkeypatch.setattr(engine, "_running_processes", set)
    moment = datetime(2026, 1, 1, 22, 0, 0)

    engine.evaluate([], now=moment)

    assert engine._last_check == moment, "первый evaluate должен брать переданное now"


def test_import_all_filters_damaged_rules_and_mentions_dropped(tmp_path, monkeypatch):
    _use_data_dir(monkeypatch, tmp_path)
    monkeypatch.setattr(gd_profiles, "quiet_path", lambda: tmp_path / "quiet_hour.json")
    valid = _rule({"type": "process_start", "process": "game.exe"}, {})
    payload = {
        "app": gd_profiles.APP_TAG,
        "rules": [
            valid,
            "мусор",
            7,
            _rule(["process_start"]),
            _rule({"type": "schedule", "at": "23:00"}, {"load_below": "abc"}),
            _rule({"type": "schedule", "at": "23:00"}, {}, 5),
        ],
    }
    path = tmp_path / "in.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    ok, msg = gd_profiles.import_all(path)

    assert ok, msg
    assert gd_rules.load_rules() == [valid]
    assert "отброшено" in msg and "5" in msg, f"потеря мусора не названа: {msg}"


def test_import_all_does_not_wipe_rules_when_all_records_are_garbage(tmp_path, monkeypatch):
    _use_data_dir(monkeypatch, tmp_path)
    monkeypatch.setattr(gd_profiles, "quiet_path", lambda: tmp_path / "quiet_hour.json")
    existing = _rule({"type": "on_battery"}, {})
    assert gd_rules.save_rules([existing]) is True
    path = tmp_path / "in.json"
    path.write_text(json.dumps({
        "app": gd_profiles.APP_TAG,
        "rules": ["мусор", _rule(["process_start"])],
    }, ensure_ascii=False), encoding="utf-8")

    ok, msg = gd_profiles.import_all(path)

    assert not ok
    assert "повреждённых" in msg, msg
    assert gd_rules.load_rules() == [existing], "пустой список не должен затирать правила"


def test_import_all_reports_broken_rules_section(tmp_path, monkeypatch):
    _use_data_dir(monkeypatch, tmp_path)
    monkeypatch.setattr(gd_profiles, "quiet_path", lambda: tmp_path / "quiet_hour.json")
    path = tmp_path / "in.json"
    path.write_text(json.dumps({
        "app": gd_profiles.APP_TAG,
        "rules": {"trigger": {"type": "on_battery"}},
    }, ensure_ascii=False), encoding="utf-8")

    ok, msg = gd_profiles.import_all(path)

    assert not ok
    assert "правила" in msg.lower() and "повреждён" in msg, msg


def test_quiet_hour_string_enabled_is_not_enabled(tmp_path, monkeypatch):
    _use_data_dir(monkeypatch, tmp_path)
    monkeypatch.setattr(gd_profiles, "quiet_path", lambda: tmp_path / "quiet_hour.json")
    path = tmp_path / "in.json"
    path.write_text(json.dumps({
        "app": gd_profiles.APP_TAG,
        "quiet_hour": {"enabled": "false", "start": "23:00", "end": "08:00"},
    }, ensure_ascii=False), encoding="utf-8")

    ok, msg = gd_profiles.import_all(path)

    assert ok, msg
    assert "тихий час" in msg.lower() and "безопасным" in msg, msg
    quiet = gd_profiles.load_quiet()
    assert quiet["enabled"] is False
    assert not gd_profiles.in_window(quiet, datetime(2026, 1, 1, 23, 30))
    assert not gd_profiles.in_window(
        {"enabled": "false", "start": "23:00", "end": "08:00"},
        datetime(2026, 1, 1, 23, 30),
    )

    # Испорченный файл на диске и прямая запись тоже не включают режим строкой.
    assert gd_profiles.save_quiet({"enabled": "false", "start": "23:00", "end": "08:00"})
    assert gd_profiles.load_quiet()["enabled"] is False
    gd_profiles.quiet_path().write_text(json.dumps({
        "enabled": "false", "start": "23:00", "end": "08:00", "applied": "yes",
    }), encoding="utf-8")
    quiet = gd_profiles.load_quiet()
    assert quiet["enabled"] is False and quiet["applied"] is False


def test_import_all_reports_garbage_quiet_hour(tmp_path, monkeypatch):
    _use_data_dir(monkeypatch, tmp_path)
    monkeypatch.setattr(gd_profiles, "quiet_path", lambda: tmp_path / "quiet_hour.json")
    path = tmp_path / "in.json"
    path.write_text(json.dumps({
        "app": gd_profiles.APP_TAG,
        "quiet_hour": {"enabled": True, "start": "25:99", "end": "не время"},
    }, ensure_ascii=False), encoding="utf-8")

    ok, msg = gd_profiles.import_all(path)

    assert not ok
    assert "тихий час" in msg.lower(), msg
    assert not gd_profiles.quiet_path().exists(), "мусор не должен записываться как настройка"


def test_import_all_saves_valid_quiet_hour(tmp_path, monkeypatch):
    _use_data_dir(monkeypatch, tmp_path)
    monkeypatch.setattr(gd_profiles, "quiet_path", lambda: tmp_path / "quiet_hour.json")
    path = tmp_path / "in.json"
    path.write_text(json.dumps({
        "app": gd_profiles.APP_TAG,
        "quiet_hour": {"enabled": True, "start": "23:00", "end": "08:00", "applied": False},
    }, ensure_ascii=False), encoding="utf-8")

    ok, msg = gd_profiles.import_all(path)

    assert ok, msg
    quiet = gd_profiles.load_quiet()
    assert quiet["enabled"] is True
    assert gd_profiles.in_window(quiet, datetime(2026, 1, 1, 23, 30))


def test_export_import_reports_dns_not_transferred(tmp_path, monkeypatch):
    _use_data_dir(monkeypatch, tmp_path)
    monkeypatch.setattr(gd_profiles, "quiet_path", lambda: tmp_path / "quiet_hour.json")
    monkeypatch.setattr(gd_rules, "load_rules", lambda: [])
    monkeypatch.setattr(gd_profiles, "load_quiet", lambda: {})
    monkeypatch.setattr(gd_profiles, "_read_autoclean", lambda: {})
    import gd_dns

    state = {"iface": "Ethernet", "mode": "static", "servers": ["1.1.1.1"]}
    monkeypatch.setattr(gd_dns, "current_state", lambda: dict(state))
    out = tmp_path / "export.json"

    ok, _msg = gd_profiles.export_all(out)
    data = json.loads(out.read_text(encoding="utf-8"))
    assert ok and data["dns"] == state

    ok, msg = gd_profiles.import_all(out)
    assert ok, msg
    assert "DNS" in msg and "не перенесён" in msg, f"потеря DNS не названа: {msg}"

    only_dns = tmp_path / "dns_only.json"
    only_dns.write_text(json.dumps({"app": gd_profiles.APP_TAG, "dns": state}),
                        encoding="utf-8")
    ok, msg = gd_profiles.import_all(only_dns)
    assert not ok and "DNS" in msg and "не перенесён" in msg, msg
