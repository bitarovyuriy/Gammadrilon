# -*- coding: utf-8 -*-
"""Архив для поддержки: что внутри и что не утекает."""
from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import gd_diagnose  # noqa: E402
import gd_paths  # noqa: E402
import gd_support  # noqa: E402


def prepare(monkeypatch, tmp_path: Path) -> Path:
    data = tmp_path / "data"
    logs = tmp_path / "logs"
    data.mkdir()
    logs.mkdir()
    monkeypatch.setattr(gd_paths, "data_dir", lambda: data)
    monkeypatch.setattr(gd_paths, "log_dir", lambda: logs)
    monkeypatch.setattr(gd_paths, "portable_enabled", lambda: False)
    (logs / "gammadrilon.log").write_text("строка лога\n" * 20, encoding="utf-8")
    (data / "journal.jsonl").write_text('{"a": 1}\n', encoding="utf-8")
    (data / "rules_log.jsonl").write_text('{"b": 2}\n', encoding="utf-8")
    return logs


def test_archive_contains_diagnostics_logs_and_info(monkeypatch, tmp_path):
    prepare(monkeypatch, tmp_path)

    ok, path = gd_support.build(destination=tmp_path / "support.zip",
                                items=[{"key": "windows", "title": "Windows",
                                        "status": "ok", "detail": "Windows 11",
                                        "action": ""}])

    assert ok is True, path
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        assert {"diagnose.txt", "diagnose.json", "info.txt"} <= names
        assert "gammadrilon.log" in names
        assert "journal.jsonl" in names and "rules_log.jsonl" in names
        text = archive.read("diagnose.txt").decode("utf-8")
        assert "Windows" in text
        info = archive.read("info.txt").decode("utf-8")
        assert "портативно" in info


def test_archive_skips_missing_logs(monkeypatch, tmp_path):
    logs = prepare(monkeypatch, tmp_path)
    (logs / "gammadrilon.log").unlink()

    ok, path = gd_support.build(destination=tmp_path / "support.zip",
                                items=[{"key": "x", "title": "X", "status": "ok",
                                        "detail": "d", "action": ""}])

    assert ok is True
    with zipfile.ZipFile(path) as archive:
        assert "gammadrilon.log" not in archive.namelist()


def test_archive_tail_is_limited(monkeypatch, tmp_path):
    logs = prepare(monkeypatch, tmp_path)
    big = logs / "gammadrilon.log"
    big.write_text("A" * (gd_support.TAIL_BYTES + 5000), encoding="utf-8")

    ok, path = gd_support.build(destination=tmp_path / "support.zip",
                                items=[{"key": "x", "title": "X", "status": "ok",
                                        "detail": "d", "action": ""}])

    assert ok is True
    with zipfile.ZipFile(path) as archive:
        data = archive.read("gammadrilon.log")
    assert len(data) <= gd_support.TAIL_BYTES


def test_preview_reports_archive_contents_without_writing(monkeypatch, tmp_path):
    prepare(monkeypatch, tmp_path)
    items = [{"key": "x", "title": "X", "status": "ok", "detail": "10.0.0.7", "action": ""}]

    plan = gd_support.preview(items=items)

    names = [entry["name"] for entry in plan]
    assert "diagnose.txt" in names and "diagnose.json" in names and "info.txt" in names
    assert "gammadrilon.log" in names and "journal.jsonl" in names
    by_name = {entry["name"]: entry for entry in plan}
    assert by_name["diagnose.txt"]["optional"] is False
    assert by_name["gammadrilon.log"]["optional"] is True
    assert by_name["gammadrilon.log"]["redacted"] is True
    assert by_name["gammadrilon.log"]["size"] > 0
    assert list(tmp_path.glob("*.zip")) == [], "предпросмотр не должен писать архив"

    ok, path = gd_support.build(destination=tmp_path / "subset.zip", items=items,
                                include={"diagnose.txt", "journal.jsonl"})
    assert ok is True, path
    with zipfile.ZipFile(path) as archive:
        assert set(archive.namelist()) == {"diagnose.txt", "journal.jsonl"}
        assert "10.0.0.7" not in archive.read("diagnose.txt").decode("utf-8")


