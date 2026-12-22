"""Один поток действий: профили поверх ручного режима, предпросмотр и история."""
from copy import deepcopy
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

import main
import gd_bg
import gd_journal


@pytest.fixture
def rig(monkeypatch, tmp_path):
    import gd_session_ui as ui
    import gd_changes as changes
    state = {"hz": 60, "ddc": changes.Light(None, 37), "cpu": "normal", "gpu": "default",
             "gamma": changes.Color({None: "actual"}, (1.17, 1.04, .9, 6200, 9))}
    jobs = []
    timer = Mock()
    clock = [1.0]
    monkeypatch.setattr(ui, "monotonic", lambda: clock[0])
    monkeypatch.setattr(ui, "QTimer", lambda *_: timer)
    monkeypatch.setattr(gd_journal, "journal_path", lambda: tmp_path / "history.jsonl")
    monkeypatch.setattr(gd_bg, "submit", lambda fn, done, **kw: jobs.append((fn, done)) or object())
    monkeypatch.setattr(changes, "summary", lambda d: str(d))

    class Ports:
        def read(self, key):
            return state[key]

        def prepare(self, key, value, before):
            if key == "gamma" and isinstance(value, tuple):
                return changes.Color({None: value}, value)
            if key == "ddc" and isinstance(value, int):
                return changes.Light(None, value)
            return 144 if value == "max" else value

        def write(self, key, value, before):
            state[key] = value
            return value

    def drain():
        for _ in range(10):
            if not jobs:
                return
            fn, done = jobs.pop(0)
            done(fn())
        pytest.fail("action did not settle")

    cfg = deepcopy(main.DEFAULT_CONFIG)
    cfg["settings"]["mode_apps"] = [{"exe": "sample.exe", "mode_id": "game"}]
    host = NS(config=cfg, is_quitting=False, set_status=Mock(), tabs=Mock(),
              _power_page=NS(_mutation_busy=lambda: False), _gpu_page=NS(),
              _save_config=Mock(), _auto_prev_hz=None, _auto_prev_index=None,
              _auto_profile_tick=Mock(), _ddc_timer=NS(isActive=lambda: False),
              gamma_animation_timer=NS(isActive=lambda: False))
    session = ui.Session(host)
    monkeypatch.setattr(session, "ports", lambda **kw: Ports())
    monkeypatch.setattr(session, "sync", Mock())
    monkeypatch.setattr(session, "notify", Mock())
    host.changes = session
    return NS(s=session, host=host, state=state, original=state.copy(), drain=drain, clock=clock, jobs=jobs, timer=timer)


def test_mode_preview_timeout_never_commits_or_overwrites_newer_values(rig):
    x = rig
    assert x.s.mode("night", preview=True)
    assert not x.s.mode("edit")
    x.drain()
    assert x.s.preview and x.host._change_locked and x.state["ddc"].level == 25
    assert not x.host._save_config.called and not gd_journal.recent()
    x.clock[0] += 16
    x.s.tick()
    x.drain()
    assert x.state == x.original and not x.host._change_locked and not x.s.preview
    assert x.s.uid == "normal" and not x.host._save_config.called


def test_confirmation_after_deadline_also_rolls_back(rig):
    assert rig.s.mode("game", preview=True)
    rig.drain()
    rig.clock[0] += 17
    rig.s.confirm()
    rig.drain()
    assert rig.state == rig.original and rig.s.uid == "normal"


def test_preview_summary_is_temporary_and_not_a_success_before_confirm(rig):
    x = rig
    assert x.s.mode("night", preview=True)
    x.drain()

    note = x.s.notify.call_args.args[0]
    assert note.startswith("Ночь: временно применено:")
    assert "включил: Главный экран" in note
    assert "Оставить" in note
    assert x.s.notify.call_args.kwargs["ok"] is False
    assert not x.host._save_config.called and not gd_journal.recent()


def test_mode_commit_notifies_summary_with_applied_and_missing_reason(rig):
    import gd_changes as changes
    import gd_session_ui as ui

    x = rig
    result = changes.Result()
    result.before = {"cpu": "normal", "gpu": "default", "gamma": "old"}
    result.after = {"cpu": "eco", "gamma": "new"}
    result.skipped = {"gpu": "компаньон не запущен"}
    trial = ui.Trial(ui.Layer("game", {"cpu": "normal"}, {"cpu": "eco"}, ""),
                     result, "Игра", "Главный экран", 0)

    x.s._commit(trial)

    note = x.s.notify.call_args.args[0]
    assert note == ("Игра: применено: CPU, Гамма; не применено: GPU — нужны права "
                    "администратора · включил: Главный экран")
    assert x.s.notify.call_args.kwargs["ok"] is False

    failed = changes.Result()
    failed.after = {"cpu": "eco"}
    failed.fail("gpu", "nvidia-smi не найден")
    x.s._problem(failed, "Игра")
    assert x.s.notify.call_args.args[0] == (
        "Игра: применено: CPU; не применено: GPU — ошибка драйвера NVIDIA")
    assert x.s.notify.call_args.kwargs == {}


