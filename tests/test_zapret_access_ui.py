# -*- coding: utf-8 -*-
"""Обход DPI: активная стратегия, YouTube WS и сохранённая проверка доступа.

Требования: переключение YouTube WS в интерфейсе, видимая активная стратегия,
результат проверки доступа отдельно от «служба запущена» — служба может быть
RUNNING, а соединение при этом не проходить.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import main as _gd_main  # noqa: E402,F401 — выставляет QT_PLUGIN_PATH до PyQt5
from PyQt5.QtWidgets import QApplication, QWidget  # noqa: E402

import gd_dashboard_ui as dash  # noqa: E402
import gd_i18n as i18n  # noqa: E402
import gd_zapret  # noqa: E402
import gd_zapret_probe  # noqa: E402
import gd_zapret_ui  # noqa: E402

_APP = QApplication.instance() or QApplication([])


def _snapshot(tmp_path, **overrides):
    snap = {
        "path": str(tmp_path),
        "problems": {},
        "strategies": [{"id": "general (ALT11)", "name": "ALT11", "file": "general (ALT11).bat"}],
        "ours": None,
        "foreign": [],
        "service_zapret": "STOPPED",
        "service_strategy": None,
        "service_pid": None,
        "service_windivert": None,
        "others": [],
        "game_filter": "off",
        "game_filter_state": {"mode": "off", "tcp": "", "udp": ""},
        "ipset": {"mode": "missing", "lines": 0, "size": 0, "mtime": None},
        "youtube_ws": {
            "supported": True,
            "modes": ["disabled", "ws-fake", "ws-disorder", "ws-disorder2"],
            "mode": "ws-disorder",
            "known": True,
            "file_exists": True,
        },
        "access": None,
    }
    snap.update(overrides)
    return snap


def _widget(tmp_path, monkeypatch, **snap_overrides):
    monkeypatch.setattr(gd_zapret, "forget_previous_run", lambda: None)
    monkeypatch.setattr(i18n, "_current", "ru")
    page = gd_zapret_ui.ZapretWidget(standalone=True, host=None)
    page._path_manual = str(tmp_path)
    page._snap = _snapshot(tmp_path, **snap_overrides)
    page._poll.trigger = lambda: None
    return page


def test_active_strategy_and_access_are_shown_separately(tmp_path, monkeypatch):
    page = _widget(tmp_path, monkeypatch)
    page._snap["ours"] = {
        "strategy": "general (ALT11)", "pid": 123,
        "started": time.time() - 10, "external": False,
    }
    page._snap["access"] = {
        "total": 3, "passed": 2, "failed": 1, "ok": False,
        "checked_at": 1797900000.0,
        "results": [{"name": "YouTube", "ok": False}],
        "context": {"strategy": "general (ALT11)", "source": "process", "running": True},
        "stale": False,
    }

    page._render()

    assert "ALT11" in page.lbl_active.text()
    assert "процесс zapret" in page.lbl_active.text()
    assert "Доступ проходит частично: 2/3" in page.lbl_access.text()
    assert "YouTube" in page.lbl_access.toolTip()

    # Служба RUNNING — отдельно; тот же результат проверки теперь устарел.
    page._snap["ours"] = None
    page._snap["service_zapret"] = "RUNNING"
    page._snap["service_pid"] = 77
    page._snap["service_strategy"] = "general (ALT11).bat"
    page._snap["access"]["context"] = {"source": "service"}
    page._snap["access"]["stale"] = True

    page._render()

    assert "ALT11" in page.lbl_active.text()
    assert "служба zapret" in page.lbl_active.text()
    assert "результат устарел" in page.lbl_access.text()
    assert page.lbl_active.text() != page.lbl_state.text()


def test_access_checked_without_bypass_is_marked_direct(tmp_path, monkeypatch):
    page = _widget(tmp_path, monkeypatch)
    page._snap["access"] = {
        "total": 6, "passed": 6, "failed": 0, "ok": True, "checked_at": 1797900000.0,
        "results": [], "context": {"source": "off"}, "stale": False,
    }
    page._render()
    assert "Доступ проходит: 6/6" in page.lbl_access.text()
    assert "без обхода" in page.lbl_access.text()
    page._snap["access"] = None
    page._render()
    assert "Доступ: не проверялся" == page.lbl_access.text()


def test_access_and_strategy_buttons_are_not_shadowed(tmp_path, monkeypatch):
    page = _widget(tmp_path, monkeypatch)
    assert page.btn_access.text() == i18n.t("Проверить доступ")
    assert page.btn_strategy_probe.text() == i18n.t("Подобрать стратегию")
    assert page.btn_access is not page.btn_strategy_probe


def test_youtube_ws_combo_reflects_supported_modes_and_unknown(tmp_path, monkeypatch):
    page = _widget(tmp_path, monkeypatch)
    state = page._snap["youtube_ws"]
    page._sync_youtube_ws(state, True)
    combo = page.cmb_youtube_ws
    assert [combo.itemData(i) for i in range(combo.count())] == state["modes"]
    assert combo.currentData() == "ws-disorder"
    assert combo.isEnabled()
    assert combo.itemText(0) == i18n.t("выключено")

    page._sync_youtube_ws({**state, "mode": "future-mode", "known": False}, True)
    assert combo.currentIndex() == -1
    assert not combo.isEnabled()
    assert "не поддерживается" in combo.toolTip()

    page._sync_youtube_ws({"supported": False, "modes": [], "mode": None}, True)
    assert not combo.isEnabled()
    assert combo.itemText(0) == i18n.t("формат service.bat не распознан")


def test_youtube_ws_change_while_service_running_reinstalls_service(tmp_path, monkeypatch):
    page = _widget(tmp_path, monkeypatch, service_zapret="RUNNING",
                   service_pid=77, service_strategy="general (ALT11)")
    page._snap["youtube_ws"] = {**page._snap["youtube_ws"], "mode": "ws-fake"}
    page._sync_youtube_ws(page._snap["youtube_ws"], True)

    monkeypatch.setattr(gd_zapret_ui.gd_bg, "is_running", lambda worker: False)
    monkeypatch.setattr(gd_zapret, "set_youtube_ws_mode",
                        lambda path, mode: (True, mode))
    new_state = {**page._snap["youtube_ws"], "mode": "ws-fake"}
    monkeypatch.setattr(gd_zapret, "youtube_ws_state", lambda path: new_state)
    recorded = []
    monkeypatch.setattr(gd_zapret_ui.gd_journal, "record", lambda *a, **k: recorded.append((a, k)))
    submitted = []
    monkeypatch.setattr(gd_zapret_ui.gd_bg, "submit",
                        lambda fn, done, parent=None: submitted.append((fn, done, parent)) or object())
    jobs = []
    page._job_service = lambda op, path, st: jobs.append((op, path, st["id"])) or {"ok": True}
    page._service_done = lambda result: None

    index = page.cmb_youtube_ws.findData("ws-fake")
    page._on_youtube_ws_activated(index)

    assert len(submitted) == 1
    fn, done, parent = submitted[0]
    assert parent is page and done == page._service_done
    fn()
    assert jobs == [("install", str(tmp_path), "general (ALT11)")]
    assert page._snap["youtube_ws"]["mode"] == "ws-fake"
    assert "YouTube WS" in page.status.text()
    assert any(call[0][1] == "YouTube WS" for call in recorded)


def test_youtube_ws_change_while_our_process_running_reconquers(tmp_path, monkeypatch):
    page = _widget(tmp_path, monkeypatch)
    page._snap["ours"] = {"strategy": "general (ALT11)", "pid": 5, "external": False}
    monkeypatch.setattr(gd_zapret_ui.gd_bg, "is_running", lambda worker: False)
    monkeypatch.setattr(gd_zapret, "set_youtube_ws_mode", lambda path, mode: (True, mode))
    monkeypatch.setattr(gd_zapret, "youtube_ws_state",
                        lambda path: {**page._snap["youtube_ws"], "mode": "ws-fake"})
    monkeypatch.setattr(gd_zapret_ui.gd_journal, "record", lambda *a, **k: None)
    submitted = []
    monkeypatch.setattr(gd_zapret_ui.gd_bg, "submit",
                        lambda fn, done, parent=None: submitted.append((fn, done)) or object())
    jobs = []
    page._job_recon = lambda path, st: jobs.append((path, st["id"])) or {"ok": True}
    page._recon_done = lambda result: None
    page._sync_youtube_ws({**page._snap["youtube_ws"], "mode": "ws-fake"}, True)

    page._on_youtube_ws_activated(page.cmb_youtube_ws.findData("ws-fake"))

    assert len(submitted) == 1
    submitted[0][0]()
    assert jobs == [(str(tmp_path), "general (ALT11)")]


def test_youtube_ws_change_without_bypass_only_saves_marker(tmp_path, monkeypatch):
    page = _widget(tmp_path, monkeypatch)
    monkeypatch.setattr(gd_zapret_ui.gd_bg, "is_running", lambda worker: False)
    monkeypatch.setattr(gd_zapret, "set_youtube_ws_mode", lambda path, mode: (True, mode))
    monkeypatch.setattr(gd_zapret, "youtube_ws_state",
                        lambda path: {**page._snap["youtube_ws"], "mode": "ws-fake"})
    monkeypatch.setattr(gd_zapret_ui.gd_journal, "record", lambda *a, **k: None)
    submitted = []
    monkeypatch.setattr(gd_zapret_ui.gd_bg, "submit",
                        lambda fn, done, parent=None: submitted.append((fn, done)) or object())
    page._sync_youtube_ws({**page._snap["youtube_ws"], "mode": "ws-fake"}, True)

    page._on_youtube_ws_activated(page.cmb_youtube_ws.findData("ws-fake"))

    assert submitted == []
    assert "применится при следующем запуске" in page.status.text()


def test_youtube_ws_write_error_is_shown(tmp_path, monkeypatch):
    page = _widget(tmp_path, monkeypatch)
    monkeypatch.setattr(gd_zapret_ui.gd_bg, "is_running", lambda worker: False)
    monkeypatch.setattr(gd_zapret, "set_youtube_ws_mode",
                        lambda path, mode: (False, "не удалось изменить youtube_ws.enabled"))
    page._sync_youtube_ws({**page._snap["youtube_ws"], "mode": "ws-fake"}, True)

    page._on_youtube_ws_activated(page.cmb_youtube_ws.findData("ws-fake"))

    assert "не удалось изменить youtube_ws.enabled" in page.status.text()
    assert page._snap["youtube_ws"]["mode"] == "ws-disorder"


def test_dashboard_tile_separates_service_state_strategy_and_access(monkeypatch):
    monkeypatch.setattr(i18n, "_current", "ru")

    class Board(QWidget):
        host = None

    tile = dash.ZapretTile("w.zapret", Board())
    tile._state = _snapshot(Path("."), service_zapret="RUNNING", service_pid=77,
                            service_strategy="general (ALT11).bat")
    tile._render_state()

    assert tile.value.text() == i18n.t("w.zapret.service_on")
    assert "стратегия: ALT11" in tile.line.text()
    assert "доступ не проверялся" in tile.line.text()
    assert tile.combo.currentData() == "general (ALT11)"

    tile._state["access"] = {
        "total": 5, "passed": 5, "ok": True, "stale": False,
        "checked_at": 1797900000.0, "results": [],
        "context": {"source": "service", "strategy": "general (ALT11)", "running": True},
    }
    tile._render_state()
    assert "доступ 5/5" in tile.line.text()
    assert tile._state["access"]["context"]["source"] == "service"

    tile._state["service_zapret"] = "STOPPED"
    tile._state["ours"] = None
    tile._state["access"]["stale"] = True
    tile._render_state()
    assert tile.value.text() == i18n.t("w.zapret.off")
    assert "доступ устарел 5/5" in tile.line.text()
    assert tile.combo.currentData() == ""


def test_probe_done_saves_result_with_context_and_renders_it(tmp_path, monkeypatch):
    page = _widget(tmp_path, monkeypatch)
    monkeypatch.setattr(gd_zapret_probe, "_access_file", lambda: tmp_path / "zapret_access.json")
    monkeypatch.setattr(gd_zapret_ui.gd_journal, "record", lambda *a, **k: None)
    page._access_context = gd_zapret.access_context(page._snap)
    result = {
        "ok": False, "total": 2, "passed": 1, "failed": 1, "avg_ms": 10.0,
        "checked_at": 1797900000.0,
        "results": [{"name": "Discord", "ok": True}, {"name": "YouTube", "ok": False}],
    }

    page._probe_done(result)

    assert (tmp_path / "zapret_access.json").is_file()
    assert page._snap["access"]["passed"] == 1
    assert page._snap["access"]["context"]["running"] is False
    assert "Доступ проходит частично: 1/2" in page.lbl_access.text()
    saved = gd_zapret_probe.load_access_result(str(tmp_path))
    assert saved is not None and saved["context"]["source"] == "off"
