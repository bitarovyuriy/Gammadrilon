"""Режимы: перенос, привязки и разрешение пресетов без номера строки."""
from copy import deepcopy
import json

import pytest

import main
import gd_presets


def custom():
    return {"id": "cut1", "name": "Кино", "gamma": "night", "cpu": "normal", "gpu": "",
            "ddc": 32, "hz": 60}


def config():
    cfg = deepcopy(main.DEFAULT_CONFIG)
    cfg["settings"]["modes"] = [custom()]
    cfg["settings"]["mode_apps"] = [{"exe": "Test.exe", "mode_id": "cut1"}]
    return cfg


def test_builtins_have_real_targets_and_return_is_not_a_preset():
    import gd_modes
    cfg = config()
    assert set(gd_modes.BUILTINS) == {"edit", "game", "night", "eco", "normal"}
    assert gd_modes.targets(cfg, "edit") == {"gamma": "original", "cpu": "boost", "gpu": "game"}
    assert gd_modes.targets(cfg, "game")["hz"] == "max"
    assert gd_modes.targets(cfg, "night")["ddc"] < 50
    assert gd_modes.targets(cfg, "eco") == {"cpu": "eco", "gpu": "quiet"}
    assert gd_modes.targets(cfg, "normal") == {}
    cfg["presets"].reverse()
    assert gd_modes.targets(cfg, "cut1") == {"gamma": (0.75, 0.85, 1.08, 4500, 0),
                                             "cpu": "normal", "ddc": 32, "hz": 60}
    assert gd_modes.for_app(cfg, "teST.EXE") == "cut1"
    cfg["settings"]["auto_profiles_on"] = False
    assert not gd_modes.for_app(cfg, "test.exe")
    cfg["presets"] = [p for p in cfg["presets"] if p["id"] != "night"]
    with pytest.raises(ValueError):
        gd_modes.targets(cfg, "cut1")


@pytest.mark.parametrize("key,value", [("cpu", "bad"), ("gpu", []), ("ddc", True), ("ddc", -2),
                                      ("hz", 9999), ("gamma", {}), ("name", " "), ("id", "eco")])
def test_invalid_mode_import_rejected(key, value):
    cfg = config()
    cfg["settings"]["modes"][0][key] = value
    assert gd_presets.import_error(cfg)


def test_round_trip_and_conflicting_bindings(tmp_path, monkeypatch):
    import gd_modes
    cfg = config()
    assert gd_presets.import_error(cfg) == ""
    cfg["settings"]["mode_apps"].append({"exe": "TEST.exe", "mode_id": "game"})
    assert gd_presets.import_error(cfg)
    cfg["settings"]["mode_apps"].pop()
    p = tmp_path / "presets.json"
    monkeypatch.setattr(main.gd_paths, "migrate_legacy_config", lambda: None)
    monkeypatch.setattr(main, "config_path", lambda: p)
    p.write_text(json.dumps(cfg), encoding="utf-8")
    loaded = main.load_config()
    assert gd_modes.targets(loaded, "cut1") == gd_modes.targets(cfg, "cut1")
    assert gd_modes.for_app(loaded, "test.exe") == "cut1"
    cfg["settings"]["mode_apps"] = [None, {"exe": "../x.exe", "mode_id": "cut1"}]
    cfg["settings"]["modes"].append(None)
    p.write_text(json.dumps(cfg), encoding="utf-8")
    loaded = main.load_config()
    assert loaded["settings"]["mode_apps"] == [] and loaded["settings"]["modes"] == [custom()]
