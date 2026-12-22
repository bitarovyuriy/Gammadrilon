"""Виртуальные порты: транзакции не обращаются к пользовательской системе."""
import pytest


class Ports:
    def __init__(self):
        self.values = {"cpu": "normal", "gpu": "default", "ddc": 37, "hz": 60, "gamma": "manual"}
        self.writes = []
        self.unavailable = set()
        self.fail = set()

    def read(self, key):
        if key in self.unavailable:
            raise ValueError("missing: " + key)
        return self.values[key]

    def prepare(self, key, value, before):
        if value == "invalid":
            raise ValueError("unsupported")
        return value

    def write(self, key, value, before):
        self.writes.append((key, value))
        if key in self.fail:
            raise OSError("rejected: " + key)
        self.values[key] = value
        return value


def test_outcome_lists_applied_skipped_and_failed_with_gpu_reason():
    import gd_changes as changes
    import gd_gpu_reason

    result = changes.Result()
    result.after = {"cpu": "eco", "gamma": object()}
    result.skipped = {"gpu": "компаньон не запущен"}
    text = changes.outcome(result, "Монтаж")
    assert text == "Монтаж: применено: CPU, Гамма; не применено: GPU — нужны права администратора"

    failed = changes.Result()
    failed.after = {"cpu": "eco"}
    failed.fail("gpu", "nvidia-smi не найден")
    assert failed.failed["gpu"] == "nvidia-smi не найден"
    assert changes.outcome(failed, "Игра") == (
        "Игра: применено: CPU; не применено: GPU — ошибка драйвера NVIDIA")

    raw = changes.Result()
    raw.ok = True
    raw.skipped = {"gpu": "Нет данных для безопасного возврата."}
    outcome = changes.outcome(raw, "Ночь")
    assert "GPU — Нет данных для безопасного возврата." in outcome
    assert gd_gpu_reason.classify("компаньон не запущен") == gd_gpu_reason.RIGHTS

    full = changes.Result()
    full.after = {"cpu": 1, "gpu": 2, "ddc": 3, "hz": 4, "gamma": 5}
    assert changes.outcome(full, "Игра") == (
        "Игра: применено: CPU, GPU, DDC, Частота экрана, Гамма")


def test_missing_preflight_checks_all_requested_targets_before_writing():
    import gd_changes as changes
    port = Ports()
    assert not changes.change(port, {"gpu": "quiet", "hz": "invalid"}).ok
    assert not port.writes
    port.unavailable.add("gpu")
    assert not changes.change(port, {"gpu": "quiet", "cpu": "eco"}).ok
    assert not port.writes
    result = changes.change(port, {"gpu": "quiet", "cpu": "eco"}, optional={"gpu"})
    assert result.ok and "gpu" in result.skipped and result.after == {"cpu": "eco"}


def test_midflight_failure_restores_other_components():
    import gd_changes as changes
    port = Ports()
    port.fail.add("gamma")
    initial = port.values.copy()
    outcome = changes.change(port, {"cpu": "eco", "ddc": 29, "gamma": "night"})
    assert not outcome.ok and "gamma" in outcome.note
    assert port.values == initial and ("cpu", "normal") in port.writes


def test_rollback_wont_overwrite_newer_external_change_but_restores_the_rest():
    import gd_changes as changes
    port = Ports()
    first = changes.change(port, {"gpu": "quiet", "ddc": 20, "gamma": "original", "hz": 144})
    assert first.ok
    port.values["ddc"] = 91
    result = changes.restore(port, first.before, first.after)
    assert not result.ok and "ddc" in result.note.lower()
    assert port.values["ddc"] == 91 and port.values["gamma"] == "manual"
    assert port.values["hz"] == 60 and port.values["gpu"] == "default"
    assert ("ddc", 37) not in port.writes


def test_history_not_runnable_from_json_and_only_current_head_is_undoable():
    import gd_changes as changes
    history = changes.History()
    item = {"id": "entry", "reversible": True, "kind": "gamma", "before": "A", "after": "B"}
    history.add(item, {"gamma": "a"}, {"gamma": "b"})
    assert history.lookup(item)
    assert not history.lookup({**item, "before": "spoofed"})
    assert not history.lookup({**item, "id": "other"})
    history.add({**item, "id": "two"}, {"ddc": 11}, {"ddc": 77})
    assert history.lookup(item)
    history.invalidate({"gamma"})
    assert not history.lookup(item)


def test_unverified_cpu_or_unrestorable_custom_profile_blocks_preview(monkeypatch):
    import gd_changes as changes
    import gd_devices
    monkeypatch.setattr(gd_devices, "read", lambda kind: {"active_is_clone": True, "active_scheme": "a",
                                                         "profile": "custom", "clone_scheme": "a"})
    port = changes.Devices(cpu=object())
    with pytest.raises(ValueError):
        port.read("cpu")


def test_preview_hz_is_checked_and_temporary(monkeypatch):
    import gd_hz
    import gd_changes as changes
    calls = []
    current = [60]
    def set_rate(device, value, test_only=False, *, persist=True):
        calls.append((value, test_only, persist))
        if not test_only:
            current[0] = value
        return True, ""
    monkeypatch.setattr(gd_hz, "set_refresh", set_rate)
    monkeypatch.setattr(gd_hz, "supported_rates", lambda: [60, 120, 144])
    monkeypatch.setattr(gd_hz, "refresh_rate", lambda: current[0])
    ports = changes.Devices()
    result = changes.change(ports, {"hz": "max"})
    assert result.ok and current[0] == 144
    assert calls[0][1] and calls[1] == (144, False, False)
    assert changes.restore(ports, result.before, result.after).ok and current[0] == 60
    assert calls[-1] == (60, False, False)


