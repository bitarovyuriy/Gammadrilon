# -*- coding: utf-8 -*-
"""Перенос раскладки виджетов: экспорт, предпросмотр импорта, бэкапы, старые/битые файлы."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import gd_dashboard as dash  # noqa: E402
import gd_paths  # noqa: E402
import gd_profiles  # noqa: E402
import gd_rules  # noqa: E402


def _paths(monkeypatch, root: Path):
    root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(dash, "layout_path", lambda: root / "dashboard.json")
    monkeypatch.setattr(gd_rules, "rules_path", lambda: root / "rules.json")
    monkeypatch.setattr(gd_rules, "_base_dir", lambda: root)
    monkeypatch.setattr(gd_profiles, "quiet_path", lambda: root / "quiet_hour.json")
    monkeypatch.setattr(gd_profiles, "_base_dir", lambda: root)
    monkeypatch.setattr(gd_paths, "config_path", lambda: root / "presets.json")
    return root


def _close_paths(monkeypatch, src: Path | None = None):
    import gd_dns

    if src is not None:
        (src / "autoclean.json").write_text('{"enabled": true}', encoding="utf-8")
    monkeypatch.setattr(gd_dns, "current_state", lambda: {})


def _layout(marker: int) -> dict:
    layout = dash.default_layout()
    for row in layout["rows"]:
        row["tiles"][0]["w"] = max(1, min(12, row["tiles"][0].get("w", 4)))
    layout["rows"][0]["tiles"][0]["id"] = "w.gamma"
    layout["rows"][0]["tiles"][0]["w"] = 8
    layout["rows"][0]["tiles"].append({"id": "w.cs2", "w": 4})
    layout["rows"][1]["h"] = "S" if marker % 2 else "L"
    return dash.normalize(layout)


def _transfer_file(tmp_path, payload: dict) -> Path:
    path = tmp_path / "transfer.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def test_export_includes_widget_layout_and_format_5(tmp_path, monkeypatch):
    _paths(monkeypatch, tmp_path / "src")
    _close_paths(monkeypatch)
    layout = _layout(1)
    assert dash.save_layout(layout)
    out = tmp_path / "export.json"
    settings = {"settings": {"modes": [{"id": "m1", "name": "Кино"}]},
                "presets": [{"id": "p1", "name": "Ночь"}]}

    ok, message = gd_profiles.export_all(out, app_settings=settings)

    assert ok, message
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["format"] == 5
    assert payload["dashboard"] == dash.load_layout()
    assert payload["settings"] == settings


def test_preview_shows_replacement_and_backups_without_writing(tmp_path, monkeypatch):
    _paths(monkeypatch, tmp_path / "dst")
    _close_paths(monkeypatch)
    dst = tmp_path / "dst"
    old_layout = _layout(0)
    assert dash.save_layout(old_layout)
    (dst / "rules.json").write_text("[]", encoding="utf-8")
    (dst / "quiet_hour.json").write_text(json.dumps(gd_profiles.DEFAULT_QUIET), encoding="utf-8")
    (dst / "autoclean.json").write_text('{"enabled": false}', encoding="utf-8")
    incoming = _layout(1)
    payload = {
        "app": "Gammadrilon", "format": 5,
        "settings": {"settings": {"modes": [{"id": "m1", "name": "Кино", "cpu": "eco"}]},
                     "presets": [{"id": "p1", "name": "Ночь"}]},
        "rules": [],
        "quiet_hour": {**gd_profiles.DEFAULT_QUIET, "enabled": True},
        "autoclean": {"enabled": True},
        "dashboard": incoming,
        "dns": {"mode": "custom"},
    }
    before = {path.name: path.read_bytes() for path in dst.iterdir()}

    ok, info = gd_profiles.preview_import(_transfer_file(tmp_path, payload))

    assert ok, info
    assert info["format"] == 5 and info["old_format"] is False
    text = "\n".join(info["lines"])
    assert "Будут заменены" in text
    assert "раскладка виджетов" in text and "строк:" in text
    assert "настройки приложения и пресеты гаммы" in text
    assert "DNS" in text, "DNS должен честно не переноситься"
    assert "резервные копии" in text
    assert "dashboard.before-import.json" in text
    assert sorted(path.name for path in dst.iterdir()) == sorted(before)
    assert {path.name: path.read_bytes() for path in dst.iterdir()} == before


def test_import_restores_widgets_on_separate_profile_with_backups(tmp_path, monkeypatch):
    src = _paths(monkeypatch, tmp_path / "src")
    _close_paths(monkeypatch, src)
    source_layout = _layout(1)
    assert dash.save_layout(source_layout)
    out = tmp_path / "export.json"
    assert gd_profiles.export_all(out)[0]
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["dashboard"] == source_layout

    dst = _paths(monkeypatch, tmp_path / "dst")
    _close_paths(monkeypatch)
    old_layout = _layout(0)
    assert dash.save_layout(old_layout)
    (dst / "rules.json").write_text('{"old_rules": true}', encoding="utf-8")
    old_quiet = {**gd_profiles.DEFAULT_QUIET, "enabled": False, "start": "21:00"}
    (dst / "quiet_hour.json").write_text(json.dumps(old_quiet), encoding="utf-8")
    (dst / "autoclean.json").write_text('{"old_autoclean": true}', encoding="utf-8")
    originals = {name: (dst / name).read_bytes() for name in
                 ("dashboard.json", "rules.json", "quiet_hour.json", "autoclean.json")}

    ok, message = gd_profiles.import_all(out, apply_settings=lambda cfg: (True, "настройки приняты"))

    assert ok, message
    assert dash.load_layout(dst / "dashboard.json") == source_layout
    assert json.loads((dst / "rules.json").read_text(encoding="utf-8")) == []
    assert gd_profiles.load_quiet()["start"] == "23:00"
    assert json.loads((dst / "autoclean.json").read_text(encoding="utf-8")) == {"enabled": True}

    assert (dst / "dashboard.before-import.json").read_bytes() == originals["dashboard.json"]
    assert (dst / "rules.before-import.json").read_bytes() == originals["rules.json"]
    assert (dst / "quiet_hour.before-import.json").read_bytes() == originals["quiet_hour.json"]
    assert (dst / "autoclean.before-import.json").read_bytes() == originals["autoclean.json"]
    assert "Резервные копии" in message
    assert "виджеты" in message


def test_old_file_without_dashboard_keeps_current_layout(tmp_path, monkeypatch):
    dst = _paths(monkeypatch, tmp_path / "dst")
    _close_paths(monkeypatch)
    old_layout = dash.default_layout()
    assert dash.save_layout(old_layout)
    payload = {"app": "Gammadrilon", "format": 4, "rules": [],
               "quiet_hour": gd_profiles.DEFAULT_QUIET}
    path = _transfer_file(tmp_path, payload)

    ok, info = gd_profiles.preview_import(path)
    assert ok, info
    assert info["old_format"] is True
    assert any("старый формат" in line or "старый" in line for line in info["lines"])
    assert any("Виджеты" in line for line in info["lines"])

    ok, message = gd_profiles.import_all(path)

    assert ok, message
    assert dash.load_layout(dst / "dashboard.json") == old_layout
    assert "Виджеты" in message and "раскладка осталась" in message


def test_broken_dashboard_is_skipped_without_wiping_layout(tmp_path, monkeypatch):
    dst = _paths(monkeypatch, tmp_path / "dst")
    _close_paths(monkeypatch)
    old_layout = dash.default_layout()
    assert dash.save_layout(old_layout)
    payload = {"app": "Gammadrilon", "format": 5, "rules": [],
               "dashboard": {"rows": "не список"}}
    path = _transfer_file(tmp_path, payload)

    ok, info = gd_profiles.preview_import(path)
    assert ok, info
    assert any("повреждён" in line for line in info["lines"])

    ok, message = gd_profiles.import_all(path)

    assert ok, message
    assert dash.load_layout(dst / "dashboard.json") == old_layout
    assert "повреждён" in message and "раскладка осталась" in message
    assert not (dst / "dashboard.before-import.json").exists(), (
        "битый раздел не должен ни заменять раскладку, ни плодить копию")


def test_future_format_is_refused_before_preview_or_import(tmp_path):
    path = _transfer_file(tmp_path, {"app": "Gammadrilon", "format": 99, "rules": []})

    ok, message = gd_profiles.preview_import(path)
    assert not ok and "более новой" in str(message) and "99" in str(message)

    ok, message = gd_profiles.import_all(path)
    assert not ok and "более новой" in message
