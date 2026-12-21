# -*- coding: utf-8 -*-
"""К6 ревью 3.6.3: первый клик по плитке CS2 ждёт реальный первый снимок.

В отличие от синхронных заглушек эти тесты держат reload в полёте: плитка
нажимает «Включить»/«Выключить», пока снимка ещё нет, затем приходит ответ
reload, и только тогда отложенное действие уходит в помощник — с настоящими
путём к cs2.exe, состоянием рычага и выбранными пунктами.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import gd_bg  # noqa: E402
import gd_cs2  # noqa: E402
import gd_cs2_ui as cs2ui  # noqa: E402

EXE = r"E:\SteamLibrary\steamapps\common\Counter-Strike Global Offensive\game\bin\win64\cs2.exe"
BALANCED = "381b4222-f694-41f0-9685-ff5bb260df2e"
_APP = None


def app():
    global _APP
    from PyQt5.QtWidgets import QApplication

    _APP = QApplication.instance() or QApplication([])
    return _APP


class _Worker:
    def __init__(self):
        self.running = True

    def isRunning(self):  # noqa: N802 — имя из Qt
        return self.running


class _Jobs:
    """Очередь фоновых задач вместо QThread: ничего не выполняет само."""

    def __init__(self):
        self.items = []

    def submit(self, fn, done, parent=None, **kwargs):
        worker = _Worker()
        self.items.append((fn, done))
        return worker


class _Client:
    def __init__(self):
        self.requests = []

    def call(self, request, timeout=None):
        self.requests.append(request)
        return {"ok": True, "data": {"applied": list(request.get("items") or []),
                                     "already_active": []}}


def _snapshot(*, exe=EXE, can_revert, on_ids=()):
    on_ids = set(on_ids)
    return {
        "exe": exe,
        "found": bool(exe),
        "items": {spec["id"]: spec["id"] in on_ids for spec in gd_cs2.TWEAKS},
        "power": gd_cs2.HIGH_PERF_GUID if on_ids else BALANCED,
        "on": bool(on_ids) and len(on_ids) == len(gd_cs2.TWEAKS),
        "can_revert": can_revert,
        "managed_items": list(on_ids),
        "missing_power": None,
    }


def _payload(snapshot):
    return {"snapshot": snapshot, "diagnostics": [], "video": [], "video_path": None}


def _make_page(monkeypatch, jobs, settings):
    monkeypatch.setattr(gd_bg, "submit", jobs.submit)
    monkeypatch.setattr(gd_cs2, "cs2_pids", lambda: [])
    app()
    return cs2ui.Cs2Widget(config={"settings": settings})


def test_deferred_first_click_applies_with_real_exe_after_first_snapshot(monkeypatch):
    jobs = _Jobs()
    # В конфиге рычаг «включён», но на самом деле система выключена.
    page = _make_page(monkeypatch, jobs, {
        "cs2_on": True,
        "cs2_items": ["fs_opt", "game_mode"],
    })
    client = _Client()
    page._client = client

    assert page._ready is False and page._exe == ""
    assert page._on is True          # сохранённое состояние, ещё не факт системы
    assert len(jobs.items) == 1      # только первый reload

    assert page.toggle() is True     # плитка нажала до готовности
    assert page._want_toggle is True
    assert len(jobs.items) == 1      # действие ещё не ушло
    assert client.requests == []

    # Пришёл ответ первого reload: игра найдена, рычаг в системе выключен.
    jobs.items[0][1](_payload(_snapshot(can_revert=False)))

    assert page._ready is True
    assert page._exe == EXE
    assert page._on is False
    assert page._want_toggle is False
    assert len(jobs.items) == 2, "отложенный toggle должен запустить ровно одну задачу"

    fn, done = jobs.items[1]
    response = fn()
    done(response)

    assert client.requests == [{
        "cmd": "cs2_apply",
        "items": ["fs_opt", "game_mode"],
        "exe": EXE,
    }]
    page.deleteLater()


def test_deferred_first_click_reverts_when_system_is_already_on(monkeypatch):
    jobs = _Jobs()
    # В конфиге рычаг «выключен», но первый снимок покажет сохранённый откат.
    page = _make_page(monkeypatch, jobs, {
        "cs2_on": False,
        "cs2_items": ["fs_opt", "game_mode"],
    })
    client = _Client()
    page._client = client

    assert page._ready is False and page._on is False
    page.toggle()
    assert page._want_toggle is True
    assert len(jobs.items) == 1

    jobs.items[0][1](_payload(_snapshot(
        can_revert=True,
        on_ids=("power_plan", "fs_opt", "game_mode"),
    )))

    assert page._ready is True
    assert page._on is True
    assert page._exe == EXE
    assert page._want_toggle is False
    assert len(jobs.items) == 2

    fn, done = jobs.items[1]
    response = fn()
    done(response)

    assert client.requests == [{"cmd": "cs2_revert"}]
    page.deleteLater()
