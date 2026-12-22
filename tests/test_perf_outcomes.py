"""Никаких системных команд: отсроченные ответы вместо аппаратных записей."""
from types import SimpleNamespace as NS
from unittest.mock import Mock

import main
import gd_perf
import gd_power
import gd_gpu
import pytest


class Pending:
    def __init__(self, accept=True):
        self.calls = []
        self.accept = accept

    def apply_profile(self, pid, *, source, on_done, **kwargs):
        self.calls.append((pid, on_done))
        return self.accept


def plan():
    return {"settings": {"perf_limited": False, "perf_profiles": {
        "limited": {"cpu": "eco", "gpu": "quiet"}}}}


@pytest.mark.parametrize("answer", [False, None, True])
def test_toggle_waits_for_all_and_ignores_late_duplicate(answer):
    cpu, gpu, cfg, results = Pending(), Pending(), plan(), []
    gd_perf.toggle(cfg, cpu, gpu, on_done=results.append)
    assert not results and not cfg["settings"]["perf_limited"]
    cpu.calls[0][1]({"ok": True})
    assert not results and not cfg["settings"]["perf_limited"]
    cpu.calls[0][1]({"ok": False})
    gpu.calls[0][1]({"ok": answer, "error": "driver unavailable"})
    gpu.calls[0][1]({"ok": True})
    assert len(results) == 1 and results[0]["ok"] is (answer is True)
    assert cfg["settings"]["perf_limited"] is (answer is True)
    if answer is not True:
        assert results[0]["errors"] and results[0]["cpu"] == "eco" and not results[0]["gpu"]


def test_busy_or_absent_page_is_not_success():
    cfg, results = plan(), []
    gd_perf.toggle(cfg, Pending(False), None, on_done=results.append)
    assert not cfg["settings"]["perf_limited"]
    assert len(results) == 1 and not results[0]["ok"] and len(results[0]["errors"]) == 2


def test_rule_logs_result_only_after_real_completion():
    page, log = Pending(), []
    host = NS(_power_page=page, _report_failure=Mock(), _log_rule_result=lambda r, line: log.append(line))
    rule = {"name": "quiet", "action": {"kind": "cpu_profile", "profile": "eco"}}
    assert main.MainWindow._run_rule_action(host, rule) is None
    assert not log
    page.calls[0][1]({"ok": None, "error": "unverified"})
    assert len(log) == 1 and 'unverified' in log[0]
    assert main.MainWindow._run_rule_action(host, rule) is None
    page.calls[1][1]({"ok": True})
    assert 'CPU' in log[-1] and 'unverified' not in log[-1]


def test_driver_ack_alone_does_not_verify_gpu_or_cpu(monkeypatch):
    import gd_devices
    client = NS(call=Mock(return_value={"ok": True}))
    monkeypatch.setattr(gd_gpu, "read_state", lambda: {"uuid": "A", "pl": 300, "pl_min": 100, "pl_max": 350})
    res = gd_devices.perform("gpu", client, {"cmd": "apply", "pl": 150})
    assert res["ok"] is not True and res["error"] and client.call.called
    monkeypatch.setattr(gd_power, "state_snapshot", lambda: {"profile": "eco", "active_scheme": "clone",
                        "clone_scheme": "clone", "values": {"max_state": {"ac": 99, "dc": 99}}})
    res = gd_devices.perform("cpu", client, {"cmd": "apply", "profile": "eco"})
    assert res["ok"] is not True and res["error"]


def test_verified_gpu_uses_existing_connection_in_background(monkeypatch):
    import gd_devices
    hw = {"uuid": "A", "pl": 300, "pl_min": 100, "pl_max": 350}
    def write(request, timeout):
        hw["pl"] = request["pl"]
        return {"ok": True}
    client = NS(call=Mock(side_effect=AssertionError), call_existing=write)
    monkeypatch.setattr(gd_gpu, "read_state", lambda: dict(hw))
    res = gd_devices.perform("gpu", client, {"cmd": "apply", "pl": 150}, background=True)
    assert res["ok"] is True and res["before"]["pl"] == 300 and res["after"]["pl"] == 150
    assert not client.call.called


def test_cpu_busy_not_accepted_and_verified_callback_after_worker(monkeypatch):
    import gd_bg
    from gd_power_ui import PowerWindow
    jobs, replies = [], []
    monkeypatch.setattr(gd_bg, "submit", lambda fn, done, **kw: jobs.append((fn, done)) or object())
    host = NS(_mutation_busy=lambda: True, _set_busy=Mock(), _last_mhz=1000,
              _set_bottom_status=Mock(), _apply_done=Mock(), client=NS(call=Mock(return_value={"ok": True})))
    host._call_apply = PowerWindow._call_apply.__get__(host)
    assert PowerWindow.apply_profile(host, "eco", on_done=replies.append) is False
    assert not jobs and not replies
    host._mutation_busy = lambda: False
    state = {"profile": "eco", "active_scheme": "C", "clone_scheme": "C", "active_is_clone": True,
             "values": {k: {"ac": v, "dc": v} for k, v in gd_power.PROFILES["eco"].items()}}
    monkeypatch.setattr(gd_power, "state_snapshot", lambda: state)
    assert PowerWindow.apply_profile(host, "eco", on_done=replies.append) is True
    assert not replies
    work, done = jobs.pop()
    done(work())
    assert len(replies) == 1 and replies[0]["ok"] is True


def test_power_tile_and_palette_label_their_own_actions(monkeypatch):
    import gd_dashboard_ui as dash
    import gd_palette
    import gd_i18n as i18n
    page = NS(apply_profile=Mock(return_value=True))
    monkeypatch.setattr(dash, "QTimer", NS(singleShot=Mock()))
    tile = Mock(board=NS(ensure_page=lambda _: page), chips={}, _confirmed="")
    dash.PowerTile._pick(tile, "eco")
    page.apply_profile.assert_called_once_with("eco", source=i18n.t("Главный экран"))
    host = Mock()
    commands = gd_palette.CommandPalette._collect(Mock(mw=host))
    for key, call, name in (("pal.cpu_eco", host.on_cpu_profile, "eco"),
                            ("pal.gpu_quiet", host.on_gpu_profile, "quiet")):
        next(run for label, _, run in commands if label == i18n.t(key))()
        call.assert_called_once_with(name, source=i18n.t("tray.palette"))


def test_perf_reports_initiator_and_does_not_confuse_it_with_a_hotkey():
    import gd_i18n as i18n
    page = Mock()
    page.apply_profile.return_value = True
    source = i18n.t("трей")
    results = []
    gd_perf.toggle(plan(), page, page, source=source, on_done=results.append)
    for call in page.apply_profile.call_args_list:
        assert call.kwargs["source"] == source
        call.kwargs["on_done"]({"ok": True})
    assert results[0]["ok"] and results[0]["source"] == source