def _notes(session):
    return [call.args[0] for call in session.notify.call_args_list
            if call.args and isinstance(call.args[0], str)]


def test_active_mode_shows_who_enabled_it_and_clears_on_normal(rig):
    x = rig
    assert x.s.mode("night")
    x.drain()
    assert x.s.active_source() == "Главный экран"
    assert any("включил: Главный экран" in note for note in _notes(x.s))

    assert x.s.mode("normal")
    x.drain()
    assert x.s.active_source() == ""


def test_tray_announcement_toasts_once_with_tray_source(rig, monkeypatch):
    import gd_i18n as i18n
    import gd_toast

    toast = Mock()
    monkeypatch.setattr(gd_toast, "show_toast", toast)
    x = rig
    import gd_session_ui as ui

    monkeypatch.setattr(x.s, "notify", ui.Session.notify.__get__(x.s))
    assert x.s.mode("night", origin=i18n.t("трей"), announce=True)
    x.drain()

    assert x.s.active_source() == i18n.t("трей")
    assert toast.call_count == 1
    assert toast.call_args.args[1] == "ok"
    assert "включил: трей" in toast.call_args.args[0]


def test_tray_refusal_toasts_rights_reason_and_keeps_previous_mode(rig, monkeypatch):
    import gd_changes
    import gd_i18n as i18n
    import gd_toast

    bad = gd_changes.Result()
    bad.fail("gpu", "хелпер не запустился (нужны права администратора)")
    monkeypatch.setattr(gd_changes, "change", lambda *a, **k: bad)
    toast = Mock()
    monkeypatch.setattr(gd_toast, "show_toast", toast)
    x = rig
    import gd_session_ui as ui

    monkeypatch.setattr(x.s, "notify", ui.Session.notify.__get__(x.s))
    assert x.s.mode("game", origin=i18n.t("трей"), announce=True)
    x.drain()

    assert x.s.uid == "normal"
    assert toast.call_count == 1
    assert toast.call_args.args[1] == "warn"
    assert "GPU — нужны права администратора" in toast.call_args.args[0]


def test_auto_mode_shows_application_source(rig):
    x = rig
    assert x.s.focus("sample.exe")
    x.drain()
    assert x.s.active_source() == "Автопрофиль: sample.exe"
    assert any("включил: Автопрофиль: sample.exe" in note for note in _notes(x.s))


def test_manual_mode_survives_app_and_normal_restores_manual_screen(rig):
    x = rig
    assert x.s.mode("night", preview=True)
    x.drain()
    x.s.confirm()
    x.drain()
    night = x.state.copy()
    assert x.s.uid == "night" and not x.host._change_locked
    assert x.s.focus("SAMPLE.EXE")
    x.drain()
    assert x.s.uid == "game" and x.state["hz"] == 144
    assert x.s.focus("sample.exe") and not x.jobs
    x.s.focus("desktop.exe")
    x.drain()
    assert x.state == night and x.s.uid == "night"
    assert x.s.mode("normal")
    x.drain()
    assert x.state == x.original and x.s.uid == "normal"
    assert any("sample.exe" in e["source"].lower() and e["before"] and e["after"] for e in gd_journal.recent())


def test_focus_does_not_leave_game_on_when_next_app_mode_is_unavailable(rig):
    x = rig
    settings = x.host.config["settings"]
    settings["modes"] = [{"id": "cut", "name": "Cut", "gamma": "deleted"}]
    settings["mode_apps"].append({"exe": "editor.exe", "mode_id": "cut"})
    x.host._auto_profile_tick.side_effect = lambda: x.s.focus("editor.exe")
    assert x.s.focus("sample.exe")
    x.drain()
    assert x.state["hz"] == 144
    assert x.s.focus("editor.exe")
    x.drain()
    assert x.state == x.original and not x.s.auto.exe
    assert not x.host._change_locked


def test_history_undo_verifies_state_before_writing_and_consumes_identity(rig):
    x = rig
    assert x.s.mode("game")
    x.drain()
    entry = gd_journal.recent()[0]
    assert x.s.can_undo(entry) and not x.s.can_undo({**entry, "target": "renamed"})
    done = Mock()
    x.state["hz"] = 75
    x.s.undo(entry, done)
    x.drain()
    assert done.call_count == 1 and not done.call_args.args[0]
    assert x.state["hz"] == 75 and x.state["gamma"] == x.original["gamma"]
    assert not x.s.can_undo(entry)


def test_return_on_quit_covers_preview_and_confirmed_modes(rig):
    x = rig
    assert x.s.mode("night")
    x.drain()
    assert x.s.mode("game", preview=True)
    x.drain()
    assert x.s.restore_on_exit() == []
    assert x.state == x.original


def test_manual_change_is_not_rolled_back_by_older_mode(rig):
    x = rig
    assert x.s.mode("night")
    x.drain()
    old = x.state["ddc"]
    x.state["ddc"] = type(old)(None, 42)
    x.s.record("ddc", {"ddc": old}, {"ddc": x.state["ddc"]}, "DDC", "UI")
    x.s.mode("normal")
    x.drain()
    assert x.state["ddc"].level == 42 and x.state["cpu"] == x.original["cpu"]
