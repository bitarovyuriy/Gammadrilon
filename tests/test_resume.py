# -*- coding: utf-8 -*-
"""Сон/пробуждение: пересверка факта, объяснение расхождений, без борьбы."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import main as gd_main  # noqa: E402
import gd_bg  # noqa: E402
import gd_conflicts  # noqa: E402
import gd_gamma_ui  # noqa: E402
import gd_resume  # noqa: E402


def _controller(*, actual="ramp", same=False, apply_ok=True):
    c = NS()
    c.calls = []
    c.read_current = lambda: actual
    c.build_ramp = lambda *a: "target"
    c.ramp_max_diff = lambda a, b: 0 if same else 5000
    c.apply = lambda *a: (c.calls.append(a), apply_ok)[1]
    return c


def test_gamma_state_same_changed_unknown():
    vals = (1.4, 1.0, 1.0, 6500, 0)
    assert gd_resume.gamma_state(_controller(same=True), vals, 2000) == "same"
    assert gd_resume.gamma_state(_controller(same=False), vals, 2000) == "changed"
    assert gd_resume.gamma_state(_controller(actual=None), vals, 2000) == "unknown"
    assert gd_resume.gamma_state(None, vals, 2000) == "unknown"
    assert gd_resume.gamma_state(_controller(), None, 2000) == "unknown"


def test_power_drift_detects_value_scheme_and_dc_changes():
    applied = {"max_state": 50, "epp": 100}
    values = {"max_state": {"ac": 50, "dc": 50}, "epp": {"ac": 100, "dc": 100}}
    snap = {"profile": "eco", "active_scheme": "clone", "clone_scheme": "clone",
            "applied_values": applied, "values": values}
    assert gd_resume.power_drift(snap, "eco") == {}

    values_changed = {"max_state": {"ac": 99, "dc": 50}, "epp": {"ac": 100, "dc": 100}}
    drift = gd_resume.power_drift({**snap, "values": values_changed}, "eco")
    assert list(drift) == ["max_state"]
    assert drift["max_state"] == (50, 99, 50)

    # Другая активная схема (утилита переключила план) — даже значения совпали
    drift = gd_resume.power_drift({**snap, "profile": None, "active_scheme": "other"}, "eco")
    assert "scheme" in drift
    # Ожидаемого профиля нет, но активна не наша копия
    drift = gd_resume.power_drift({**snap, "profile": None, "active_scheme": "other"}, None)
    assert "scheme" in drift
    assert gd_resume.power_drift(None, "eco") == {}
    assert gd_resume.gpu_drift(150, 150) is False
    assert gd_resume.gpu_drift(150, 200) is True
    assert gd_resume.gpu_drift(None, 200) is None
    assert gd_resume.gpu_drift(150, None) is None


def test_gamma_conflict_detection_uses_process_names(monkeypatch):
    import psutil

    monkeypatch.setattr(psutil, "process_iter",
                        lambda attrs=None: iter([NS(info={"name": "FLUX.EXE"})]))
    assert gd_conflicts.gamma_conflict() == "f.lux"
    monkeypatch.setattr(psutil, "process_iter",
                        lambda attrs=None: iter([NS(info={"name": "notepad.exe"})]))
    assert gd_conflicts.gamma_conflict() is None

    def boom(*a, **k):
        raise PermissionError("no process list")

    monkeypatch.setattr(psutil, "process_iter", boom)
    assert gd_conflicts.gamma_conflict() is None


def _check_host(visible=True, tray=None):
    return NS(
        is_quitting=False,
        _gamma_watch_suspended=False,
        _gpu_page=NS(_drift_reported=None, _active_profile="game", _set_status=Mock()),
        _power_page=NS(_set_bottom_status=Mock()),
        set_status=Mock(),
        isVisible=Mock(return_value=visible),
        tray=tray,
    )


def test_resume_mismatch_is_explained_once_without_reapplying(monkeypatch):
    import gd_journal
    import gd_toast

    journal = Mock()
    toast = Mock()
    monkeypatch.setattr(gd_journal, "record", journal)
    monkeypatch.setattr(gd_toast, "show_toast", toast)
    host = _check_host(visible=True)
    expected = {"gamma": (1.4, 1.0, 1.0, 6500, 0), "gpu_plan": 150, "cpu_profile": "eco"}
    result = {
        "gamma": "changed", "gamma_conflict": None,
        "gpu_pl": 200,
        "power": {"profile": "eco", "active_scheme": "clone", "clone_scheme": "clone",
                  "applied_values": {"max_state": 50},
                  "values": {"max_state": {"ac": 99, "dc": 99}}},
    }

    gd_main.MainWindow._resume_checked(host, expected, result)

    text = " ".join(call.args[0] for call in host.set_status.call_args_list)
    assert "система сбросила" in text and "сторож вернёт" in text
    assert "применено 150 Вт" in text and "фактически 200 Вт" in text
    assert "повторно не применяю" in text
    assert "Питание CPU" in text and "Макс. состояние" in text
    assert host._gpu_page._drift_reported == 150
    assert host._gpu_page._active_profile is None
    assert host._gpu_page._set_status.called
    assert host._power_page._set_bottom_status.called
    assert toast.called and journal.called
    assert not host._gamma_watch_suspended, "без известной утилиты сторож сам вернёт один раз"


def test_resume_with_color_utility_suspends_gamma_watcher_and_explains(monkeypatch):
    import gd_journal
    import gd_toast

    monkeypatch.setattr(gd_journal, "record", Mock())
    monkeypatch.setattr(gd_toast, "show_toast", Mock())
    host = _check_host(visible=False, tray=NS(showMessage=Mock()))
    expected = {"gamma": (1.4, 1.0, 1.0, 6500, 0), "gpu_plan": 150, "cpu_profile": "eco"}
    result = {"gamma": "changed", "gamma_conflict": "f.lux", "gpu_pl": 150, "power": None}

    gd_main.MainWindow._resume_checked(host, expected, result)

    assert host._gamma_watch_suspended is True
    text = host.set_status.call_args.args[0]
    assert "f.lux" in text and "Не перезаписываю" in text
    host.tray.showMessage.assert_called_once()
    assert "f.lux" in host.tray.showMessage.call_args.args[1]


def test_resume_no_discrepancy_is_silent(monkeypatch):
    import gd_journal
    import gd_toast

    journal = Mock()
    toast = Mock()
    monkeypatch.setattr(gd_journal, "record", journal)
    monkeypatch.setattr(gd_toast, "show_toast", toast)
    host = _check_host(visible=True)
    expected = {"gamma": (1.4, 1.0, 1.0, 6500, 0), "gpu_plan": 150, "cpu_profile": "eco"}
    result = {
        "gamma": "same", "gamma_conflict": None, "gpu_pl": 150,
        "power": {"profile": "eco", "active_scheme": "clone", "clone_scheme": "clone",
                  "applied_values": {"max_state": 50},
                  "values": {"max_state": {"ac": 50, "dc": 50}}},
    }

    gd_main.MainWindow._resume_checked(host, expected, result)

    assert not host.set_status.called and not toast.called and not journal.called
    assert host._gpu_page._drift_reported is None


def test_power_resume_event_collects_fresh_state_in_background(monkeypatch):
    import gd_gpu
    import gd_power

    jobs = []
    monkeypatch.setattr(gd_bg, "submit",
                        lambda fn, done, **kw: (jobs.append((fn, done)), NS())[1])
    monkeypatch.setattr(gd_gpu, "read_state", lambda: {"pl": 200})
    snapshot = {"profile": "eco", "active_scheme": "clone", "clone_scheme": "clone",
                "applied_values": {"max_state": 50},
                "values": {"max_state": {"ac": 50, "dc": 50}}}
    monkeypatch.setattr(gd_power, "state_snapshot", lambda: snapshot)
    gamma = _controller(same=True)
    host = NS(
        is_quitting=False, _refresh_ddc=Mock(), _start_hz_probe=Mock(),
        _gamma_applied_ok=True, _gamma_applied_values=(1.4, 1.0, 1.0, 6500, 0),
        _gamma_bypassed=False, _gamma_busy=False, _gamma_pending=None,
        _gamma_watch_suspended=False, gamma_controller=gamma,
        _gpu_page=NS(_plan_value=lambda: 150),
        _power_page=NS(current_profile=lambda: "eco"),
        _resume_checked=Mock(),
    )

    gd_main.MainWindow._on_power_resume(host)

    assert len(jobs) == 1
    assert host._resume_pending is True
    assert host._refresh_ddc.called and host._start_hz_probe.called
    fn, done = jobs[0]
    result = fn()
    assert result["gamma"] == "same" and result["gpu_pl"] == 200
    assert result["power"] is snapshot
    done(result)
    assert host._resume_checked.called
    expected, got = host._resume_checked.call_args.args
    assert expected["gpu_plan"] == 150 and expected["cpu_profile"] == "eco"

    # Парный WM_POWERBROADCAST в пределах 2 с не запускает вторую проверку
    gd_main.MainWindow._on_power_resume(host)
    assert len(jobs) == 1


class _GammaHost:
    gamma_watch_tick = gd_gamma_ui.GammaControls.gamma_watch_tick
    _gamma_watched = gd_gamma_ui.GammaControls._gamma_watched
    _gamma_done = gd_gamma_ui.GammaControls._gamma_done

    def __init__(self, controller):
        self._change_locked = False
        self._gamma_bypassed = False
        self._hz_busy = False
        self._gamma_watch_suspended = False
        self._gamma_watch_last_mismatch = 0.0
        self.gamma_animation_timer = NS(isActive=lambda: False)
        self._gamma_applied_ok = True
        self._gamma_busy = False
        self._gamma_pending = None
        self._gamma_applied_values = (1.4, 1.0, 1.0, 6500, 0)
        self.gamma_controller = controller
        self.statuses = []
        self._submit_gamma = lambda: None

    def set_status(self, text, ok=True):
        self.statuses.append((text, ok))


def test_gamma_watcher_restores_once_then_yields_to_other_utility(monkeypatch):
    monkeypatch.setattr(gd_bg, "submit", lambda fn, done, **kw: done(fn()))
    controller = _controller(same=False, apply_ok=True)
    host = _GammaHost(controller)

    host.gamma_watch_tick()
    assert len(controller.calls) == 1
    assert "восстановлена" in host.statuses[-1][0]
    assert host._gamma_watch_last_mismatch > 0 and not host._gamma_watch_suspended

    # Другая программа снова сбросила рампу в пределах окна конфликта:
    # не применяем второй раз, объясняем и засыпаем до ручного применения.
    host.gamma_watch_tick()
    assert len(controller.calls) == 1
    assert host._gamma_watch_suspended is True
    assert "не перезаписывает" in host.statuses[-1][0]

    host.gamma_watch_tick()
    assert len(controller.calls) == 1

    # Ручное/правильное применение снова разрешает сторожу работать
    request = gd_gamma_ui.GammaRequest((1.5, 1.0, 1.0, 6500, 0), save=False)
    host._gamma_active = request
    host._gamma_done({"ok": True})
    assert host._gamma_watch_suspended is False and host._gamma_watch_last_mismatch == 0.0

    host._gamma_watch_last_mismatch = 0.0
    host.gamma_watch_tick()
    assert len(controller.calls) == 2
    assert "восстановлена" in host.statuses[-1][0]


def test_exit_after_resume_reports_uac_denied_and_does_not_reapply(monkeypatch):
    import gd_helper
    import gd_journal
    import gd_metrics

    monkeypatch.setattr(gd_metrics, "stop", Mock())
    record = Mock()
    monkeypatch.setattr(gd_journal, "record", record)
    helper = Mock()
    helper.has_session.return_value = True
    helper.shutdown.return_value = {"ok": False, "data": "bye", "error": "UAC denied"}
    monkeypatch.setattr(gd_helper, "HelperClient", lambda: NS(has_session=lambda: False))
    power = NS(shutdown=Mock(return_value={"ok": True}))
    gpu = NS(client=helper, keep_on_exit=lambda: False)
    window = NS(
        _power_page=NS(client=power),
        _gpu_page=gpu,
        _zapret_page=None,
        config={"settings": {}},
        _restore_before_shutdown=lambda: (True, ""),
        _ddc=None,
        gamma_controller=NS(restore_on_exit=Mock(return_value=True)),
    )

    result = gd_main.MainWindow._cleanup_for_exit(window)

    assert result == {"ok": False, "errors": ["UAC denied"]}
    helper.shutdown.assert_called_once_with(restore=True)
    assert "UAC denied" in str(record.call_args.kwargs.get("why"))
    assert record.call_args.args[0] == "exit_restore"


def test_native_power_broadcast_calls_resume(monkeypatch):
    import ctypes
    from ctypes import wintypes

    called = []
    host = NS(
        _hz_busy=False,
        _on_power_resume=lambda: called.append("resume"),
        hotkey_manager=NS(dispatch=Mock()),
        is_quitting=False,
    )
    msg = wintypes.MSG()
    msg.message = gd_main.WM_POWERBROADCAST
    msg.wParam = 0x0012
    monkeypatch.setattr(gd_main.QMainWindow, "nativeEvent",
                        lambda self, a, b: (False, 0))

    handled, result = gd_main.MainWindow.nativeEvent(host, b"windows_generic_MSG",
                                                    ctypes.addressof(msg))

    assert handled is True and result == 0 and called == ["resume"]
