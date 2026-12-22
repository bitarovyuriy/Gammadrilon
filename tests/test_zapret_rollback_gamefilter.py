# -*- coding: utf-8 -*-
"""Ревью 3.6.3: откат zapret (К9) и GameFilter (З3)."""
from __future__ import annotations

import os
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import gd_bg  # noqa: E402
import gd_journal  # noqa: E402
import gd_zapret_ui  # noqa: E402


class _Client:
    def __init__(self, answers=None):
        self.calls = []
        self.answers = answers or {}

    def call(self, payload, timeout=None):
        self.calls.append(payload)
        key = payload.get("op") or payload.get("cmd")
        answer = self.answers.get(key, {"ok": True})
        return answer(payload) if callable(answer) else answer


def _rollback_page(client, path, *, ensure_calls=None):
    page = NS(_path=lambda: str(path),
              _ensure=lambda: (ensure_calls.append(1) if ensure_calls is not None else None) or client)
    page._prepare_rollback = lambda: gd_zapret_ui.ZapretWidget._prepare_rollback(page)
    page._restart_after_rollback = (
        lambda c, p, svc, ours: gd_zapret_ui.ZapretWidget._restart_after_rollback(
            page, c, p, svc, ours))
    page._job_rollback = lambda: gd_zapret_ui.ZapretWidget._job_rollback(page)
    return page


def _make_manifest(tmp_path, monkeypatch, *, valid=True):
    root = tmp_path / "zapret"
    (root / "bin").mkdir(parents=True)
    (root / "bin" / "winws.exe").write_bytes(b"working")
    backup = tmp_path / "backup.zip"
    if valid:
        with zipfile.ZipFile(backup, "w") as zf:
            zf.writestr("bin/winws.exe", b"MZ-old")
            zf.writestr("installed-version.txt", "1.0\n")
    else:
        backup.write_bytes(b"broken")
    manifest = {"root": str(root), "backup": str(backup),
                "old_version": "1.0", "new_version": "2.0"}
    monkeypatch.setattr(gd_zapret_ui.upd, "load_manifest", lambda: manifest)
    return root, manifest


def _commands(client):
    return [(call.get("cmd"), call.get("op")) for call in client.calls]


# --- К9: откат zapret -------------------------------------------------------

def test_job_rollback_success_restarts_service(monkeypatch, tmp_path):
    root, _ = _make_manifest(tmp_path, monkeypatch)
    client = _Client({
        "stop": {"ok": True},
        "rollback": {"ok": True, "data": {"version": "1.0"}},
        "start": {"ok": True},
    })
    monkeypatch.setattr(gd_zapret_ui.gd_zapret, "snapshot",
                        lambda path: {"service_zapret": "RUNNING", "ours": None})
    page = _rollback_page(client, root)

    result = page._job_rollback()

    assert result == {"ok": True, "data": {"version": "1.0"}, "restarted": True}
    assert _commands(client) == [
        ("zapret_service", "stop"),
        ("zapret_update", "rollback"),
        ("zapret_service", "start"),
    ]


def test_job_rollback_prepare_failure_does_not_stop_bypass(monkeypatch, tmp_path):
    root, _ = _make_manifest(tmp_path, monkeypatch, valid=False)
    client = _Client()
    ensure_calls = []
    page = _rollback_page(client, root, ensure_calls=ensure_calls)

    result = page._job_rollback()

    assert result["ok"] is False
    assert "битый архив" in result["error"]
    assert client.calls == []
    assert ensure_calls == []


def test_job_rollback_failed_replace_restores_service(monkeypatch, tmp_path):
    root, _ = _make_manifest(tmp_path, monkeypatch)
    client = _Client({
        "stop": {"ok": True},
        "rollback": {"ok": False, "error": "replace failed"},
        "start": {"ok": True},
    })
    monkeypatch.setattr(gd_zapret_ui.gd_zapret, "snapshot",
                        lambda path: {"service_zapret": "RUNNING", "ours": None})
    page = _rollback_page(client, root)

    result = page._job_rollback()

    assert result["ok"] is False
    assert result["restarted"] is True
    assert "replace failed" in result["error"]
    assert "прежний запуск не вернулся" not in result["error"]
    assert _commands(client) == [
        ("zapret_service", "stop"),
        ("zapret_update", "rollback"),
        ("zapret_service", "start"),
    ]


