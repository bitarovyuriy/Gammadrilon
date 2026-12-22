"""Отслеживание фокуса, снимок до входа в игру, частота и возврат при выходе."""
from __future__ import annotations

from typing import TYPE_CHECKING

import os
from dataclasses import dataclass

from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import QInputDialog

import gd_bg
import gd_changes
import gd_hz
import gd_pause
import gd_i18n as i18n
import gd_modes
import gd_presets
import gd_rollback
import gd_winwatch
from gd_gamma import safe_int
from gd_gamma_ui import gamma_action, set_backlight

if TYPE_CHECKING:
    from main import MainWindow

GAMMA_EVENT_DELAY_MS = 500


@dataclass(frozen=True)
class DisplaySnapshot:
    values: tuple
    preset_id: str | None
    bypass: bool
    monitor: object | None
    level: int | None

    @classmethod
    def capture(cls, host):
        if not hasattr(host, "values_from_ui"):
            return None
        values = getattr(host, "_gamma_applied_values", None)
        if not values:
            values = (*host.values_from_ui(), host.shadow_strength())
        presets = host.config.get("presets", [])
        idx = host.current_preset_index
        uid = presets[idx].get("id") if 0 <= idx < len(presets) else None
        monitor = getattr(host, "_ddc_monitor", None)
        level = getattr(host, "_ddc_last_ok", None) if monitor is not None else None
        return cls(values, uid, getattr(host, "_gamma_bypassed", False), monitor, level)

    def restore(self, host):
        host.gamma_animation_timer.stop()
        host.animation_data = None
        idx = gd_presets.resolve(host.config["presets"], {"preset_id": self.preset_id})
        host.current_preset_index = idx
        host.preset_combo.blockSignals(True)
        host.preset_combo.setCurrentIndex(idx)
        host.preset_combo.blockSignals(False)
        host.set_ui_values(*self.values[:4], shadow=self.values[4], save=False, apply_now=not self.bypass)
        if self.bypass:
            host.bypass_gamma()
        if self.level is not None and self.monitor is host._ddc_monitor:
            set_backlight(host, self.level, i18n.t("Возврат автопрофиля"), auto=True)


def _switch_rate(hertz: int, *, persist: bool = False, gamma=None) -> tuple[bool, str]:
    """Временный режим не пишет в реестр. Для отката мало ответа драйвера."""
    # При завершении сеанса нет фоновой обёртки. Защита LUT нужна и там:
    # иначе restore_on_exit примет сброс цвета драйвером за правку извне.
    with gd_changes.keep_color(gamma):
        ok, message = gd_hz.set_refresh(None, hertz, persist=persist)
        if ok and gd_hz.refresh_rate() != hertz:
            return False, i18n.t("Повторное чтение не подтвердило изменение {v0}.",
                                 v0=i18n.t("{v0} Гц", v0=hertz))
    return ok, message


def _restore_display(host):
    if host._auto_prev_index is None or host.is_quitting:
        return
    previous, host._auto_prev_index = host._auto_prev_index, None
    snapshot, host._auto_display = getattr(host, "_auto_display", None), None
    if snapshot is not None:
        gamma_action(host, i18n.t("Возврат автопрофиля"), snapshot.restore, host, automatic=True)
    elif 0 <= previous < len(host.config["presets"]):
        host.apply_preset_by_index(previous, auto=True)


def _profile_rate(host, switch, done):
    host._start_hz_operation()
    gd_bg.submit(switch, done, parent=host)


