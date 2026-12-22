"""Сценарии настоящего окна на виртуальных устройствах. Только отдельным процессом."""
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import traceback
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
PROFILE = Path(tempfile.mkdtemp(prefix="gd_modes_"))
for key in ("LOCALAPPDATA", "APPDATA", "ProgramData"):
    os.environ[key] = str(PROFILE / key)
os.environ.update(QT_QPA_PLATFORM="offscreen", QT_QPA_FONTDIR="C:/Windows/Fonts", GD_PORTABLE="0", GD_QUIET="1")

import main  # noqa: E402
import gd_bg  # noqa: E402
import gd_gpu  # noqa: E402
import gd_helper  # noqa: E402
import gd_hz  # noqa: E402
import gd_journal  # noqa: E402
import gd_metrics  # noqa: E402
import gd_power  # noqa: E402
import gd_power_ui  # noqa: E402
import gd_toast  # noqa: E402
import gd_winwatch  # noqa: E402
from PyQt5.QtCore import QTimer  # noqa: E402
from PyQt5.QtWidgets import QApplication, QSystemTrayIcon  # noqa: E402

errors = []


def fatal(*exc):
    errors.append("".join(traceback.format_exception(*exc)))
    print(errors[-1], file=sys.stderr, flush=True)


sys.excepthook = fatal
config = main.config_path()
assert config.is_relative_to(PROFILE) and gd_journal.journal_path().is_relative_to(PROFILE)
config.parent.mkdir(parents=True, exist_ok=True)
manual = (1.17, 1.04, .9, 6200, 9)
current = dict(zip(("brightness", "contrast", "gamma", "temperature", "shadow"), manual))
config.write_text(json.dumps({"settings": {"first_run_done": True, "sensors": False, "language": "ru",
                                          "zapret_auto_update_check": False, "current": current}}), encoding="utf-8")
original = tuple([i * 243 + k for i in range(256)] for k in (3, 5, 7))
frames = [original]
frequency = [60]
commands = []


def set_gamma(self, dc, buf):
    frames.append(tuple(list(buf[n:n+256]) for n in (0, 256, 512)))
    return True


def set_hz(device, hz, test_only=False, *, persist=True):
    if not test_only:
        frequency[0] = hz
        frames.append(original)  # при смене частоты драйвер сбрасывает LUT
    return True, ""


class Monitor:
    description = "Monitor A"
    supported = True
    level = 37

    def brightness(self):
        return self.level

    def set_brightness(self, value):
        self.level = value
        return True


class Client:
    def __init__(self, kind):
        self.kind = kind

    def alive(self):
        return True

    has_session = alive

    def call(self, cmd, timeout=None):
        commands.append((self.kind, cmd))
        if self.kind == "gpu":
            devices["gpu"]["pl"] = cmd["pl"]
        elif cmd["cmd"] == "restore":
            devices["cpu"] = deepcopy(stock)
        else:
            profile = cmd["profile"]
            devices["cpu"] = {"active_scheme": "clone", "clone_scheme": "clone", "active_is_clone": True,
                              "original_scheme": "system", "profile": profile,
                              "values": {k: {"ac": v, "dc": v} for k, v in gd_power.PROFILES[profile].items()}}
        return {"ok": True}

    call_existing = call


stock = {"active_scheme": "system", "active_is_clone": False, "profile": None, "values": {}}
devices = {"cpu": deepcopy(stock), "gpu": {"uuid": "vGPU", "pl": 220, "pl_min": 100, "pl_max": 300}}
monitor = Monitor()


def offline(*args, **kwargs):
    return {"ok": False, "error": "fake client only"}


def noop(*args, **kwargs):
    return None


for client in (gd_helper.HelperClient, gd_power_ui.PowerClient):
    client.call = client.call_existing = offline
    client.shutdown = offline
gd_power_ui.PowerClient.clean_clones = gd_power_ui.PowerClient.recover_leftover = offline


def read_cpu() -> dict:
    return deepcopy(devices["cpu"])


def read_gpu() -> dict:
    return deepcopy(devices["gpu"])