def test_hz_only_keeps_the_live_color_on_apply_and_on_undo(monkeypatch):
    import gd_hz
    import gd_changes as changes
    from gd_gamma import GammaController

    color = GammaController()
    current = [60]
    original = color.build_ramp(1.0, .94)
    written = [original]
    monkeypatch.setattr(color, "_visit", lambda name, fn: fn(name))
    monkeypatch.setattr(color, "_read_from_hdc", lambda dc: written[-1])
    monkeypatch.setattr(color, "_set_on_hdc", lambda dc, buf: written.append((buf[:256], buf[256:512], buf[512:])) or True)
    manual = color.build_ramp(1.17, 1.04)
    assert color._apply_to(None, None, color.ramp_array(*manual))

    def switch(device, value, test_only=False, *, persist):
        if not test_only:
            current[0] = value
            written.append(original)
        return True, ""

    monkeypatch.setattr(gd_hz, "set_refresh", switch)
    monkeypatch.setattr(gd_hz, "supported_rates", lambda: [60, 120])
    monkeypatch.setattr(gd_hz, "refresh_rate", lambda: current[0])
    port = changes.Devices(gamma=color)
    result = changes.change(port, {"hz": 120})
    assert result.ok and result.after == {"hz": 120} and written[-1] == manual
    external = color.build_ramp(.88, 1.01)
    written.append(external)
    assert changes.restore(port, result.before, result.after).ok
    assert current[0] == 60 and written[-1] == external
    assert not color.restore_on_exit() and written[-1] == external


def test_original_and_manual_lut_are_distinct_and_can_be_reinstated():
    from types import SimpleNamespace
    import gd_changes as changes
    from gd_gamma import GammaController
    color = GammaController()
    initial = tuple([min(i * 248 + k, 65535) for i in range(256)] for k in (3, 5, 7))
    written = [initial]
    color.user32 = SimpleNamespace(GetDC=lambda _: 1, ReleaseDC=lambda *_: True)
    color._read_from_hdc = lambda dc: written[-1]
    color._set_on_hdc = lambda dc, buf: written.append(tuple(list(buf[n:n+256]) for n in (0, 256, 512))) or True
    manual = (1.17, 1.04, 0.9, 6200, 9)
    assert color.apply(*manual[:4], manual[4] / 400)
    custom = written[-1]
    ports = changes.Devices(gamma=color, values=manual)
    result = changes.change(ports, {"gamma": "original"})
    assert result.ok and written[-1] == initial
    assert changes.restore(ports, result.before, result.after).ok and written[-1] == custom
    result = changes.change(ports, {"gamma": (1.35, 1.05, 1.0, 6500, 0)})
    assert result.ok
    written.append(initial)
    assert not changes.restore(ports, result.before, result.after).ok and written[-1] == initial


def test_ddc_does_not_apply_to_replaced_monitor():
    import gd_changes as changes
    class Screen:
        value = 37

        def brightness(self):
            return self.value

        def set_brightness(self, value):
            self.value = value
            return True
    first, second = Screen(), Screen()
    second.value = 82
    result = changes.change(changes.Devices(monitor=first), {"ddc": 82})
    assert result.ok and first.value == 82
    refused = changes.restore(changes.Devices(monitor=second), result.before, result.after)
    assert not refused.ok and second.value == 82
    assert changes.restore(changes.Devices(monitor=first), result.before, result.after).ok and first.value == 37


def test_hz_simulation_checks_native_flags_and_never_persists_preview(monkeypatch):
    import gd_hz
    calls = []
    monkeypatch.setattr(gd_hz, "current", lambda d: gd_hz.DEVMODEW())
    monkeypatch.setattr(gd_hz._user32, "ChangeDisplaySettingsExW", lambda d, m, w, f, p: calls.append(f) or 0)
    assert gd_hz.set_refresh(None, 60, test_only=True, persist=False)[0]
    assert gd_hz.set_refresh(None, 60, persist=False)[0]
    assert gd_hz.set_refresh(None, 60)[0]
    assert calls == [gd_hz.CDS_TEST, 0, gd_hz.CDS_UPDATEREGISTRY]


def test_gpu_limit_keeps_verified_profile_identity_only_in_memory(monkeypatch):
    from types import SimpleNamespace
    import gd_gpu
    import gd_changes as changes
    state = {"uuid": "card", "pl": 220, "pl_min": 100, "pl_max": 300}
    requests = []

    def apply(request, timeout):
        requests.append(request)
        state["pl"] = request["pl"]
        return {"ok": True}

    monkeypatch.setattr(gd_gpu, "read_state", lambda: dict(state))
    port = changes.Devices(gpu=SimpleNamespace(call=apply))
    quiet = changes.change(port, {"gpu": "quiet"})
    assert quiet.ok and quiet.after["gpu"].get("profile") == "quiet"
    game = changes.change(port, {"gpu": "game"})
    assert game.ok and game.after["gpu"]["profile"] == "game"
    restored = changes.restore(port, game.before, game.after)
    assert restored.ok and restored.after["gpu"]["profile"] == "quiet"
    assert all("profile" not in request for request in requests)
    state["pl"] = 195  # лимит изменил сам пользователь
    assert not port.read("gpu").get("profile")