class AutoProfiles:
    def _start_foreground_watch(self: MainWindow):
        """Подписка на смену активного окна: гамму возвращаем сразу, без тика.

        Хук ставится из GUI-потока — WinAPI доставляет события в его очередь.
        Ошибка подписки не повод падать: таймер-сторож продолжает работать.
        """
        if self._fg_watcher is not None:
            return
        watcher = gd_winwatch.ForegroundWatcher(self._on_foreground_changed)
        self._fg_watcher = watcher if watcher.start() else None

    # -- автопрофили: список на экране ---------------------------------------
    def refresh_auto_list(self: MainWindow):
        if not hasattr(self, "auto_list"):
            return
        self.auto_list.clear()
        presets = self.config.get("presets") or []
        for rule in self._auto_profiles():
            index = gd_presets.resolve(presets, rule)
            name = presets[index].get("name", "Unnamed") if 0 <= index < len(presets) else "—"
            hertz = safe_int(rule.get("hz"), 0)
            suffix = ", " + i18n.t("{v0} Гц", v0=hertz) if hertz else ""
            self.auto_list.addItem(f"{rule.get('exe', '?')} → {name}{suffix}")

    def _running_exe_choices(self: MainWindow) -> list[str]:
        """Запущенные процессы для подсказки: имя игры проще выбрать, чем вспомнить."""
        names: set[str] = set()
        try:
            import psutil

            for proc in psutil.process_iter(["name"]):
                name = (proc.info.get("name") or "").strip()
                if not name or name.lower() in {"system", "registry", "memcompression",
                                                "system idle process"}:
                    continue
                if name.lower().startswith("gammadrilon"):
                    continue
                names.add(name)
        except Exception:  # noqa: BLE001 — подсказка не обязана работать
            pass
        return sorted(names, key=str.lower)

    def add_auto_profile(self: MainWindow):
        presets = self.config.get("presets") or []
        if not presets:
            self.set_status(i18n.t("сначала сохраните пресет"), ok=False)
            return

        exe, ok = QInputDialog.getItem(
            self, i18n.t("Автопрофиль по игре"), i18n.t("Процесс игры:"),
            self._running_exe_choices(), 0, True)

        if not ok:
            return

        exe = (exe or "").strip().rsplit("\\", 1)[-1]
        if not exe:
            return
        if "." not in exe:
            exe += ".exe"

        labels = [f"{i + 1}. {preset['name']}" for i, preset in enumerate(presets)]
        label, ok = QInputDialog.getItem(
            self, i18n.t("Автопрофиль по игре"), i18n.t("Пресет:"), labels, 0, False)

        if not ok:
            return

        index = labels.index(label)

        rates = [i18n.t("не менять")] + [i18n.t("{v0} Гц", v0=value) for value in gd_hz.supported_rates()]
        hz_label, ok = QInputDialog.getItem(
            self, i18n.t("Автопрофиль по игре"), i18n.t("Частота в игре:"),
            rates, 0, False)

        if not ok:
            return

        hertz = 0 if hz_label == rates[0] else int(hz_label.split()[0])

        rules = self._auto_profiles()
        for rule in rules:
            if str(rule.get("exe", "")).lower() == exe.lower():
                rule.pop("preset", None)
                rule["preset_id"] = presets[index]["id"]
                rule["hz"] = hertz
                break
        else:
            rules.append({"exe": exe.lower(), "preset_id": presets[index]["id"], "hz": hertz})

        self.config.setdefault("settings", {})["auto_profiles"] = rules
        self._save_config()
        self.refresh_auto_list()
        self.set_status(i18n.t("автопрофиль: {v0} → {v1}", v0=exe, v1=label))

    def remove_auto_profile(self: MainWindow):
        row = self.auto_list.currentRow()
        rules = self._auto_profiles()
        if row < 0 or row >= len(rules):
            return
        removed = rules.pop(row)
        self.config.setdefault("settings", {})["auto_profiles"] = rules
        self._save_config()
        self.refresh_auto_list()
        self.set_status(i18n.t("автопрофиль убран: {v0}", v0=removed.get("exe", "")))

    def set_auto_profiles_on(self: MainWindow, on: bool):
        self.config.setdefault("settings", {})["auto_profiles_on"] = bool(on)
        self._save_config()
        self._auto_profile_tick()

    # -- частота обновления ---------------------------------------------------
    def _start_hz_probe(self: MainWindow):
        if self.is_quitting or self._hz_busy:
            return
        if getattr(self, "_hz_loading", False):
            self._hz_probe_pending = True
            return
        self._hz_probe_pending = False
        self._hz_loading = True
        gd_bg.submit(self._hz_probe, self._hz_probe_done, parent=self)

    def _hz_probe(self: MainWindow):
        return (gd_hz.current_mode_summary(), gd_hz.refresh_rate(),
                gd_hz.supported_rates())

    def _hz_probe_done(self: MainWindow, result):
        self._hz_loading = False
        if self.is_quitting or self._hz_busy:
            return  # _finish_hz_operation запросит свежий снимок
        if getattr(self, "_hz_probe_pending", False):
            self._start_hz_probe()
            return
        self.hz_combo.clear()
        if isinstance(result, Exception) or not result or not result[1]:
            self._hz_current = None
            self.hz_hint.setText(i18n.t("частоту прочитать не удалось"))
        else:
            summary, rate, rates = result
            self._hz_current = rate
            self.hz_hint.setText(summary)
            for value in rates:
                self.hz_combo.addItem(i18n.t("{v0} Гц", v0=value), value)
            self.hz_combo.setCurrentIndex(rates.index(rate) if rate in rates else -1)
        panel = getattr(getattr(self, "_home_page", None), "modes", None)
        if panel is not None:
            panel.editor.rates(panel.editor.hz.currentData())

    def apply_refresh_rate(self: MainWindow):
        value = self.hz_combo.currentData()
        if value is None or self._hz_busy or self.is_quitting or getattr(self, "_change_locked", False):
            return
        if self._auto_prev_hz is not None:
            self.set_status(i18n.t("Сначала выйдите из автопрофиля экрана."), ok=False)
            return
        if self.changes.busy():
            self.set_status(i18n.t("занято: операция уже выполняется"), ok=False)
            return
        self._start_hz_operation()
        devices = gd_changes.Devices(gamma=self.gamma_controller, persist=True)
        gd_bg.submit(lambda: gd_changes.change(devices, {"hz": int(value)}), self._hz_applied, parent=self)

    def _hz_applied(self: MainWindow, result):
        if not isinstance(result, gd_changes.Result) or not result.ok:
            reason = result.note if isinstance(result, gd_changes.Result) else str(result)
            self.set_status(i18n.t("частота: {v0}", v0=reason), ok=False)
        else:
            self.changes.sync(result.after)
            self.changes.record("hz", result.before, result.after, i18n.t("Частота экрана"), "UI")
            self.set_status(i18n.t("{v0} Гц", v0=result.after["hz"]))
        self._finish_hz_operation()

    # -- откат временных изменений -------------------------------------------
    def _restore_before_shutdown(self: MainWindow):
        """Вернуть частоту автопрофиля при выходе или завершении сеанса."""
        data = gd_rollback.load()
        if data and data.get("pid") != os.getpid() and gd_rollback.owner_alive(data):
            return True, ""
        gamma = getattr(self, "gamma_controller", None)
        if not gd_rollback.saved_hz(data) and self._auto_prev_hz is not None:
            return _switch_rate(self._auto_prev_hz, gamma=gamma)
        return self._restore_saved_hz(data, gamma=gamma)

    @staticmethod
    def _restore_saved_hz(data, *, gamma=None):
        hertz = gd_rollback.saved_hz(data)
        if not hertz:
            return True, ""
        # Старые версии записывали частоту игры и в реестр: их снимки
        # требуют постоянного возврата. Новые меняют только живой режим.
        saved = data["hz"]
        temporary = isinstance(saved, dict) and saved.get("temporary") is True
        ok, message = _switch_rate(hertz, persist=not temporary, gamma=gamma)
        if ok and not gd_rollback.discard_hz(data):
            return False, i18n.t("не удалось убрать файл состояния {v0}",
                                 v0=gd_rollback.state_path())
        return ok, message

    def _rollback_after_crash(self: MainWindow):
        """Прошлый запуск не успел вернуть изменения — доделываем сейчас."""
        data = gd_rollback.orphaned()
        if self.is_quitting or not gd_rollback.saved_hz(data):
            return
        # Первый set_ui_values уже отправил LUT в воркер. Дождаться его,
        # затем проверить осиротевший снимок заново, прежде чем менять Гц.
        if self._hz_busy or getattr(self, "_gamma_busy", False) or getattr(self, "_change_locked", False):
            QTimer.singleShot(100, self._rollback_after_crash)
            return
        gamma = getattr(self, "gamma_controller", None)
        _profile_rate(self, lambda: self._restore_saved_hz(data, gamma=gamma), self._rollback_done)

    def _rollback_done(self: MainWindow, result):
        self._finish_hz_operation()
        if isinstance(result, Exception):
            result = False, result
        ok, message = result
        if ok:
            self.set_status(i18n.t("после сбоя возвращена частота: {v0}", v0=message))
        else:
            self.set_status(i18n.t("частота: {v0}", v0=message), ok=False)

    def _stop_foreground_watch(self: MainWindow):
        if self._fg_watcher is not None:
            self._fg_watcher.stop()
            self._fg_watcher = None

    def _on_foreground_changed(self: MainWindow, _hwnd: int, pid: int):
        """Пришла смена окна: одна проверка на пачку событий Alt+Tab."""
        # Возврат в своё окно снимает автопрофиль, но не запускает привязку
        # к собственному exe (в том числе python.exe при запуске из исходников).
        self._fg_pid = 0 if pid == os.getpid() else int(pid or 0)
        if self._gamma_event_pending:
            return
        self._gamma_event_pending = True
        QTimer.singleShot(GAMMA_EVENT_DELAY_MS, self._gamma_event_check)

    def _gamma_event_check(self: MainWindow):
        self._gamma_event_pending = False
        self._auto_profile_tick()
        self.gamma_watch_tick()

    # -- автопрофили по игре -------------------------------------------------
    def _auto_profiles(self: MainWindow) -> list:
        value = self.config.get("settings", {}).get("auto_profiles")
        return [r for r in value if gd_presets.valid_auto(r)] if isinstance(value, list) else []

    def _auto_profile_tick(self: MainWindow):
        """Пресет по имени процесса в фокусе; на выходе — прежний.

        Работает только когда правило реально есть: иначе хук фокуса ничего
        не делает и не мешает сторожу гаммы.
        """
        if self.is_quitting or getattr(self, "_reset_running", False):
            return
        if gd_pause.paused(self.config):
            return
        if self._hz_busy:
            self._auto_hz_pending = True
            return
        enabled = self.config.get("settings", {}).get("auto_profiles_on", True)
        rules = self._auto_profiles() if enabled else []
        session = getattr(self, "changes", None)
        active = self._auto_prev_hz is not None or self._auto_prev_index is not None
        modes = self.config.get("settings", {}).get("mode_apps") if enabled else None
        if not (rules or active or modes or (session and session.auto.exe)):
            return
        if session and session.defer_focus():
            return
        if getattr(self, "_gamma_busy", False):
            QTimer.singleShot(100, self._auto_profile_tick)
            return

        pid = getattr(self, "_fg_pid", 0)
        exe = gd_winwatch.process_path(pid).rsplit("\\", 1)[-1].lower() if pid else ""
        presets = self.config.get("presets") or []
        wants_mode = session is not None and gd_modes.for_app(self.config, exe)
        if session and not active and session.focus(exe):
            return
        if wants_mode:
            # Сначала отпустить старый профиль экрана; режим имеет приоритет.
            rules = []
            QTimer.singleShot(200, self._auto_profile_tick)
        match = next((rule for rule in rules
                      if exe and str(rule.get("exe", "")).lower() == exe), None)

        index = gd_presets.resolve(presets, match) if match is not None else -1
        if match is not None and index >= 0:
            # Видимый номер может совпадать, хотя ползунки уже сдвинуты вручную.
            if index != self.current_preset_index or (self._auto_prev_index is None and hasattr(self, "values_from_ui")):
                if self._auto_prev_index is None:
                    self._auto_prev_index = self.current_preset_index
                    self._auto_display = DisplaySnapshot.capture(self)
                gamma_action(self, i18n.t("Автопрофиль: {v0}", v0=exe), self.apply_preset_by_index,
                             index, auto=True, automatic=True)

            hertz = safe_int(match.get("hz"), 0)
            if hertz <= 0 and self._auto_prev_hz is not None:
                _profile_rate(self, self._restore_before_shutdown, self._auto_hz_restored)
                return
            now_hz = gd_hz.refresh_rate() if hertz > 0 else None
            if hertz > 0 and now_hz and hertz != now_hz:
                if self._auto_prev_hz is None:
                    # Незавершённое восстановление предыдущего запуска имеет приоритет.
                    if gd_rollback.saved_hz(gd_rollback.load()):
                        return
                    if not gd_rollback.merge("hz", {"hz": now_hz, "temporary": True}):
                        return
                    self._auto_prev_hz = now_hz
                gamma = getattr(self, "gamma_controller", None)
                _profile_rate(self, lambda: _switch_rate(hertz, gamma=gamma), self._auto_hz_applied)
            return

        if self._auto_prev_hz is not None:
            _profile_rate(self, self._restore_before_shutdown,
                          lambda result: self._auto_hz_restored(result, leaving=True))
            return
        _restore_display(self)

    def _auto_hz_applied(self: MainWindow, result):
        ok, message = (False, result) if isinstance(result, Exception) else result
        if not ok and not self.is_quitting:
            self.set_status(i18n.t("частота: {v0}", v0=message), ok=False)
        self._finish_hz_operation()

    def _auto_hz_restored(self: MainWindow, result, *, leaving=False):
        ok, message = (False, result) if isinstance(result, Exception) else result
        if ok:
            self._auto_prev_hz = None
        if leaving:
            _restore_display(self)
        if not ok and not self.is_quitting:
            self.set_status(i18n.t("частота: {v0}", v0=message), ok=False)
        self._finish_hz_operation()

    def _start_hz_operation(self: MainWindow):
        self._hz_busy = True
        self.hz_apply_button.setEnabled(False)

    def _finish_hz_operation(self: MainWindow):
        self._hz_busy = False
        self.hz_apply_button.setEnabled(True)
        if self.is_quitting:
            return
        if getattr(self, "_gamma_pending", None) is not None:
            self._submit_gamma()
        self._start_hz_probe()
        if self._auto_hz_pending:
            self._auto_hz_pending = False
            self._auto_profile_tick()
