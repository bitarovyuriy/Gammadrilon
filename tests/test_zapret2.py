"""Совместимость Flowseal 2.0 без запуска winws и изменения реальной службы."""
from __future__ import annotations

import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import gd_gpu_service  # noqa: E402
import gd_zapret as zapret  # noqa: E402
import gd_zapret_update as update  # noqa: E402


SERVICE_V2 = r'''@echo off
set "LOCAL_VERSION=2.0.0"
:youtube_ws_status
set "YoutubeWSOptions="
set "YoutubeWSProfile="
call :youtube_ws_mode disabled
call :youtube_ws_mode ws-fake "--lua-desync=fake:repeats=5 --lua-desync=multidisorder:pos=1" "--blob=gz:0x00000000"
call :youtube_ws_mode ws-disorder "--lua-desync=multidisorder:pos=1,midsld-1"
call :youtube_ws_mode ws-disorder2 "--lua-desync=multidisorder:pos=1,sld+2"
set "YoutubeWSOptions=--wf-tcp-empty=1 --ipcache-hostname=1 --lua-init=@"..\lua\wssize-compensate.lua" --lua-init=@"..\lua\wssize-retry.lua""
set "YoutubeWSProfile=--name=GooglevideoWS --filter-tcp=443 %YoutubeWSActions% --new"
exit /b
:youtube_ws_mode
exit /b
'''

STRATEGY_V2 = r'''@echo off
start "zapret" /min "%BIN%winws2.exe" --wf-tcp-out=80,%GameFilterTCP% --wf-udp-out=443,%GameFilterUDP% %YoutubeWSOptions% ^

--lua-init=@"%LUA%blobs.lua" ^

%YoutubeWSProfile% ^
--name="Domain Quic" --hostlist="%LISTS%list-general.txt" ^
--name="Final profile" --filter-udp=443
'''


@pytest.fixture
def root2(tmp_path):
    root = tmp_path / "zapret 2"
    for folder in ("bin", "lua", "lists", "utils"):
        (root / folder).mkdir(parents=True, exist_ok=True)
    (root / "bin" / "winws2.exe").write_bytes(b"MZ")
    (root / "service.bat").write_text(SERVICE_V2, encoding="utf-8")
    (root / "general (ALT11).bat").write_text(STRATEGY_V2, encoding="utf-8")
    (root / "utils" / "youtube_ws.enabled").write_text("mode=ws-disorder\n", encoding="ascii")
    return root


def test_v2_directory_version_and_strategy_are_recognized(root2):
    assert not zapret.validate(str(root2))["errors"]
    assert update.installed_version(str(root2)) == "2.0.0"
    assert zapret.scan_strategies(str(root2))[0]["id"] == "general (ALT11)"


def test_v2_strategy_preserves_quoted_arguments_and_settings(root2):
    (root2 / "utils" / "game_filter.enabled").write_text(
        "mode=tcp\ntcp=2000-3000\nudp=4000-5000\n", encoding="ascii")
    argv = zapret.parse_bat_argv(str(root2), "general (ALT11).bat")

    assert Path(argv[0]).name == "winws2.exe"
    assert "--wf-tcp-out=80,2000-3000" in argv
    assert "--wf-udp-out=443,12" in argv
    assert "--name=Domain Quic" in argv
    assert "--name=Final profile" in argv
    assert "--name=GooglevideoWS" in argv
    assert "--lua-desync=multidisorder:pos=1,midsld-1" in argv
    assert f'--hostlist={root2 / "lists" / "list-general.txt"}' in argv
    assert f'--lua-init=@{root2 / "lua" / "blobs.lua"}' in argv
    assert not any("%" in item or '"' in item for item in argv)


