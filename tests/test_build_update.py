# -*- coding: utf-8 -*-
"""Обновление: build id из архива/релиза, проверка helper-ом, откат при сбое."""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import gd_autoupdate as au  # noqa: E402


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _asset(name="Gammadrilon-portable.zip", digest="", size=0):
    return {"name": name, "url": f"https://github.com/release/{name}",
            "size": size, "digest": f"sha256:{digest}" if digest else ""}


def _portable_zip(path: Path, build_id: str = "v9.9+zip.1") -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("Gammadrilon/Gammadrilon.exe", b"MZnew")
        zf.writestr("Gammadrilon/_internal/new.dll", b"new")
        zf.writestr("Gammadrilon/build_info.json",
                    json.dumps({"format": 1, "build_id": build_id}))
    return path


def test_prepare_onedir_reads_build_id_from_archive(tmp_path, monkeypatch):
    monkeypatch.setattr(au, "_copy_settings_backup", lambda root: None)
    package = _portable_zip(tmp_path / "update.zip", "v9.9+zip.1")
    target = tmp_path / "target"
    target.mkdir()
    info = {"ok": True, "tag": "v9.9",
            "assets": [_asset(digest=_sha(package), size=package.stat().st_size)]}
    res = au.prepare_update(info, "onedir", root=target, work_root=tmp_path / "work",
                            download=lambda _a, dest: shutil.copyfile(package, dest))
    assert res["ok"], res
    plan = res["plan"]
    assert plan["expected_build_id"] == "v9.9+zip.1"
    assert plan["expected_version"] == "v9.9"

    mismatch = {"ok": True, "tag": "v9.9", "build_id": "v9.9+other",
                "assets": [_asset(digest=_sha(package), size=package.stat().st_size)]}
    res = au.prepare_update(mismatch, "onedir", root=target,
                            work_root=tmp_path / "work2",
                            download=lambda _a, dest: shutil.copyfile(package, dest))
    assert not res["ok"] and "не совпал" in res["error"]


def test_prepare_onefile_carries_expected_version(tmp_path, monkeypatch):
    monkeypatch.setattr(au, "_copy_settings_backup", lambda root: None)
    exe = tmp_path / "Gammadrilon.exe"
    exe.write_bytes(b"MZ" + b"new")
    target = tmp_path / "target"
    target.mkdir()
    info = {"ok": True, "tag": "v9.9",
            "assets": [_asset("Gammadrilon.exe", _sha(exe), exe.stat().st_size)]}
    res = au.prepare_update(info, "onefile", root=target, work_root=tmp_path / "work",
                            download=lambda _a, dest: shutil.copyfile(exe, dest))
    assert res["ok"], res
    assert res["plan"]["expected_version"] == "v9.9"
    assert res["plan"]["expected_build_id"] == ""


def _run_helper(work: Path, plan: dict) -> subprocess.CompletedProcess:
    plan["script_path"] = str(au._write_helper(work))
    plan["config_path"] = str(au._write_config(work, plan))
    return subprocess.run(
        au.helper_command(plan["script_path"], plan["config_path"]),
        cwd=str(work), timeout=90, capture_output=True, text=True)


_STUB = r'''
function Start-Sleep { param($Milliseconds, $Seconds) }
function Start-Process {
    param([string]$FilePath, $ArgumentList, [switch]$Wait, [switch]$PassThru,
          [string]$WindowStyle, [string]$WorkingDirectory)
    $argText = if ($ArgumentList -is [array]) { $ArgumentList -join " " } else { [string]$ArgumentList }
    if ($argText -like "*--build-id-file*") {
        $target = if ($ArgumentList -is [array] -and $ArgumentList.Count -ge 2) {
            [string]$ArgumentList[1]
        } else {
            $argText.Substring($argText.IndexOf("--build-id-file") + 16).Trim()
        }
        [IO.File]::WriteAllText($target, [string]$env:GD_TEST_BUILD_ID)
        return @{ ExitCode = 0 }
    }
    if ($argText -eq "--selftest") {
        $exit = if ($env:GD_TEST_SELFTEST_EXIT) { [int]$env:GD_TEST_SELFTEST_EXIT } else { 0 }
        return @{ ExitCode = $exit }
    }
    return @{ HasExited = $false; ExitCode = 0 }
}

function Remove-Any'''


def _plan(tmp_path: Path, name="app") -> tuple[Path, Path, dict]:
    target = tmp_path / name
    internal = target / "_internal"
    internal.mkdir(parents=True)
    (target / "Gammadrilon.exe").write_bytes(b"MZold")
    (internal / "old.dll").write_bytes(b"old")
    marker = '{"settings": {"marker": "keep-me"}}'
    (target / "presets.json").write_text(marker, encoding="utf-8")
    (target / "build_info.json").write_text(json.dumps({"build_id": "v9.9+old"}),
                                            encoding="utf-8")

    work = tmp_path / f"work-{name}"
    work.mkdir()
    staging = work / "staging" / "Gammadrilon"
    (staging / "_internal").mkdir(parents=True)
    (staging / "_internal" / "new.dll").write_bytes(b"new")
    (staging / "Gammadrilon.exe").write_bytes(b"MZnew")
    (staging / "build_info.json").write_text(
        json.dumps({"build_id": "v9.9+build.good"}), encoding="utf-8")
    plan = {
        "mode": "onedir",
        "target_dir": str(target),
        "source_dir": str(staging),
        "source_exe": "",
        "exe_name": "Gammadrilon.exe",
        "app_pid": 0,
        "wait_seconds": 1,
        "log_path": str(tmp_path / f"update-{name}.log"),
        "work_dir": str(work),
        "restart": True,
        "expected_build_id": "v9.9+build.good",
        "expected_version": "v9.9",
        "settings_path": str(target / "presets.json"),
        "settings_backup": str(target / "presets.before-update.json"),
    }
    return target, work, plan