patch.object(gd_power, "state_snapshot", read_cpu).start()
patch.object(gd_gpu, "read_state", read_gpu).start()
main.GammaController._set_on_hdc = set_gamma
main.GammaController._read_from_hdc = lambda *a: frames[-1]
gd_hz.set_refresh = set_hz
gd_hz.refresh_rate = lambda *a: frequency[0]
gd_hz.supported_rates = lambda *a: [60, 120, 144]
gd_hz.current_mode_summary = lambda *a: str(frequency[0])
gd_winwatch.process_path = lambda pid: {1: 'play.exe', 2: 'cut.exe'}.get(pid, 'desk.exe')
main.HotkeyManager.register = main.HotkeyManager.set_window = noop
for name in ("_start_ddc_probe", "_start_foreground_watch", "_sync_startup", "_start_sensor_helper",
             "_gpu_autostart_check", "check_updates", "_play_perf_sound"):
    setattr(main.MainWindow, name, noop)
gd_toast.show_toast = QSystemTrayIcon.show = noop
app = QApplication([])
app.setStyleSheet(main.build_app_stylesheet())


def wait(predicate, label):
    end = time.monotonic() + 8
    while True:
        app.processEvents()
        assert not errors, errors
        if predicate():
            return
        assert time.monotonic() < end, (label, win.status_label.text(), commands)
        time.sleep(.005)


def settled():
    return (not getattr(win, "_change_locked", False) and not win._hz_busy and not win.gamma_animation_timer.isActive()
            and not getattr(win, "_gamma_busy", False) and not win._ddc_timer.isActive()
            and not getattr(win, "_ddc_busy", False) and not getattr(win, "_hz_loading", False))