def test_youtube_ws_disabled_and_fake_modes(root2):
    setting = root2 / "utils" / "youtube_ws.enabled"
    setting.write_text("mode=disabled\n", encoding="ascii")
    disabled = zapret.parse_bat_argv(str(root2), "general (ALT11).bat")
    assert "--name=GooglevideoWS" not in disabled
    assert "--wf-tcp-empty=1" not in disabled
    setting.write_text("mode=ws-fake\n", encoding="ascii")
    fake = zapret.parse_bat_argv(str(root2), "general (ALT11).bat")
    assert "--blob=gz:0x00000000" in fake
    assert "--lua-desync=fake:repeats=5" in fake


def test_youtube_ws_state_and_modes_follow_marker(root2):
    assert zapret.youtube_ws_modes(str(root2)) == [
        "disabled", "ws-fake", "ws-disorder", "ws-disorder2"]
    state = zapret.youtube_ws_state(str(root2))
    assert state == {
        "supported": True,
        "modes": ["disabled", "ws-fake", "ws-disorder", "ws-disorder2"],
        "mode": "ws-disorder",
        "known": True,
        "file_exists": True,
    }

    (root2 / "utils" / "youtube_ws.enabled").unlink()
    missing = zapret.youtube_ws_state(str(root2))
    assert missing["mode"] == "ws-disorder" and missing["known"] and not missing["file_exists"]

    (root2 / "utils" / "youtube_ws.enabled").write_text("mode=future-mode\n", encoding="ascii")
    unknown = zapret.youtube_ws_state(str(root2))
    assert unknown["mode"] == "future-mode" and unknown["known"] is False


def test_set_youtube_ws_mode_writes_marker_and_invalidates_cache(root2, tmp_path, monkeypatch):
    monkeypatch.setattr(zapret, "CACHE_FILE", tmp_path / "cache.json")
    strategy = "general (ALT11)"
    zapret.cache_put(str(root2), strategy, ["--cached"])

    ok, result = zapret.set_youtube_ws_mode(str(root2), "ws-fake")
    assert ok and result == "ws-fake"
    assert (root2 / "utils" / "youtube_ws.enabled").read_text(encoding="ascii") == "mode=ws-fake\n"
    assert zapret.youtube_ws_state(str(root2))["mode"] == "ws-fake"
    assert zapret.cache_get(str(root2), strategy) is None

    ok, error = zapret.set_youtube_ws_mode(str(root2), "нет-такого")
    assert not ok and error
    assert (root2 / "utils" / "youtube_ws.enabled").read_text(encoding="ascii") == "mode=ws-fake\n"


def test_youtube_ws_state_reports_unsupported_format(tmp_path):
    (tmp_path / "service.bat").write_text("@echo off\necho custom\n", encoding="ascii")
    state = zapret.youtube_ws_state(str(tmp_path))
    assert state["supported"] is False and state["modes"] == []
    assert zapret.youtube_ws_modes(str(tmp_path)) == []
    ok, error = zapret.set_youtube_ws_mode(str(tmp_path), "ws-fake")
    assert not ok and "service.bat" in error


def test_active_state_reports_source_strategy_and_access_context():
    ours = {"ours": {"strategy": "general (ALT11)", "pid": 5}}
    active = zapret.active_state(ours)
    assert active["source"] == "process" and active["strategy"] == "general (ALT11)"
    assert zapret.access_context(ours) == {
        "strategy": "general (ALT11)", "source": "process", "running": True}

    service = {"service_zapret": "RUNNING", "service_strategy": "general (ALT11).bat",
               "service_pid": 7}
    active = zapret.active_state(service)
    assert active["source"] == "service" and active["strategy"] == "general (ALT11)"

    foreign = {"foreign": [{"pid": 9, "name": "winws.exe"}]}
    active = zapret.active_state(foreign)
    assert active["source"] == "foreign" and active["strategy"] is None
    assert zapret.access_context({}) == {"strategy": None, "source": "off", "running": False}


