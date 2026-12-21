# -*- coding: utf-8 -*-
"""Жизненный цикл gd_bg.Periodic: удаление owner и отказ submit при shutdown."""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import gd_bg  # noqa: E402
import main  # noqa: E402,F401  # до PyQt5: путь к плагинам Qt на не-ASCII пути
from PyQt5 import sip  # noqa: E402
from PyQt5.QtWidgets import QApplication, QWidget  # noqa: E402

_APP = None


def app():
    global _APP
    _APP = QApplication.instance() or QApplication([])
    return _APP


def test_owner_deleted_while_periodic_worker_runs_is_safe():
    app()
    owner = QWidget()
    started = threading.Event()
    release = threading.Event()
    calls = []

    def fn():
        started.set()
        release.wait(5)
        return "result"

    periodic = gd_bg.Periodic(owner, 1000, fn, calls.append)
    try:
        periodic.trigger()
        assert started.wait(5), "фоновый воркер не стартовал"
        worker = periodic._worker
        assert worker is not None
        assert worker.parent() is None, "QThread не должен быть ребёнком owner"
        assert periodic.busy

        sip.delete(owner)
        assert sip.isdeleted(owner)
        assert periodic.busy, "воркер ещё заблокирован и не должен отменяться"
        assert calls == []

        periodic.trigger()      # после удаления owner тик ничего не запускает
        assert calls == []

        release.set()
        assert worker.wait(5000)
        deadline = time.monotonic() + 5
        while periodic.busy and time.monotonic() < deadline:
            app().processEvents()
            time.sleep(0.01)
        app().processEvents()

        assert periodic.busy is False
        assert periodic._worker is None
        assert calls == [], "callback удалённого owner не должен вызываться"
    finally:
        release.set()
        periodic.stop()


def test_periodic_resets_busy_when_submit_returns_none_during_shutdown(monkeypatch):
    app()
    owner = QWidget()
    calls = []
    monkeypatch.setattr(gd_bg, "_CLOSING", True)
    periodic = gd_bg.Periodic(owner, 1000, lambda: "late", calls.append)
    try:
        periodic.trigger()
        assert periodic._busy is False
        assert periodic.busy is False
        assert periodic._worker is None
        assert calls == []

        periodic.trigger()      # следующий тик не залипает на _busy=True
        assert periodic.busy is False
    finally:
        periodic.stop()
        sip.delete(owner)
