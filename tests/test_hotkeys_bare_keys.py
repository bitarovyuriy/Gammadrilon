# -*- coding: utf-8 -*-
"""Голые печатные клавиши и учёт собственных регистраций в Registrar.

`user32` подменён заглушкой: тесты не ставят реальных глобальных сочетаний.
Проверяем то, что зависит от нашего кода: запрет перехвата обычных клавиш
без модификаторов, канонизацию дублей внутри процесса и очистку карты при
разрегистрации.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import gd_hotkeys  # noqa: E402

# offscreen и пути плагинов — до PyQt5: без этого процесс падает молча
# с кодом 127 на не-ASCII пути (как в test_hotkeys_ui.py)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import main as _gd_main  # noqa: E402,F401  — выставляет QT_PLUGIN_PATH

from PyQt5.QtWidgets import QApplication  # noqa: E402

import gd_hotkeys_ui as ui  # noqa: E402

# QApplication держим в модульной переменной: локальный объект соберёт GC
_APP = None


def _app():
    global _APP
    _APP = QApplication.instance() or QApplication([])
    return _APP


class FakeUser32:
    """Заглушка user32: запоминает вызовы, умеет вернуть отказ 0/1409."""

    def __init__(self, result: int = 1, last_error: int = 0) -> None:
        self.registered: list[tuple] = []
        self.unregistered: list[tuple] = []
        self.result = result
        self.last_error = last_error

    def RegisterHotKey(self, hwnd, hotkey_id, modifiers, vk):  # noqa: N802
        self.registered.append((hwnd, hotkey_id, modifiers, vk))
        return self.result

    def UnregisterHotKey(self, hwnd, hotkey_id):  # noqa: N802
        self.unregistered.append((hwnd, hotkey_id))
        return 1


@pytest.mark.parametrize(
    "spec",
    ["a", "A", "z", "1", "0", "-", "=", ",", ".", ";", "/", "\\", "`", "'", "[", "]", "space"],
)
def test_parse_rejects_bare_printable_keys(spec):
    assert gd_hotkeys.parse(spec) is None
    assert gd_hotkeys.is_bare_printable(spec) is True


def test_parse_allows_modified_and_special_keys():
    assert gd_hotkeys.parse("ctrl+a") == (gd_hotkeys.MOD_CONTROL, ord("A"))
    assert gd_hotkeys.parse("alt+ctrl+1") == (
        gd_hotkeys.MOD_CONTROL | gd_hotkeys.MOD_ALT, ord("1"))
    assert gd_hotkeys.parse("shift+-") == (gd_hotkeys.MOD_SHIFT, 0xBD)
    assert gd_hotkeys.parse("f1") == (0, 0x70)
    assert gd_hotkeys.parse("f12") == (0, 0x7B)
    assert gd_hotkeys.parse("f24") == (0, 0x87)
    assert gd_hotkeys.parse("page up") == (0, 0x21)
    assert gd_hotkeys.parse("scroll lock") == (0, 0x91)
    assert gd_hotkeys.parse("f25") is None


def test_canonical_orders_modifiers_and_aliases():
    assert gd_hotkeys.canonical("ctrl+alt+z") == "ctrl+alt+z"
    assert gd_hotkeys.canonical("alt+ctrl+z") == "ctrl+alt+z"
    assert gd_hotkeys.canonical("control+alt+z") == "ctrl+alt+z"
    assert gd_hotkeys.canonical("windows+s") == "win+s"
    assert gd_hotkeys.canonical("a") == ""


def test_registrar_rejects_bare_printable_without_register_call(monkeypatch):
    fake = FakeUser32()
    monkeypatch.setattr(gd_hotkeys, "user32", fake)
    registrar = gd_hotkeys.Registrar()
    registrar.set_window(11)
    fired: list[str] = []

    for spec in ("a", "1", "-"):
        assert registrar.register(spec, lambda: fired.append(spec)) is None
        assert "без модификатора" in registrar.errors[-1]
        assert "печатную клавишу" in registrar.errors[-1]

    assert fake.registered == []
    assert registrar.dispatch(1) is False


def test_registrar_rejects_duplicate_without_calling_register_hotkey(monkeypatch):
    fake = FakeUser32()
    monkeypatch.setattr(gd_hotkeys, "user32", fake)
    registrar = gd_hotkeys.Registrar()
    registrar.set_window(42)
    fired: list[str] = []

    first = registrar.register("ctrl+alt+z", lambda: fired.append("first"))
    assert first == 1
    assert len(fake.registered) == 1

    for duplicate in ("alt+ctrl+z", "control+alt+z"):
        assert registrar.register(duplicate, lambda: fired.append(duplicate)) is None
        assert "уже используется этим приложением" in registrar.errors[-1]
        assert "занято другой программой" not in registrar.errors[-1]

    assert len(fake.registered) == 1, "дубль не должен снова звать RegisterHotKey"
    assert registrar.dispatch(first) is True
    assert fired == ["first"]

    second = registrar.register("ctrl+alt+x", lambda: fired.append("second"))
    assert second == 2
    assert len(fake.registered) == 2


def test_manager_reports_duplicate_preset_as_own_application(monkeypatch):
    fake = FakeUser32()
    monkeypatch.setattr(gd_hotkeys, "user32", fake)
    manager = _gd_main.HotkeyManager()
    manager.set_window(7)
    errors: list[str] = []
    manager.error.connect(errors.append)

    manager.register({
        "settings": {"hotkeys": {"reset": "ctrl+alt+z"}},
        "presets": [{"hotkey": "alt+control+z"}],
    })

    assert any("уже используется этим приложением" in message for message in errors)
    assert not any("занято другой программой" in message for message in errors)
    registrations_for_z = [item for item in fake.registered if item[3] == ord("Z")]
    assert len(registrations_for_z) == 1


def test_registrar_external_busy_1409_still_means_another_program(monkeypatch):
    fake = FakeUser32(result=0, last_error=gd_hotkeys.ERROR_HOTKEY_ALREADY_REGISTERED)
    monkeypatch.setattr(gd_hotkeys, "user32", fake)
    monkeypatch.setattr(gd_hotkeys.ctypes, "get_last_error", lambda: fake.last_error)
    registrar = gd_hotkeys.Registrar()
    registrar.set_window(1)

    assert registrar.register("ctrl+alt+z", lambda: None) is None
    assert "занято другой программой" in registrar.errors[-1]
    assert registrar._registered == {}
    # Отказ ОС не попал в нашу карту: повторная попытка снова идёт в систему.
    assert registrar.register("alt+ctrl+z", lambda: None) is None
    assert "занято другой программой" in registrar.errors[-1]
    assert len(fake.registered) == 2


def test_unregister_and_clear_release_tracking(monkeypatch):
    fake = FakeUser32()
    monkeypatch.setattr(gd_hotkeys, "user32", fake)
    registrar = gd_hotkeys.Registrar()
    registrar.set_window(55)

    first = registrar.register("ctrl+alt+z", lambda: None)
    second = registrar.register("ctrl+alt+x", lambda: None)
    assert first is not None and second is not None
    assert (first, second) == (1, 2)

    assert registrar.unregister(second) is True
    assert fake.unregistered == [(55, 2)]
    assert registrar.unregister(second) is False
    assert (gd_hotkeys.MOD_CONTROL | gd_hotkeys.MOD_ALT, ord("X")) not in registrar._registered

    again = registrar.register("alt+control+x", lambda: None)
    assert again is not None
    assert again == 3, "после снятия сочетание снова доступно"
    assert len(fake.registered) == 3

    registrar.clear()
    assert fake.unregistered[-2:] == [(55, 1), (55, 3)]
    assert registrar._registered == {}
    assert registrar._callbacks == {}
    assert registrar.dispatch(first) is False
    assert registrar.dispatch(again) is False

    fresh = registrar.register("ctrl+alt+z", lambda: None)
    assert fresh == 1, "clear сбрасывает счётчик и карту"
    assert len(fake.registered) == 4


def _panel():
    _app()
    saved: list[bool] = []
    panel = ui.HotkeysPanel(config={"settings": {}}, save_fn=lambda: saved.append(True))
    return panel, saved


def test_ui_rejects_bare_printable_key_with_explanation():
    panel, saved = _panel()
    try:
        for spec in ("a", "1", "-"):
            panel._fields["reset"].setText(spec)
            ok, reason = panel._validate()
            assert ok is False
            assert "без модификатора" in reason
            assert "печатную клавишу" in reason
            assert spec in reason
            panel._save()
            assert saved == []
            assert "без модификатора" in panel.lbl_status.text()
    finally:
        panel.deleteLater()


def test_ui_rejects_duplicate_after_canonicalizing_aliases():
    panel, saved = _panel()
    try:
        panel._fields["reset"].setText("ctrl+alt+k")
        panel._fields["perf_toggle"].setText("alt+control+k")
        ok, reason = panel._validate()
        assert ok is False
        assert "уже занято" in reason
        assert "ctrl+alt+k" in reason
        panel._save()
        assert saved == []
    finally:
        panel.deleteLater()


def test_ui_accepts_function_key_and_modified_printable():
    panel, _saved = _panel()
    try:
        for key in panel._fields:
            panel._fields[key].clear()
        for spec in ("f9", "ctrl+alt+1", "shift+-"):
            panel._fields["reset"].setText(spec)
            assert panel._validate()[0] is True, spec
    finally:
        panel.deleteLater()