def test_recon_v2_does_not_run_batch_or_stop_existing_process(root2, monkeypatch):
    monkeypatch.setattr(zapret, "processes", lambda: [{"pid": 5144, "name": "winws2.exe"}])
    monkeypatch.setattr(zapret.subprocess, "Popen", lambda *a, **k: pytest.fail("must not launch a batch"))

    ok, result = zapret.recon(str(root2), "general (ALT11)")

    assert ok, result
    assert "--name=Domain Quic" in result["argv"]


def test_running_v2_is_detected_without_touching_it(monkeypatch):
    import psutil

    class Process:
        info = {"name": "winws2.exe", "pid": 5144, "create_time": 123}

        def cmdline(self):
            return [r"C:\zapret\bin\winws2.exe", "--test"]

        def name(self):
            return "winws2.exe"

    process = Process()
    monkeypatch.setattr(psutil, "process_iter", lambda *a, **kw: [process])
    monkeypatch.setattr(psutil, "Process", lambda pid: process)
    assert zapret.processes()[0]["pid"] == 5144
    assert zapret.pid_alive(5144)
    ok, data = gd_gpu_service._zapret_adopt(5144)
    assert ok and data["argv"] == ["--test"]


@pytest.mark.parametrize("label", ["PID", "ID_процесса"])
def test_service_pid_understands_localized_sc_output(monkeypatch, label):
    monkeypatch.setattr(zapret, "_run_sc", lambda args, timeout=8: (0, f"{label} : 5144\n"))
    assert zapret.service_pid() == 5144


def test_snapshot_identifies_only_actual_service_pid(root2, monkeypatch):
    monkeypatch.setattr(zapret, "our_state", lambda: None)
    monkeypatch.setattr(zapret, "processes", lambda: [
        {"pid": 10, "name": "winws.exe"}, {"pid": 20, "name": "winws2.exe"}])
    monkeypatch.setattr(zapret, "service_state", lambda name: "RUNNING" if name == "zapret" else None)
    monkeypatch.setattr(zapret, "service_pid", lambda: 20)
    monkeypatch.setattr(zapret, "service_registry_strategy", lambda: "general (ALT11)")
    monkeypatch.setattr(zapret, "other_bypasses", lambda: [])
    snap = zapret.snapshot(str(root2))
    assert snap["service_pid"] == 20
    assert [p["pid"] for p in snap["foreign"]] == [10]
    assert snap["youtube_ws"]["mode"] == "ws-disorder"
    assert snap["youtube_ws"]["modes"][0] == "disabled"


