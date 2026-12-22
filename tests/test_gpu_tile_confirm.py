# -*- coding: utf-8 -*-
"""З1 ревью 3.6.3: подсветка профиля GPU подтверждается итогом фоновой операции.

Плитка хранит подтверждённый профиль отдельно от ожидающего. Отказ второго
клика по занятости не гасит подсветку первого запроса, а завершение запроса
(успех или отказ) возвращает подсветку к подтверждённому профилю.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import main as _gd_main  # noqa: E402,F401 — выставляет QT_PLUGIN_PATH до PyQt5
from PyQt5.QtWidgets import QApplication, QWidget  # noqa: E402

import gd_bg  # noqa: E402
import gd_dashboard_ui as dash  # noqa: E402
import gd_gpu_ui  # noqa: E402
import gd_i18n as i18n  # noqa: E402
import gd_metrics  # noqa: E402

_APP = QApplication.instance() or QApplication([])


class FakeSignal:
    def __init__(self):
        self.slots = []

    def connect(self, slot):
        self.slots.append(slot)

    def emit(self, name, ok):
        for slot in list(self.slots):
            slot(name, ok)


class FakePage:
    def __init__(self, sync_result=None):
        self.applied = []
        self.profile_result = FakeSignal()
        self.busy = False
        self.sync_result = sync_result

    def apply_profile(self, profile, *, source=None):
        self.source = source
        if self.busy:
            return False
        self.applied.append(profile)
        if self.sync_result is not None:
            self.profile_result.emit(profile, self.sync_result)
            return self.sync_result is not False
        self.busy = True
        return True

    def complete(self, name, ok):
        self.busy = False
        self.profile_result.emit(name, ok)


class FakeBoard(QWidget):
    host = None

    def __init__(self, page=None):
        super().__init__()
        self.page = page

    def ensure_page(self, key):
        return self.page


def _tile(page):
    return dash.GpuLimitTile("w.gpu_limit", FakeBoard(page))


def _checked(tile):
    return [name for name, button in tile.chips.items() if button.isChecked()]


def test_busy_second_click_keeps_first_pending_then_confirms(monkeypatch):
    monkeypatch.setattr(i18n, "_current", "ru")
    page = FakePage()
    tile = _tile(page)

    tile._pick("game")
    assert page.applied == ["game"]
    assert _checked(tile) == ["game"]

    tile._pick("quiet")                 # первый запрос ещё в работе — отказ
    assert page.applied == ["game"]
    assert _checked(tile) == ["game"], "отказ занятости не должен гасить ожидающий профиль"

    page.complete("game", True)
    assert tile._confirmed == "game"
    assert tile._pending is None
    assert _checked(tile) == ["game"]


def test_success_after_rejected_click_restores_confirmed_highlight():
    page = FakePage()
    tile = _tile(page)

    tile._pick("quiet")
    page.complete("quiet", True)

    tile._pick("game")                  # ожидающий профиль
    assert _checked(tile) == ["game"]
    tile._pick("max")                   # отклонённый второй клик
    assert _checked(tile) == ["game"]
    assert tile._confirmed == "quiet"

    page.complete("game", True)
    assert tile._confirmed == "game"
    assert tile._pending is None
    assert _checked(tile) == ["game"]


def test_failed_result_returns_to_confirmed_profile(monkeypatch):
    monkeypatch.setattr(i18n, "_current", "ru")
    page = FakePage()
    tile = _tile(page)

    tile._pick("game")
    page.complete("game", True)
    tile._pick("max")
    assert _checked(tile) == ["max"]

    page.complete("max", False)
    assert tile._confirmed == "game"
    assert _checked(tile) == ["game"]
    assert tile.line.text() == i18n.t("Профиль не применён: видеокарта не ответила.")


def test_synchronous_rejection_does_not_light_any_button():
    page = FakePage(sync_result=False)
    tile = _tile(page)

    tile._pick("game")

    assert _checked(tile) == []
    assert tile._pending is None
    assert tile._confirmed == ""


class _Worker:
    def isRunning(self):  # noqa: N802 — имя из Qt
        return False


def _gpu_page(monkeypatch):
    jobs = []
    state = {
        "name": "Test GPU", "temp": 40.0, "clock": 1500.0, "clock_mem": None,
        "pl": 300.0, "pl_min": 100.0, "pl_max": 366.0, "pl_default": 300.0,
        "util": 5.0, "mem_used": None, "mem_total": None,
    }

    def submit(fn, done, parent=None, **kwargs):
        jobs.append((fn, done))
        return _Worker()

    monkeypatch.setattr(gd_bg, "submit", submit)
    monkeypatch.setattr(gd_bg, "is_running", lambda worker: False)
    monkeypatch.setattr(gd_metrics, "gpu", lambda: None)
    monkeypatch.setattr(gd_metrics, "gpu_unavailable", lambda: False)
    page = gd_gpu_ui.GpuWidget(standalone=False, config={})
    jobs.clear()                        # фоновая проверка конфликтов из _build
    page._state = state
    state["uuid"] = "simulated-card"
    monkeypatch.setattr(gd_gpu_ui.gd_gpu, "read_state", lambda: dict(state))
    page._journal = lambda *args, **kwargs: None
    page._tick_later = lambda *args, **kwargs: None
    return page, jobs


def test_widget_emits_profile_result_only_after_background_apply(monkeypatch):
    page, jobs = _gpu_page(monkeypatch)
    def apply(request, timeout=None):
        page._state["pl"] = request["pl"]
        return {"ok": True}
    page.client = SimpleNamespace(call=apply)
    events = []
    page.profile_result.connect(lambda name, ok: events.append((name, ok)))

    assert page.apply_profile("game") is True
    assert events == []                 # задача запущена, но итога ещё нет
    assert len(jobs) == 1

    fn, done = jobs.pop()
    done(fn())

    assert events == [("game", True)]
    assert page.current_profile() == "game"
    page.deleteLater()


def test_widget_reports_failed_profile_and_keeps_confirmed_state(monkeypatch):
    page, jobs = _gpu_page(monkeypatch)
    page.client = SimpleNamespace(call=lambda request, timeout=None: {
        "ok": False, "error": "UAC denied"})
    events = []
    page.profile_result.connect(lambda name, ok: events.append((name, ok)))

    assert page.apply_profile("quiet") is True
    assert events == []
    fn, done = jobs.pop()
    done(fn())

    assert events == [("quiet", False)]
    assert page.current_profile() is None
    page.deleteLater()


def test_profile_rejected_on_mismatched_readback(monkeypatch):
    page, jobs = _gpu_page(monkeypatch)
    page.client = SimpleNamespace(call=lambda request, timeout=None: {"ok": True})
    events, replies = [], []
    page.profile_result.connect(lambda name, ok: events.append((name, ok)))
    assert page.apply_profile("quiet", on_done=replies.append) is True
    assert not events and not replies
    assert page.apply_profile("game", on_done=replies.append) is False
    work, done = jobs.pop()
    done(work())
    assert events == [("quiet", False)] and len(replies) == 1 and replies[0]["ok"] is None
    assert page.current_profile() is None
    page.deleteLater()
