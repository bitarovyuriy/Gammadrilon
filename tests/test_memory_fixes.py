# -*- coding: utf-8 -*-
"""Регрессии памяти: привилегия рабочих наборов, контракт списка процессов, PDH."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import gd_memory  # noqa: E402

_APP = None


def app():
    global _APP
    from PyQt5.QtWidgets import QApplication

    _APP = QApplication.instance() or QApplication([])
    return _APP


# --- empty_working_sets_native: привилегия SeIncreaseQuotaPrivilege ---------


def test_empty_working_sets_enables_quota_privilege(monkeypatch):
    enabled = []
    closed = []
    monkeypatch.setattr(
        gd_memory, "enable_privilege",
        lambda name: enabled.append(name) or (True, "включена"),
    )
    monkeypatch.setattr(gd_memory, "k32", NS(
        OpenProcess=lambda access, inherit, pid: 77,
        CloseHandle=lambda handle: closed.append(handle),
    ))
    monkeypatch.setattr(gd_memory, "psapi", NS(EmptyWorkingSet=lambda handle: True))

    ok, _message, count = gd_memory.empty_working_sets_native([10, 20])

    assert ok and count == 2
    assert enabled == ["SeIncreaseQuotaPrivilege"]
    assert closed == [77, 77]


# --- list_processes_report: ([], "") vs ([], причина) -----------------------


class _Proc:
    def __init__(self, info):
        self.info = info


def _psutil(procs=(), error=None):
    def process_iter(attrs=None):
        if error is not None:
            raise error
        return iter(procs)

    return NS(
        process_iter=process_iter,
        NoSuchProcess=type("NoSuchProcess", (Exception,), {}),
        AccessDenied=type("AccessDenied", (Exception,), {}),
    )


def test_list_processes_report_empty_iter_is_empty_not_error(monkeypatch):
    monkeypatch.setattr(gd_memory, "psutil", _psutil())

    assert gd_memory.list_processes_report() == ([], "")


def test_list_processes_report_without_rss_is_empty_not_error(monkeypatch):
    proc = _Proc({"pid": 1, "name": "idle", "memory_info": None})
    monkeypatch.setattr(gd_memory, "psutil", _psutil([proc]))

    assert gd_memory.list_processes_report() == ([], "")
    assert gd_memory.list_processes(0) == []


def test_list_processes_report_sorts_and_limits(monkeypatch):
    procs = [
        _Proc({"pid": 1, "name": "small", "memory_info": NS(rss=10)}),
        _Proc({"pid": 2, "name": "big", "memory_info": NS(rss=30)}),
    ]
    monkeypatch.setattr(gd_memory, "psutil", _psutil(procs))

    rows, err = gd_memory.list_processes_report(1)

    assert err == ""
    assert [(row["pid"], row["rss"]) for row in rows] == [(2, 30)]


def test_list_processes_report_zero_limit_is_reason(monkeypatch):
    proc = _Proc({"pid": 1, "name": "small", "memory_info": NS(rss=10)})
    monkeypatch.setattr(gd_memory, "psutil", _psutil([proc]))

    rows, err = gd_memory.list_processes_report(0)

    assert rows == []
    assert err


def test_list_processes_report_negative_limit_is_reason(monkeypatch):
    proc = _Proc({"pid": 1, "name": "small", "memory_info": NS(rss=10)})
    monkeypatch.setattr(gd_memory, "psutil", _psutil([proc]))

    rows, err = gd_memory.list_processes_report(-5)

    assert rows == []
    assert err


def test_list_processes_report_unreadable_iter_is_reason(monkeypatch):
    monkeypatch.setattr(gd_memory, "psutil", _psutil(error=RuntimeError("access denied")))

    rows, err = gd_memory.list_processes_report()

    assert rows == []
    assert "RuntimeError" in err and "access denied" in err


def test_list_processes_report_missing_psutil_is_reason(monkeypatch):
    monkeypatch.setattr(gd_memory, "psutil", None)

    rows, err = gd_memory.list_processes_report()

    assert rows == []
    assert err


# --- MemorySensors: закрытие PDH-запроса ------------------------------------


def _fake_pdh(open_handle=55, add_side_effect=None, close=None):
    def open_query(_name, _user, out):
        if open_handle is None:
            return 1
        out._obj.value = open_handle
        return 0

    if isinstance(add_side_effect, BaseException):
        def add_counter(*_args):
            raise add_side_effect
    elif add_side_effect is not None:
        add_counter = add_side_effect
    else:
        def add_counter(*_args):
            return 0

    return NS(
        PdhOpenQueryW=open_query,
        PdhAddEnglishCounterW=add_counter,
        PdhCollectQueryData=lambda *args: 0,
        PdhGetFormattedCounterValue=lambda *args: 1,
        PdhCloseQuery=(close if close is not None else Mock()),
    )


def test_memory_sensors_closes_query_on_init_exception(monkeypatch):
    close = Mock()
    monkeypatch.setattr(
        gd_memory, "pdh",
        _fake_pdh(add_side_effect=OSError("bad counter"), close=close),
    )

    with pytest.raises(OSError, match="bad counter"):
        gd_memory.MemorySensors()

    close.assert_called_once()
    assert close.call_args.args[0].value == 55


def test_memory_sensors_close_releases_query_once(monkeypatch):
    close = Mock()
    monkeypatch.setattr(gd_memory, "pdh", _fake_pdh(open_handle=99, close=close))
    monkeypatch.setattr(gd_memory.time, "sleep", lambda _seconds: None)

    sensors = gd_memory.MemorySensors()
    assert sensors._q.value == 99
    sensors.close()
    sensors.close()

    close.assert_called_once()
    assert close.call_args.args[0].value == 99
    assert sensors._q.value is None
    assert not sensors._ok


def test_memory_sensors_does_not_close_without_query(monkeypatch):
    close = Mock()
    monkeypatch.setattr(gd_memory, "pdh", _fake_pdh(open_handle=None, close=close))

    gd_memory.MemorySensors().close()

    close.assert_not_called()


# --- UtilsWidget: закрытие сенсоров -----------------------------------------


def _make_utils(monkeypatch, tmp_path):
    import gd_bg
    import gd_extra
    import gd_profiles
    import gd_rules
    import gd_utils_ui

    app()
    monkeypatch.setattr(gd_bg, "submit", lambda *a, **k: None)
    monkeypatch.setattr(gd_bg, "is_running", lambda *a, **k: False)
    monkeypatch.setattr(gd_rules, "_base_dir", lambda: tmp_path)
    monkeypatch.setattr(gd_extra, "timer_ms", lambda: 15.6)
    monkeypatch.setattr(gd_profiles, "load_quiet", lambda: {})
    return gd_utils_ui.UtilsWidget(standalone=False, host=None)


def test_utils_widget_close_event_closes_sensors(monkeypatch, tmp_path):
    from PyQt5.QtGui import QCloseEvent

    utils = _make_utils(monkeypatch, tmp_path)
    sensors = NS(close=Mock())
    utils._sensors = sensors

    utils.closeEvent(QCloseEvent())

    sensors.close.assert_called_once()
    assert utils._sensors is None
    utils.deleteLater()


def test_utils_widget_destroyed_closes_sensors(monkeypatch, tmp_path):
    from PyQt5 import sip

    utils = _make_utils(monkeypatch, tmp_path)
    sensors = NS(close=Mock())
    utils._sensors = sensors

    sip.delete(utils)

    sensors.close.assert_called_once()


def test_utils_widget_destroyed_without_sensors_is_safe(monkeypatch, tmp_path):
    from PyQt5 import sip

    utils = _make_utils(monkeypatch, tmp_path)
    utils._sensors = None

    sip.delete(utils)
