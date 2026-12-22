# -*- coding: utf-8 -*-
"""Номер сборки: генератор, чтение в exe/исходниках, CLI --build-id."""
from __future__ import annotations

import datetime
import io
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import gd_buildinfo  # noqa: E402
import main as gd_main  # noqa: E402
from tools import make_build_info  # noqa: E402


def test_make_build_info_uses_app_version_and_override(tmp_path, monkeypatch):
    monkeypatch.setattr(make_build_info, "git_info", lambda: ("abc123def456", False))
    out = tmp_path / "build_info.json"
    state = make_build_info.write_build_info(out, build_id="v9.9+fixed.1")
    assert state["build_id"] == "v9.9+fixed.1"
    assert state["app_version"] == gd_main.APP_VERSION
    assert state["format"] == 1
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["build_id"] == "v9.9+fixed.1"

    moment = datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.timezone.utc)
    auto = make_build_info.build_state(now=moment, build_id=None)
    assert auto["build_id"] == f"{gd_main.APP_VERSION}+20260102-030405.gabc123def456"
    assert auto["built_at"] == "2026-01-02T03:04:05Z"

    monkeypatch.setattr(make_build_info, "git_info", lambda: ("abc123def456", True))
    dirty = make_build_info.build_state(now=moment, build_id=None)
    assert dirty["dirty"] is True
    assert dirty["build_id"].endswith(".dirty")


def test_build_info_reads_embedded_file_and_env_override(tmp_path, monkeypatch):
    monkeypatch.delenv("GD_BUILD_ID", raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    payload = {"format": 1, "app_version": "v9.9", "build_id": "v9.9+embedded.1"}
    (tmp_path / "build_info.json").write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert gd_buildinfo.build_id() == "v9.9+embedded.1"

    # Без _MEIPASS (onedir) — файл рядом с exe или в _internal.
    other = tmp_path / "other"
    (other / "_internal").mkdir(parents=True)
    (other / "_internal" / "build_info.json").write_text(
        json.dumps({"build_id": "v9.9+near.2"}), encoding="utf-8")
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "missing"), raising=False)
    monkeypatch.setattr(sys, "executable", str(other / "Gammadrilon.exe"))
    assert gd_buildinfo.build_id() == "v9.9+near.2"

    monkeypatch.setenv("GD_BUILD_ID", "v9.9+env.3")
    assert gd_buildinfo.build_id() == "v9.9+env.3"


def test_source_build_without_env_is_dev(monkeypatch):
    monkeypatch.delenv("GD_BUILD_ID", raising=False)
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert gd_buildinfo.build_id() == gd_buildinfo.DEV_BUILD_ID


def test_cli_build_id_prints_and_writes_report_file(monkeypatch, tmp_path):
    monkeypatch.setenv("GD_BUILD_ID", "v9.9+cli.7")
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "argv", ["Gammadrilon.exe", "--build-id"])
    with io.BytesIO() as stream, io.TextIOWrapper(stream, encoding="cp1251") as stdout:
        with monkeypatch.context() as patch:
            patch.setattr(sys, "stdout", stdout)
            try:
                gd_main.main()
                raise AssertionError("--build-id должен завершать процесс")
            except SystemExit as exc:
                assert exc.code == 0
        stdout.flush()
        assert "v9.9+cli.7" in stream.getvalue().decode("utf-8")

    report = tmp_path / "build_id.txt"
    monkeypatch.setattr(sys, "argv", ["Gammadrilon.exe", "--build-id-file", str(report)])
    monkeypatch.setattr(sys, "stdout", None)
    try:
        gd_main.main()
        raise AssertionError("--build-id-file должен завершать процесс")
    except SystemExit as exc:
        assert exc.code == 0
    assert report.read_text(encoding="utf-8").strip() == "v9.9+cli.7"


def test_selftest_report_names_the_build(monkeypatch, tmp_path):
    import gd_diagnose

    items = [{"title": "Проверка", "status": gd_diagnose.OK, "detail": "ок"}]
    report = tmp_path / "selftest.txt"
    monkeypatch.setattr(gd_diagnose, "checks", lambda: items)
    monkeypatch.setattr(gd_diagnose, "report_text", lambda items, ascii_only=True: "итог")
    monkeypatch.setenv("GD_BUILD_ID", "v9.9+selftest.1")
    monkeypatch.setenv("GD_SELFTEST_REPORT", str(report))
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "argv", ["Gammadrilon.exe", "--selftest"])
    monkeypatch.setattr(sys, "stdout", None)
    try:
        gd_main.main()
        raise AssertionError("selftest должен завершать процесс")
    except SystemExit as exc:
        assert exc.code == 0
    text = report.read_text(encoding="utf-8")
    assert "build: v9.9+selftest.1" in text and "провалов: 0 из 1" in text