def test_service_and_direct_start_choose_v2_engine(root2, monkeypatch):
    argv = ["--wf-tcp-out=80,443", "--name=Domain Quic"]
    (root2 / "bin" / "winws.exe").write_bytes(b"MZ")
    line = zapret.service_binpath(str(root2), argv, "general (ALT11)")
    assert "winws2.exe" in line and "Domain Quic" in line
    assert line.count("--chdir") == 1
    assert zapret.service_binpath(str(root2), ["--chdir", *argv], "general (ALT11)").count("--chdir") == 1
    calls = []
    monkeypatch.setattr(zapret, "processes", lambda: [])
    monkeypatch.setattr(zapret, "_assign_to_job", lambda pid: None)
    monkeypatch.setattr(zapret.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(zapret.subprocess, "Popen", lambda args, **kw: calls.append(args) or
                        SimpleNamespace(pid=4321, poll=lambda: None))
    ok, result = zapret.start_winws(str(root2), argv, strategy="general (ALT11)")
    assert ok, result
    assert Path(calls[0][0]).name == "winws2.exe"


def test_v2_archive_updates_and_rolls_back_without_losing_settings(root2, tmp_path, monkeypatch):
    original = tmp_path / "old-zapret"
    (original / "bin").mkdir(parents=True)
    (original / "bin" / "winws.exe").write_bytes(b"old")
    (original / "utils").mkdir()
    (original / "utils" / "youtube_ws.enabled").write_text("mode=ws-fake\n", encoding="ascii")
    (original / "service.bat").write_text('set "LOCAL_VERSION=1.10.4"', encoding="ascii")
    archive = tmp_path / "v2.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("zapret/bin/winws2.exe", b"new")
        zf.writestr("zapret/service.bat", SERVICE_V2)
        zf.writestr("zapret/general.bat", STRATEGY_V2)
    monkeypatch.setattr(update, "MANIFEST_FILE", tmp_path / "manifest.json")

    assert update.validate_zip(archive)[0]
    result = update.apply_update(original, archive, "2.0.0")
    assert result["ok"], result
    assert (original / "bin" / "winws2.exe").read_bytes() == b"new"
    assert (original / "utils" / "youtube_ws.enabled").read_text() == "mode=ws-fake\n"
    assert update.rollback_update(update.load_manifest())["ok"]
    assert (original / "bin" / "winws.exe").read_bytes() == b"old"



def test_cache_invalidates_when_strategy_or_youtube_ws_changes(root2, tmp_path, monkeypatch):
    monkeypatch.setattr(zapret, "CACHE_FILE", tmp_path / "cache.json")
    strategy = "general (ALT11)"
    zapret.cache_put(str(root2), strategy, ["--cached"])
    assert zapret.cache_get(str(root2), strategy) == ["--cached"]
    (root2 / "utils" / "youtube_ws.enabled").write_text("mode=disabled\n", encoding="ascii")
    assert zapret.cache_get(str(root2), strategy) is None
    zapret.cache_put(str(root2), strategy, ["--new"])
    (root2 / "general (ALT11).bat").write_text(STRATEGY_V2 + "rem changed\n", encoding="utf-8")
    assert zapret.cache_get(str(root2), strategy) is None


def test_foreign_process_blocks_service_update(monkeypatch, tmp_path):
    from unittest.mock import Mock
    import gd_zapret_ui as ui

    client = Mock()
    page = SimpleNamespace(_path=lambda: str(tmp_path), _ensure=Mock(return_value=client),
                           _remembered_strategy=lambda: "general")
    monkeypatch.setattr(ui.gd_zapret, "snapshot", lambda path: {
        "service_zapret": "RUNNING", "service_pid": 20,
        "foreign": [{"pid": 10, "name": "winws2.exe"}],
    })
    result = ui.ZapretWidget._job_update(page)
    assert not result["ok"] and "10" in result["error"]
    page._ensure.assert_not_called()
    client.call.assert_not_called()


def test_foreign_process_blocks_rollback_before_service_stop(monkeypatch, tmp_path):
    from unittest.mock import Mock
    import gd_zapret_ui as ui

    client = Mock()
    page = SimpleNamespace(_path=lambda: str(tmp_path), _ensure=Mock(return_value=client),
                           _prepare_rollback=lambda: {"ok": True})
    monkeypatch.setattr(ui.gd_zapret, "snapshot", lambda path: {
        "service_zapret": "RUNNING", "foreign": [{"pid": 10, "name": "winws2.exe"}],
    })
    result = ui.ZapretWidget._job_rollback(page)
    assert not result["ok"] and "10" in result["error"]
    page._ensure.assert_not_called()
    client.call.assert_not_called()


def test_ipset_change_restarts_running_service(monkeypatch):
    from unittest.mock import Mock
    import gd_bg
    import gd_journal
    import gd_zapret_ui as ui

    jobs = []
    monkeypatch.setattr(ui.gd_zapret, "set_ipset", lambda path, enabled: (True, "loaded"))
    monkeypatch.setattr(ui.gd_zapret, "ipset_info", lambda path: {"mode": "loaded"})
    monkeypatch.setattr(gd_journal, "record", Mock())
    monkeypatch.setattr(gd_bg, "submit", lambda fn, done, **kw: jobs.append(fn) or object())
    page = SimpleNamespace(
        _worker=None, _snap={"service_zapret": "RUNNING", "ours": None, "ipset": {"mode": "none"}},
        _path=lambda: "C:/zapret", chk_ipset=SimpleNamespace(isChecked=lambda: True),
        _set_status=Mock(), _poll=SimpleNamespace(trigger=Mock()), _render=Mock(), _gen=0,
        _job_service=Mock(return_value={"ok": True}), _service_done=Mock(),
    )
    ui.ZapretWidget._on_toggle_ipset(page)
    assert len(jobs) == 1
    jobs[0]()
    page._job_service.assert_called_once_with("restart", "C:/zapret", None)



def test_failed_update_restart_restores_previous_version(monkeypatch, tmp_path):
    from unittest.mock import Mock
    import gd_bg
    import gd_zapret_ui as ui

    calls = []

    class Client:
        def call(self, payload, timeout=None):
            calls.append((payload.get("cmd"), payload.get("op")))
            if payload.get("cmd") == "zapret_recon":
                return {"ok": False, "error": "invalid strategy"}
            return {"ok": True}

    client = Client()
    page = SimpleNamespace(_path=lambda: str(tmp_path), _ensure=lambda: client,
                           _remembered_strategy=lambda: "general")
    monkeypatch.setattr(ui.gd_zapret, "snapshot", lambda path: {
        "service_zapret": "RUNNING", "service_strategy": "general", "foreign": []})
    monkeypatch.setattr(ui.gd_zapret, "processes", lambda: [])
    monkeypatch.setattr(ui.upd, "check_updates", lambda *a, **k: {
        "ok": True, "latest": "2.0.0", "release": {}})
    monkeypatch.setattr(ui.upd, "release_zip_url", lambda release: "https://example.test/release.zip")
    monkeypatch.setattr(ui.upd, "release_sha256", lambda release, url: "a" * 64)
    monkeypatch.setattr(ui.upd, "trusted_release_url", lambda url: True)
    monkeypatch.setattr(ui.upd, "download", lambda *a, **k: (True, ""))
    monkeypatch.setattr(ui.upd, "verify_sha256", lambda *a: True)
    monkeypatch.setattr(ui.upd, "validate_zip", lambda *a: (True, ""))
    monkeypatch.setattr(ui.gd_paths, "log_dir", lambda: tmp_path)
    monkeypatch.setattr(gd_bg, "check_shutdown", Mock())

    result = ui.ZapretWidget._job_update(page)

    assert not result["ok"] and "invalid strategy" in result["error"]
    assert calls == [
        ("zapret_service", "stop"), ("zapret_update", "apply"),
        ("zapret_recon", None), ("zapret_update", "rollback"),
        ("zapret_service", "start"),
    ]



def test_service_install_restores_previous_configuration(root2, monkeypatch):
    from unittest.mock import Mock

    previous = {"exists": True, "was_running": True, "image": "old.exe", "strategy": "general"}
    state = {"exists": True}

    def fake_sc(args, timeout=20):
        if args[0] == "delete":
            state["exists"] = False
        elif args[0] == "create":
            state["exists"] = True
        return 0, ""

    restore = Mock(return_value=True)
    monkeypatch.setattr(zapret, "_service_config", lambda: previous)
    monkeypatch.setattr(zapret, "service_stop", lambda timeout=20: (True, ""))
    monkeypatch.setattr(zapret, "service_state", lambda name: "STOPPED" if state["exists"] else None)
    monkeypatch.setattr(zapret, "_run_sc", fake_sc)
    monkeypatch.setattr(zapret, "service_start", lambda: (False, "start failed"))
    monkeypatch.setattr(zapret, "_restore_service", restore)
    monkeypatch.setattr(zapret.gd_proc, "run", lambda *a, **k: None)

    ok, message = zapret.service_install(str(root2), "general (ALT11)", ["--test"])

    assert not ok and "start failed" in message
    restore.assert_called_once_with(previous)


def test_adopted_external_process_blocks_update(monkeypatch, tmp_path):
    from unittest.mock import Mock
    import gd_zapret_ui as ui

    page = SimpleNamespace(_path=lambda: str(tmp_path), _ensure=Mock(),
                           _remembered_strategy=lambda: "general")
    monkeypatch.setattr(ui.gd_zapret, "snapshot", lambda path: {
        "service_zapret": "STOPPED", "foreign": [],
        "ours": {"pid": 42, "external": True},
    })
    result = ui.ZapretWidget._job_update(page)
    assert not result["ok"]
    page._ensure.assert_not_called()



def _update_page_for_failure(monkeypatch, tmp_path, snapshot, running):
    from unittest.mock import Mock
    import gd_bg
    import gd_zapret_ui as ui

    calls = []

    class Client:
        def call(self, payload, timeout=None):
            calls.append((payload.get("cmd"), payload.get("op")))
            if payload.get("cmd") == "zapret_recon":
                return {"ok": False, "error": "invalid strategy"}
            if payload.get("cmd") == "zapret_start":
                return {"ok": True, "data": {"pid": 456}}
            return {"ok": True}

    client = Client()
    page = SimpleNamespace(_path=lambda: str(tmp_path), _ensure=lambda: client,
                           _remembered_strategy=lambda: "general")
    monkeypatch.setattr(ui.gd_zapret, "snapshot", lambda path: snapshot)
    monkeypatch.setattr(ui.gd_zapret, "processes", lambda: running)
    monkeypatch.setattr(ui.gd_zapret, "log_path", lambda: str(tmp_path / "winws.log"))
    monkeypatch.setattr(ui.upd, "check_updates", lambda *a, **k: {
        "ok": True, "latest": "2.0.0", "release": {}})
    monkeypatch.setattr(ui.upd, "release_zip_url", lambda release: "https://example.test/release.zip")
    monkeypatch.setattr(ui.upd, "release_sha256", lambda release, url: "a" * 64)
    monkeypatch.setattr(ui.upd, "trusted_release_url", lambda url: True)
    monkeypatch.setattr(ui.upd, "download", lambda *a, **k: (True, ""))
    monkeypatch.setattr(ui.upd, "verify_sha256", lambda *a: True)
    monkeypatch.setattr(ui.upd, "validate_zip", lambda *a: (True, ""))
    monkeypatch.setattr(ui.gd_paths, "log_dir", lambda: tmp_path)
    monkeypatch.setattr(gd_bg, "check_shutdown", Mock())
    return ui, page, calls


def test_failed_update_restores_owned_process(monkeypatch, tmp_path):
    from unittest.mock import Mock

    snapshot = {"service_zapret": "STOPPED", "foreign": [],
                "ours": {"pid": 123, "strategy": "general", "argv": ["--old"], "external": False}}
    ui, page, calls = _update_page_for_failure(monkeypatch, tmp_path, snapshot, [])
    saved = Mock(return_value=True)
    monkeypatch.setattr(ui.gd_zapret, "save_our_state", saved)

    result = ui.ZapretWidget._job_update(page)

    assert not result["ok"] and result["restarted"]
    assert calls == [("zapret_stop", None), ("zapret_update", "apply"),
                     ("zapret_recon", None), ("zapret_update", "rollback"), ("zapret_start", None)]
    saved.assert_called_once_with(str(tmp_path), "general", 456, ["--old"])


def test_failed_update_does_not_replace_files_if_another_process_started(monkeypatch, tmp_path):
    snapshot = {"service_zapret": "RUNNING", "service_strategy": "general", "foreign": []}
    ui, page, calls = _update_page_for_failure(monkeypatch, tmp_path, snapshot, [{"pid": 999}])
    result = ui.ZapretWidget._job_update(page)
    assert not result["ok"] and "999" in result["error"]
    assert ("zapret_update", "rollback") not in calls