def test_archive_redacts_names_paths_addresses_and_journal_data(monkeypatch, tmp_path):
    prepare(monkeypatch, tmp_path)
    data, logs = tmp_path / "data", tmp_path / "logs"
    zapret_path = tmp_path / "private-zapret"
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"settings": {"zapret_path": str(zapret_path)}}), encoding="utf-8")
    monkeypatch.setattr(gd_paths, "config_path", lambda: config)
    monkeypatch.setenv("USERNAME", "TestUser")
    monkeypatch.setenv("USER", "TestUser")
    monkeypatch.setenv("LOGNAME", "TestUser")
    monkeypatch.setattr(gd_diagnose.platform, "node", lambda: "WS-TEST-42")
    secrets = {
        "TestUser", "Secret.txt", "WS-TEST-42", "ivan@example.com",
        "10.1.2.3", "192.168.1.5", "203.0.113.9", "fe80::1", str(zapret_path),
    }
    (logs / "gammadrilon.log").write_text(
        "trace C:\\Users\\TestUser\\AppData\\Secret.txt WS-TEST-42 "
        "ivan@example.com 10.1.2.3 127.0.0.1\n", encoding="utf-8")
    (logs / "gpu_service.log").write_text(
        f"legacy backup: {zapret_path}\\state.json 192.168.1.5\n", encoding="utf-8")
    (logs / "zapret_winws.log").write_text(
        f"winws.exe --hostlist={zapret_path}\\lists\\list.txt 203.0.113.9 fe80::1\n", encoding="utf-8")
    journal = {
        "target": "C:\\Users\\TestUser\\Secret.txt",
        "before": "192.168.1.5",
        "after": "ivan@example.com",
        "why": "WS-TEST-42",
        "source": str(zapret_path),
    }
    (data / "journal.jsonl").write_text(json.dumps(journal, ensure_ascii=False) + "\n", encoding="utf-8")
    (data / "rules_log.jsonl").write_text(
        json.dumps({"rule": "Правило", "action": {"exe": "C:\\Users\\TestUser\\app.exe"},
                    "result": "203.0.113.9 10.1.2.3"}, ensure_ascii=False) + "\n",
        encoding="utf-8")
    items = [{"key": "x", "title": "Проверка", "status": "ok",
              "detail": "C:\\Users\\TestUser\\x 10.1.2.3 127.0.0.1", "action": ""}]

    ok, path = gd_support.build(destination=tmp_path / "support.zip", items=items)

    assert ok is True, path
    with zipfile.ZipFile(path) as archive:
        contents = {name: archive.read(name).decode("utf-8", errors="replace")
                    for name in archive.namelist()}
    assert "diagnose.txt" in contents and "journal.jsonl" in contents
    for name, text in contents.items():
        for secret in secrets:
            assert secret.casefold() not in text.casefold(), f"{secret!r} утёк в {name}"
    assert "127.0.0.1" in contents["gammadrilon.log"]
    assert "<USERPROFILE>" in contents["gammadrilon.log"]
    assert "<PATH>" in contents["gpu_service.log"]
    assert "<PATH>" in contents["info.txt"]
    assert "портативно" in contents["info.txt"]
    assert "<EMAIL>" in contents["gammadrilon.log"]
    journal_rows = [json.loads(line) for line in contents["journal.jsonl"].splitlines() if line.strip()]
    assert len(journal_rows) == 1
    assert "<USERPROFILE>" in journal_rows[0]["target"]
    assert "<PATH>" in journal_rows[0]["source"]
    rules_rows = [json.loads(line) for line in contents["rules_log.jsonl"].splitlines() if line.strip()]
    assert "<USERPROFILE>" in rules_rows[0]["action"]["exe"]
    assert rules_rows[0]["rule"] == "Правило"


def test_archive_reports_failure_instead_of_raising(monkeypatch, tmp_path):
    monkeypatch.setattr(gd_paths, "log_dir", lambda: tmp_path / "нет-такой" / "глубже")

    def boom():
        raise RuntimeError("нарочно")

    import gd_diagnose

    monkeypatch.setattr(gd_diagnose, "checks", boom)

    ok, message = gd_support.build(destination=Path("Z:/нет/доступа/support.zip"))

    assert ok is False
    assert "нарочно" in message or "Error" in message