@pytest.mark.skipif(shutil.which("powershell") is None, reason="нужен Windows PowerShell")
def test_helper_checks_build_id_logs_and_keeps_settings_marker(tmp_path, monkeypatch):
    import gd_autoupdate

    monkeypatch.setattr(gd_autoupdate, "UPDATE_SCRIPT",
                        gd_autoupdate.UPDATE_SCRIPT.replace("function Remove-Any", _STUB, 1))
    monkeypatch.setenv("GD_TEST_BUILD_ID", "v9.9+build.good")
    monkeypatch.setenv("GD_TEST_SELFTEST_EXIT", "0")
    target, work, plan = _plan(tmp_path, "ok")

    result = _run_helper(work, plan)

    assert result.returncode == 0, result.stderr + result.stdout
    assert (target / "Gammadrilon.exe").read_bytes() == b"MZnew"
    assert (target / "_internal" / "new.dll").is_file()
    assert (target / "presets.json").read_text(encoding="utf-8") == '{"settings": {"marker": "keep-me"}}'
    backup = target / "presets.before-update.json"
    assert backup.read_text(encoding="utf-8") == '{"settings": {"marker": "keep-me"}}'
    assert json.loads((target / "build_info.json").read_text(encoding="utf-8"))["build_id"] == "v9.9+build.good"
    assert not (target / "build_info.json.old").exists()
    log = Path(plan["log_path"]).read_text(encoding="utf-8-sig")
    assert "build id ok: v9.9+build.good" in log
    assert "selftest ok" in log and "restart ok" in log


@pytest.mark.skipif(shutil.which("powershell") is None, reason="нужен Windows PowerShell")
def test_helper_rolls_back_wrong_build_id_before_selftest(tmp_path, monkeypatch):
    import gd_autoupdate

    monkeypatch.setattr(gd_autoupdate, "UPDATE_SCRIPT",
                        gd_autoupdate.UPDATE_SCRIPT.replace("function Remove-Any", _STUB, 1))
    monkeypatch.setenv("GD_TEST_BUILD_ID", "v9.9+build.wrong")
    monkeypatch.setenv("GD_TEST_SELFTEST_EXIT", "0")
    target, work, plan = _plan(tmp_path, "mismatch")

    result = _run_helper(work, plan)

    assert result.returncode == 2, result.stderr + result.stdout
    assert (target / "Gammadrilon.exe").read_bytes() == b"MZold"
    assert (target / "_internal" / "old.dll").read_bytes() == b"old"
    assert not (target / "_internal" / "new.dll").exists()
    assert (target / "presets.json").read_text(encoding="utf-8") == '{"settings": {"marker": "keep-me"}}'
    assert json.loads((target / "build_info.json").read_text(encoding="utf-8"))["build_id"] == "v9.9+old"
    assert not (target / "build_info.json.old").exists()
    log = Path(plan["log_path"]).read_text(encoding="utf-8-sig")
    assert "build id mismatch" in log and "rollback done" in log
    assert "selftest ok" not in log


@pytest.mark.skipif(shutil.which("powershell") is None, reason="нужен Windows PowerShell")
def test_helper_rolls_back_onedir_broken_internal_after_failed_selftest(tmp_path, monkeypatch):
    import gd_autoupdate

    monkeypatch.setattr(gd_autoupdate, "UPDATE_SCRIPT",
                        gd_autoupdate.UPDATE_SCRIPT.replace("function Remove-Any", _STUB, 1))
    monkeypatch.setenv("GD_TEST_BUILD_ID", "v9.9+build.good")
    monkeypatch.setenv("GD_TEST_SELFTEST_EXIT", "3")
    target, work, plan = _plan(tmp_path, "broken")

    result = _run_helper(work, plan)

    assert result.returncode == 2, result.stderr + result.stdout
    assert (target / "Gammadrilon.exe").read_bytes() == b"MZold"
    assert (target / "_internal" / "old.dll").read_bytes() == b"old"
    assert not (target / "_internal" / "new.dll").exists()
    assert json.loads((target / "build_info.json").read_text(encoding="utf-8"))["build_id"] == "v9.9+old"
    assert not (target / "build_info.json.old").exists()
    log = Path(plan["log_path"]).read_text(encoding="utf-8-sig")
    assert "selftest exit 3" in log and "rollback done" in log
    assert "restart ok" not in log