def test_job_rollback_failed_replace_restores_own_winws(monkeypatch, tmp_path):
    root, _ = _make_manifest(tmp_path, monkeypatch)
    client = _Client({
        "zapret_stop": {"ok": True},
        "rollback": {"ok": False, "error": "replace failed"},
        "zapret_recon": {"ok": True, "data": {"argv": ["--wf-tcp=80"]}},
        "zapret_start": {"ok": True, "data": {"pid": 4242}},
    })
    ours = {"pid": 123, "strategy": "general.bat", "external": False}
    monkeypatch.setattr(gd_zapret_ui.gd_zapret, "snapshot",
                        lambda path: {"service_zapret": "STOPPED", "ours": ours})
    cache_put = Mock()
    save_state = Mock()
    monkeypatch.setattr(gd_zapret_ui.gd_zapret, "cache_put", cache_put)
    monkeypatch.setattr(gd_zapret_ui.gd_zapret, "save_our_state", save_state)
    monkeypatch.setattr(gd_zapret_ui.gd_zapret, "log_path", lambda: "winws.log")
    page = _rollback_page(client, root)

    result = page._job_rollback()

    assert result["ok"] is False
    assert result["restarted"] is True
    assert _commands(client) == [
        ("zapret_stop", None),
        ("zapret_update", "rollback"),
        ("zapret_recon", None),
        ("zapret_start", None),
    ]
    cache_put.assert_called_once_with(str(root), "general.bat", ["--wf-tcp=80"])
    save_state.assert_called_once_with(str(root), "general.bat", 4242, ["--wf-tcp=80"])


def test_job_rollback_stop_failure_is_not_ignored(monkeypatch, tmp_path):
    root, _ = _make_manifest(tmp_path, monkeypatch)
    client = _Client({"stop": {"ok": False, "error": "access denied"}})
    monkeypatch.setattr(gd_zapret_ui.gd_zapret, "snapshot",
                        lambda path: {"service_zapret": "RUNNING", "ours": None})
    page = _rollback_page(client, root)

    result = page._job_rollback()

    assert result["ok"] is False
    assert "access denied" in result["error"]
    assert _commands(client) == [("zapret_service", "stop")]


# --- З3: GameFilter перезапускает службу с захваченным путём ----------------

def test_gamefilter_restart_captures_path_in_gui_thread(monkeypatch):
    jobs = []
    monkeypatch.setattr(gd_zapret_ui.gd_zapret, "set_game_filter_mode",
                        lambda *a: (True, "all"))
    monkeypatch.setattr(gd_journal, "record", Mock())
    paths = iter(["C:/captured/zapret"])

    def path_from_gui():
        try:
            return next(paths)
        except StopIteration:
            raise AssertionError("фоновая задача читает путь из GUI")

    page = NS(
        _worker=None,
        _snap={"service_zapret": "RUNNING", "ours": None, "game_filter": "off",
               "service_strategy": "general (ALT13)"},
        _path=path_from_gui,
        _strategy_by_id=lambda sid: {"id": sid, "name": "ALT13"},
        chk_tcp=NS(isChecked=lambda: True),
        chk_udp=NS(isChecked=lambda: True),
        txt_gf_tcp=NS(text=lambda: "1024-65535"),
        txt_gf_udp=NS(text=lambda: "1024-65535"),
        _set_status=Mock(),
        _poll=NS(trigger=Mock()),
        _render=Mock(),
        _gen=0,
    )
    page._job_service = Mock(return_value={"ok": True})
    page._service_done = Mock()
    worker = object()
    monkeypatch.setattr(gd_bg, "submit",
                        lambda fn, done, **kw: jobs.append((fn, done)) or worker)

    gd_zapret_ui.ZapretWidget._on_toggle_gf(page)

    assert len(jobs) == 1
    fn, done = jobs[0]
    assert done is page._service_done
    assert page._worker is worker
    fn()
    page._job_service.assert_called_once_with(
        "install", "C:/captured/zapret", {"id": "general (ALT13)", "name": "ALT13"})
    page._render.assert_called_once()
    page._poll.trigger.assert_called_once()