def exercise():
    wait(settled, "startup")
    assert win._gamma_applied_values == manual
    assert win._gamma_applied_ok
    start_ramp = frames[-1]
    h = win._home_page
    assert "w.gamma" in h._tiles and "w.zapret" not in h._tiles
    panel = h.modes
    scroll = win._page_slots["tab.home"]
    win.resize(910, 700)
    app.processEvents()
    assert scroll.verticalScrollBar().maximum() == 0, "default dashboard should fit at 910 × 700"
    win.resize(720, 560)
    app.processEvents()
    assert scroll.horizontalScrollBar().maximum() == 0
    hints = win._sb_hints
    shortcuts = win.config["settings"]["hotkeys"]
    previous_keys = dict(shortcuts)
    shortcuts.update(palette="ctrl+shift+f2", reset="", reset_everything="ctrl+alt+r")
    win.reload_hotkeys()
    win._sb_cpu.setText("CPU 4.70 GHz · 100% · 80 °C")
    win._sb_gpu.setText("GPU 75 °C · 250/320 W")
    win._sb_ram.setText("RAM 55%")
    app.processEvents()
    assert hints.fontMetrics().horizontalAdvance(hints.text()) <= hints.contentsRect().width(), hints.text()
    assert "Ctrl+Shift+F2" in hints.toolTip() and "Ctrl+Alt+Z" not in hints.toolTip()
    assert "Ctrl+Alt+R" in hints.text() and "стоп-кран" in hints.text()
    win.resize(1280, 720)
    app.processEvents()
    assert hints.text() == hints.toolTip() and "Ctrl+Shift+F2" in hints.text()
    shortcuts.clear()
    shortcuts.update(previous_keys)
    win.reload_hotkeys()
    win.resize(720, 560)
    app.processEvents()
    gpu_tile = h._tiles["w.gpu_limit"]
    for button in gpu_tile.chips.values():
        if button.isVisible():
            assert button.width() >= button.fontMetrics().horizontalAdvance(button.text())
    assert any(b.isVisible() for b in gpu_tile.chips.values()) or gpu_tile.selector.combo.isVisible()
    h.btn_edit.click()
    assert h.editing and h.btn_add.isVisible() and h.btn_reset.isVisible()
    h.btn_edit.click()
    win.resize(910, 700)
    app.processEvents()
    win._power_page._clones_checked = win._power_page._leftover_checked = True
    win._power_page.client, win._gpu_page.client = Client("cpu"), Client("gpu")
    win._ddc_monitor = monitor
    win._ddc_level_read((monitor, 37))
    panel.bypass.click()
    wait(settled, "bypass")
    assert win._gamma_bypassed and frames[-1] == original
    panel.bypass.click()
    wait(settled, "color")
    assert not win._gamma_bypassed and frames[-1] == start_ramp
    panel.edit.click()
    editor = panel.editor
    editor.name.setText("Кино")
    editor.color.setCurrentIndex(editor.color.findData("night"))
    editor.cpu.setCurrentIndex(editor.cpu.findData("eco"))
    editor.gpu.setCurrentIndex(editor.gpu.findData("quiet"))
    editor.hz.setCurrentIndex(editor.hz.findData(120))
    editor.ddc.setValue(28)
    editor.apps.setText("cut.exe")
    win.set_language("en")
    app.processEvents()
    assert panel.back.text() == main.i18n.t("Вернуть как было") and panel.bypass.text() == "Bypass color correction"
    assert panel.buttons["game"].text() == "Game" and editor.name.text() == "Кино"
    assert editor.ddc.value() == 28 and editor.apps.text() == "cut.exe"
    assert editor.hz.currentData() == 120 and editor.color.currentData() == "night"
    assert editor.preview.text() == "Try for 15 s" and win.trial_bar.confirm.text() == "Keep"
    assert h.btn_edit.text() == main.i18n.t("home.edit")
    assert "reset all" in win._sb_hints.toolTip()
    win.set_language("ru")
    app.processEvents()
    assert panel.back.text() == "Вернуть как было" and editor.preview.text() == "Попробовать на 15 с"
    assert editor.name.text() == "Кино" and editor.ddc.value() == 28
    editor.save.click()
    assert win.config["settings"]["mode_apps"][0]["exe"] == "cut.exe"
    # Проверяем состояние в момент появления таймера, до следующего тика главного экрана.
    h._timer.stop()
    h._on_tick()
    editor.preview.click()
    wait(lambda: win.trial_bar.isVisible(), "preview")
    tile = h._tiles["w.gamma"]
    gpu_tile = h._tiles["w.gpu_limit"]  # после смены языка виджеты пересобраны
    assert "0.75" in tile.value.text() and "28%" in tile.line.text() and "120" in tile.line.text(), (
        tile.value.text(), tile.line.text())
    assert panel.custom.currentData() == editor.select.currentData() and panel.back.isHidden()
    assert panel.note.text() != main.i18n.t("Переключаю профили…") and not editor.isVisible()
    assert win.trial_bar.cancel.isEnabled() and win.trial_bar.confirm.isEnabled()
    assert win._change_locked and monitor.level == 28 and frequency[0] == 120
    assert devices["cpu"]["profile"] == "eco" and devices["gpu"]["pl"] == 150
    assert h._tiles["w.power"].chips["eco"].isChecked() and main.i18n.t("ECO") in win._tb_mode.text()
    assert "150" in gpu_tile.value.text() and "150" in h._tiles["w.gpu"].line.text()
    assert win._gpu_page.current_profile() == "quiet"
    assert gpu_tile.selector.combo.currentData() == "quiet" and gpu_tile.chips["quiet"].isChecked()
    assert (gd_metrics.gpu() or {}).get("pl") == 150 and "150" in win._side_badge("tab.gpu")
    assert win.config["settings"]["current"] == current
    win.changes.preview.deadline = time.monotonic() - .1
    wait(settled, "timeout")
    assert editor.isVisible() and panel.back.isVisible() and editor.name.text() == "Кино"
    assert "1.17" in tile.value.text() and "37%" in tile.line.text() and "60" in tile.line.text()
    assert not any(b.isChecked() for b in h._tiles["w.power"].chips.values())
    assert "220" in gpu_tile.value.text() and main.i18n.t("не применён") in win._tb_mode.text()
    assert gpu_tile.selector.combo.currentData() is None and not win._gpu_page.current_profile()
    h._timer.start()
    assert monitor.level == 37 and frequency[0] == 60 and frames[-1] == start_ramp
    assert devices["cpu"] == stock and devices["gpu"]["pl"] == 220
    win._fg_pid = 2
    win._auto_profile_tick()
    wait(settled, "mode by app")
    assert monitor.level == 28 and win._gamma_applied_values[0] == .75 and frequency[0] == 120
    win._fg_pid = 3
    win._auto_profile_tick()
    wait(settled, "leave mode")
    assert win._gamma_applied_values == manual and monitor.level == 37 and frequency[0] == 60
    assert any("cut.exe" in e["source"] for e in gd_journal.recent())
    panel.buttons["night"].click()
    wait(settled, "night")
    assert win.changes.uid == "night" and monitor.level == 25
    entry = gd_journal.recent()[0]
    assert win.can_undo_change(entry)
    completed = []
    win.undo_change(entry, lambda ok, note: completed.append((ok, note)))
    wait(lambda: completed and settled(), "undo")
    assert completed[0][0] and not win.can_undo_change(entry)
    assert devices["cpu"] == stock and devices["gpu"]["pl"] == 220
    assert win._gamma_applied_values == manual and monitor.level == 37
    win.config["settings"]["auto_profiles"] = [{"exe": "play.exe", "preset_id": "game", "hz": 144}]
    win.config["presets"][2]["ddc"] = 82
    win._fg_pid = 1
    win._auto_profile_tick()
    wait(settled, "game")
    assert win._gamma_applied_values[:2] == (1.35, 1.05) and monitor.level == 82 and frequency[0] == 144
    assert frames[-1] == win.gamma_controller.build_ramp(1.35, 1.05, win._gamma_applied_values[2],
                                                        win._gamma_applied_values[3], win._gamma_applied_values[4] / 400)
    h._on_tick()
    assert "1.35" in h._tiles["w.gamma"].value.text() and "82" in h._tiles["w.gamma"].line.text()
    assert "144" in h._tiles["w.gamma"].line.text() and win.hz_combo.currentData() == 144, tile.line.text()
    win._fg_pid = 3
    win._auto_profile_tick()
    wait(settled, "return")
    assert win._gamma_applied_values == manual and frames[-1] == start_ramp
    assert monitor.level == 37 and frequency[0] == 60 and win.config["settings"]["current"] == current
    h._on_tick()
    assert "60" in h._tiles["w.gamma"].line.text() and win.hz_combo.currentData() == 60, tile.line.text()
    print("GAME 117/104/37/60 -> 135/105/82/144 -> 117/104/37/60", flush=True)
    win.brightness_slider.setValue(113)
    wait(settled, "manual")
    entry = gd_journal.recent()[0]
    assert entry["kind"] == "gamma" and win.can_undo_change(entry), entry
    completed.clear()
    win.undo_change(entry, lambda ok, note: completed.append((ok, note)))
    wait(lambda: completed and settled(), "undo manual")
    assert completed[0][0] and win._gamma_applied_values == manual
    assert win.config["settings"]["current"] == current
    from gd_journal_ui import JournalDialog
    win.ddc_slider.setValue(41)
    wait(settled, "manual ddc")
    assert monitor.level == 41
    dialog = JournalDialog(win)
    dialog.show()
    dialog.list.setCurrentRow(0)
    assert dialog.btn_undo.isEnabled() and gd_journal.recent()[0]["kind"] == "ddc"
    dialog.btn_undo.click()
    wait(lambda: settled() and not dialog._undo_busy, "undo ddc")
    assert monitor.level == 37 and win.ddc_slider.value() == 37
    dialog.close()
    win.hz_combo.setCurrentIndex(win.hz_combo.findData(120))
    win.hz_apply_button.click()
    wait(settled, "manual hz")
    entry = gd_journal.recent()[0]
    assert entry["kind"] == "hz" and win.can_undo_change(entry) and frequency[0] == 120
    assert frames[-1] == start_ramp, "changing Hz alone dropped the manual color table"
    completed.clear()
    win.undo_change(entry, lambda ok, note: completed.append((ok, note)))
    wait(lambda: completed and settled(), "undo hz")
    assert completed[0][0] and frequency[0] == 60 and frames[-1] == start_ramp
    rule_log = []
    win._log_rule_result = lambda rule, note: rule_log.append(note)
    rule = {"name": "Цвет", "action": {"kind": "gamma_preset", "preset_id": "night"}}
    assert win._run_rule_action(rule) is None and not rule_log
    wait(lambda: settled() and rule_log, "gamma rule")
    assert "Warm Night" in rule_log[0] and win._gamma_applied_values[0] == .75
    assert "Цвет" in gd_journal.recent()[0]["source"]
    assert win.config["settings"]["current"] == current
    assert not errors, errors
    h._tiles["w.gamma"]._pick("game")
    wait(settled, "tile preset")
    assert gd_journal.recent()[0]["source"] == main.i18n.t("Главный экран")
    win.hotkey_manager.presetRequested.emit(1)
    wait(settled, "preset by hotkey")
    assert gd_journal.recent()[0]["source"] == main.i18n.t("горячая клавиша")
    assert win._gamma_applied_values[0] == .75
    print("MODE WINDOW OK", len(commands), "virtual client requests", flush=True)


win = main.MainWindow()
try:
    win.show()
    exercise()
finally:
    win.is_quitting = True
    for timer in win.findChildren(QTimer):
        timer.stop()
    win.tray.hide()
    gd_bg.begin_shutdown()
    gd_metrics.stop(timeout=5)
    assert gd_bg.wait_all(10000)
    app.processEvents()
    win.hide()
