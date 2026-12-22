"""Владелец временных настроек окна. Граница Qt: снимок → один воркер → синхронизация."""
from __future__ import annotations

from dataclasses import dataclass, field
from math import ceil
from time import monotonic

from PyQt5.QtCore import QTimer

import gd_bg
import gd_changes as changes
import gd_devices
import gd_i18n as i18n
import gd_journal
import gd_modes
import gd_presets

PREVIEW_SECONDS = 15


@dataclass
class Layer:
    uid: str = "normal"
    before: dict = field(default_factory=dict)
    after: dict = field(default_factory=dict)
    exe: str = ""
    source: str = ""   # кто включил режим: «Автопрофиль: cs2.exe», «Главный экран»…

    def forget(self, keys):
        for key in keys:
            self.before.pop(key, None)
            self.after.pop(key, None)
        if not self.before:
            self.uid = "normal"
            self.source = ""


@dataclass
class Trial:
    layer: Layer
    result: changes.Result
    title: str
    source: str
    deadline: float


class Session:
    """Автоматический режим накладывается на ручной, проба — поверх текущего."""

    def __init__(self, host):
        self.host = host
        self.history = changes.History()
        self.manual = Layer()
        self.auto = Layer()
        self.preview: Trial | None = None
        self._previous_mode = None
        self._pending_focus = False
        self._pending_exit = False
        self._working = False
        self.note = ""
        self._announce_note = False
        self.timer = QTimer(host)
        self.timer.setInterval(200)
        self.timer.timeout.connect(self.tick)
        self._lock(False)

    @property
    def uid(self):
        return self.auto.uid if self.auto.exe else self.manual.uid

    def active_source(self) -> str:
        """Кто включил текущий (или предпросматриваемый) режим."""
        if self.preview:
            return self.preview.source
        layer = self.auto if self.auto.exe else self.manual
        return layer.source

    @property
    def seconds(self):
        return max(0, ceil(self.preview.deadline - monotonic())) if self.preview else 0

    def _lock(self, value):
        h = self.host
        h._change_locked = h._power_page._change_locked = h._gpu_page._change_locked = value
        h.tabs.setEnabled(not value)

    def busy(self):
        from gd_gpu_ui import mutation_busy
        h = self.host
        return (h.is_quitting or h._change_locked or getattr(h, "_reset_running", False)
                or getattr(h, "_perf_busy", False) or h._power_page._mutation_busy() or mutation_busy(h._gpu_page)
                or getattr(h, "_gamma_busy", False) or getattr(h, "_gamma_pending", None) is not None
                or getattr(h, "_hz_busy", False) or getattr(h, "_ddc_busy", False) or h._ddc_timer.isActive()
                or gd_bg.is_running(getattr(h, "_quiet_cpu_worker", None)) or h.gamma_animation_timer.isActive())

    def ports(self, *, background=False, persist=False):
        h = self.host
        values = h._gamma_applied_values
        if h._gamma_bypassed:
            values = (*h.values_from_ui(), h.shadow_strength())
        presets = h.config["presets"]
        index = h.current_preset_index
        uid = presets[index].get("id") if 0 <= index < len(presets) else None
        return changes.Devices(cpu=h._power_page.client, gpu=h._gpu_page.client, monitor=h._ddc_monitor,
                               gamma=h.gamma_controller, values=values, bypass=h._gamma_bypassed, preset=uid,
                               gpu_profile=h._gpu_page.current_profile(),
                               background=background, keep=h._gpu_page.keep_on_exit(), persist=persist)

    def sync(self, actual):
        h = self.host
        if "gamma" in actual:
            color = actual["gamma"]
            h._stable_color = color
            h._cancel_cat_vision()
            h._gamma_bypassed = color.bypass
            h._gamma_applied_ok = color.bypass or color.values is not None
            h._gamma_applied_values = None if color.bypass else color.values
            h.bypass_button.setChecked(color.bypass)
            if color.values:
                h.set_ui_values(*color.values[:4], shadow=color.values[4], apply_now=False, save=False)
            presets = h.config["presets"]
            idx = gd_presets.resolve(presets, {"preset_id": color.preset})
            if idx < 0 or gd_modes.color_tuple(presets[idx]) != color.values:
                idx = next((i for i, p in enumerate(presets) if gd_modes.color_tuple(p) == color.values), -1)
            h.current_preset_index = idx
            was = h.preset_combo.blockSignals(True)
            h.preset_combo.setCurrentIndex(idx)
            h.preset_combo.blockSignals(was)
        if "ddc" in actual:
            light = actual["ddc"]
            if light.monitor is h._ddc_monitor:
                h._ddc_level_read((light.monitor, light.level))
        if "hz" in actual:
            h._hz_current = actual["hz"]
            h._start_hz_probe()
        if "gpu" in actual:
            h._gpu_page.show_applied(actual["gpu"])
        self._publish(actual)

    def _publish(self, actual):
        import gd_metrics

        h = self.host
        if "cpu" in actual:
            h._power_page._refresh_done({"ok": True, "data": actual["cpu"]})
            h._update_mode_chip()
            gd_metrics.refresh_now("cpu")
        if "gpu" in actual:
            h._gpu_page._state = actual["gpu"]
            gd_metrics.publish_gpu(actual["gpu"])
            h._refresh_gpu_badge()
        home = getattr(h, "_home_page", None)
        if home is not None:
            home.refresh_applied(actual, h._gpu_page.current_profile())

    def notify(self, note=None, ok=True):
        h = self.host
        if note is not None:
            self.note = note
            h.set_status(note, ok=ok)
            if self._announce_note:
                self._announce_note = False
                try:
                    import gd_toast

                    gd_toast.show_toast(note, "ok" if ok else "warn")
                except Exception:  # noqa: BLE001 — тост не должен ронять смену режима
                    pass
        panel = getattr(getattr(h, "_home_page", None), "modes", None)
        if panel is not None:
            panel.refresh()
        bar = getattr(h, "trial_bar", None)
        if bar is not None:
            bar.refresh()

    def _run(self, job, receive):
        self._working = True
        self._lock(True)

        def done(result):
            self._working = False
            try:
                if not isinstance(result, changes.Result):
                    result = changes.Result(False, str(result))
                receive(result)
            finally:
                if not self._working and not self.preview:
                    self._lock(False)
                    self.notify()
                    if self._pending_exit:
                        self._pending_exit = False
                        self.host.quit_app()
                    elif self._pending_focus:
                        self._pending_focus = False
                        self.host._auto_profile_tick()

        if gd_bg.submit(job, done, parent=self.host) is None and self._working:
            done(changes.Result(False, i18n.t("Операция не начата: занято или нет данных.")))
            return False
        return True

    def _problem(self, result, title=None):
        if "gamma" in result.conflicts:
            self.host._gamma_applied_ok = False  # сторож не должен перезаписать чужую LUT
        note = changes.outcome(result, title) if title else (result.note or i18n.t("Не подтверждено"))
        self.notify(note, False)

    def record(self, kind, before, after, target, source, *, reversible=True, owned=False, why=""):
        if not owned:
            self.manual.forget(after)
            self.auto.forget(after)
        entry = gd_journal.record(kind, target, changes.summary(before), changes.summary(after),
                                  source=source, why=why, reversible=reversible)
        self.history.add(entry, before, after)
        return entry

    def rule_gamma(self, rule, index):
        h = self.host
        if self.busy():
            raise ValueError(i18n.t("занято: операция уже выполняется"))
        preset = h.config["presets"][index]
        name = rule.get("name") or i18n.t("правило")
        source = i18n.t("Правило: {v0}", v0=name)
        targets = {"gamma": gd_modes.color_tuple(preset)}
        if preset.get("ddc", -1) >= 0:
            targets["ddc"] = preset["ddc"]
        port = self.ports(background=True)

        def done(result):
            self.sync(result.after)
            if result.ok:
                message = i18n.t("«{v0}»: пресет гаммы «{v1}» включён", v0=name, v1=preset["name"])
                self.record("color", result.before, result.after, preset["name"], source)
                self.notify(message + " · " + i18n.t("включил: {v0}", v0=source))
            else:
                message = i18n.t("«{v0}»: ошибка — {v1}", v0=name, v1=result.note)
                h._report_failure(i18n.t("Правило «{v0}»: действие не выполнено.", v0=name), message)
            h._log_rule_result(rule, message)

        self._run(lambda: changes.change(port, targets), done)

    def record_device(self, key, before, after, target, source, *, restore=False):
        kind = "restore" if restore else ("cpu_profile" if key == "cpu" else "gpu_pl")
        safe = (not restore and gd_devices.reversible(key, before) and gd_devices.reversible(key, after))
        self.record(kind, {key: before}, {key: after}, target, source, reversible=safe)
        self._publish({key: after})
        self.notify()

    def can_undo(self, entry):
        return bool(self.history.lookup(entry) and not self.busy())

    def undo(self, entry, finished):
        if not self.can_undo(entry):
            finished(False, i18n.t("Отмена недоступна."))
            return
        before, after = self.history.lookup(entry)
        self.history.invalidate(before)
        mode = self._previous_mode
        port = self.ports(persist=entry.get("kind") == "hz")

        def done(result):
            self.sync(result.after)
            if mode and mode[0] == entry["id"] and result.ok:
                self.manual = mode[1]
                self._previous_mode = None
            else:
                self.manual.forget(before)
                self.auto.forget(before)
            if "gamma" in result.after and entry.get("kind") == "gamma":
                from gd_gamma_ui import as_settings
                values = result.after["gamma"].values
                if values and not result.after["gamma"].bypass:
                    self.host.config["settings"]["current"] = as_settings(values)
                    self.host._save_config()
            if "gpu" in result.after and entry.get("kind") == "gpu_pl":
                self.host._gpu_page._remember_plan(result.after["gpu"]["pl"])
            note = i18n.t("Изменение отменено.") if result.ok else result.note
            self.record("restore", result.before, result.after, entry["target"], i18n.t("Журнал изменений"),
                        reversible=False, owned=True, why=note)
            if not result.ok:
                self._problem(result)
            else:
                self.notify(note)
            finished(result.ok, note)

        self._run(lambda: changes.restore(port, before, after), done)

    def mode(self, uid, *, preview=False, exe="", draft=None, origin=None, announce=False):
        self._announce_note = bool(announce)
        if self.busy():
            self.notify(i18n.t("занято: операция уже выполняется"), False)
            return False
        if not exe and self.auto.exe:
            self._announce_note = False
            return self._release(self.auto, after=lambda: self.mode(
                uid, preview=preview, draft=draft, origin=origin, announce=announce))
        previous = self.auto if exe else self.manual
        if uid == "normal" and draft is None:
            if not previous.before:
                self.notify(i18n.t("Нет временных изменений."))
                return False
            return self._release(previous)
        h = self.host
        if h._auto_prev_index is not None or h._auto_prev_hz is not None:
            self.notify(i18n.t("Сначала выйдите из автопрофиля экрана."), False)
            return False
        try:
            targets = gd_modes.targets(h.config, uid, draft)
        except ValueError as exc:
            self.notify(str(exc), False)
            return False
        title = draft["name"] if draft else gd_modes.labels(h.config)[uid]
        source = origin or (i18n.t("Автопрофиль: {v0}", v0=exe) if exe else i18n.t("Главный экран"))
        optional = set()
        if not draft and uid in gd_modes.BUILTINS:
            optional = (set(targets) & {"ddc", "gpu", "hz", "cpu"}) - previous.before.keys()
        port = self.ports(background=bool(exe))
        # Не унаследовать параметры, которых в новом режиме нет.
        requests = {**previous.before, **targets}
        self._announce_note = False
        self.notify(i18n.t("Переключаю профили…"))
        self._announce_note = bool(announce)

        def done(result):
            self.sync(result.after)
            if not result.ok:
                self._problem(result, title)
                if result.after:
                    self._retain(result, previous)
                return
            keys = result.after.keys() & targets.keys()
            base = {key: previous.before.get(key, result.before[key]) for key in keys}
            active = Layer(uid, base, {key: result.after[key] for key in keys}, exe, source)
            trial = Trial(active, result, title, source, monotonic() + PREVIEW_SECONDS)
            summary = changes.outcome(result, title, preview=preview)
            hint = i18n.t("Чтобы сохранить изменения до выхода, нажмите «Оставить».")
            if preview:
                self.preview = trial
                self.timer.start()
                self.notify(self._with_source(summary, source) + " · " + hint, ok=False)
                if self._pending_exit:
                    self.cancel()
            else:
                self._commit(trial, summary)

        return self._run(lambda: changes.change(port, requests, optional=optional, expected=previous.after), done)

    def _retain(self, result, layer):
        # Если компенсирующая запись не прошла, оставить пользователю повторный возврат.
        for key, value in result.after.items():
            layer.before.setdefault(key, result.before[key])
            layer.after[key] = value

    @staticmethod
    def _with_source(note: str, source: str) -> str:
        if not source:
            return note
        return f"{note} · {i18n.t('включил: {v0}', v0=source)}"

    def _commit(self, trial, summary: str | None = None):
        layer, result = trial.layer, trial.result
        previous = self.manual
        if layer.exe:
            self.auto = layer
        else:
            self.manual = layer
        note = self._with_source(summary or changes.outcome(result, trial.title), trial.source)
        entry = self.record("mode", result.before, result.after, trial.title, trial.source,
                            owned=True, reversible=not layer.exe, why=note)
        if not layer.exe:
            self._previous_mode = entry["id"], previous
        self.notify(note, ok=not result.skipped)

    def _release(self, layer, *, after=None):
        port = self.ports(background=bool(layer.exe))
        source = i18n.t("Автопрофиль: {v0}", v0=layer.exe) if layer.exe else i18n.t("Главный экран")

        def done(result):
            self.sync(result.after)
            self.history.invalidate(layer.before)
            layer.forget(result.after.keys() | result.conflicts)
            if not layer.before:
                layer.exe = ""
                layer.source = ""
            note = i18n.t("Исходные значения возвращены.") if result.ok else result.note
            self.record("restore", result.before, result.after, i18n.t("Вернуть как было"), source,
                        reversible=False, owned=True, why=note)
            if result.ok:
                self.notify(note)
                if after is not None:
                    self._lock(False)
                    after()
            else:
                self._problem(result)

        if not layer.before:
            layer.exe = ""
            layer.source = ""
            if after is not None:
                after()
            return True
        return self._run(lambda: changes.restore(port, layer.before, layer.after), done)

    def focus(self, exe):
        uid = gd_modes.for_app(self.host.config, exe)
        if not uid and not self.auto.exe:
            return False
        if self.busy():
            if self.host._change_locked:
                self._pending_focus = True
            elif not self.host.is_quitting:
                QTimer.singleShot(200, self.host._auto_profile_tick)
            return True
        if self.auto.exe == exe.casefold() and self.auto.uid == uid:
            return True
        if self.auto.exe:
            # Новая привязка может оказаться недоступной. Сначала отпускаем
            # старое приложение, затем заново проверяем, где теперь фокус.
            return self._release(self.auto, after=self.host._auto_profile_tick)
        self.mode(uid, exe=exe.casefold())
        return True

    def tick(self):
        if not self.preview:
            return
        if not self.seconds:
            self.cancel()
        else:
            self.notify()

    def confirm(self):
        if not self.preview:
            return
        if not self.seconds:
            self.cancel()
            return
        trial, self.preview = self.preview, None
        self.timer.stop()
        self._commit(trial)
        self._lock(False)
        self.notify()
        if self._pending_focus:
            self._pending_focus = False
            self.host._auto_profile_tick()

    def cancel(self):
        if not self.preview:
            return
        trial, self.preview = self.preview, None
        self.timer.stop()
        port = self.ports(background=True)
        before, applied = trial.result.before, trial.result.after

        def done(result):
            self.sync(result.after)
            if not result.ok:
                self._problem(result)
                for key in applied.keys() - result.after.keys() - result.conflicts:
                    self.manual.before.setdefault(key, before[key])
                    self.manual.after[key] = applied[key]
                self.manual.forget(result.conflicts)
                self.history.invalidate(before)
            else:
                self.notify(i18n.t("Предпросмотр отменён."))

        self._run(lambda: changes.restore(port, before, applied), done)

    def before_reset(self, callback):
        if self.host._change_locked:
            note = i18n.t("занято: операция уже выполняется")
            self.notify(note, False)
            if callback:
                callback({"done": [], "errors": [note]})
            return True
        self.history.invalidate(changes.ORDER)
        for layer in (self.auto, self.manual):
            if layer.before:
                return self._release(layer, after=lambda: self.host.reset_everything(on_done=callback))
        return False

    def defer_focus(self):
        if self.host._change_locked:
            self._pending_focus = True
            return True
        return False

    def owns(self, key):
        return key in self.manual.after or key in self.auto.after

    def defer_exit(self):
        if not self.host._change_locked:
            return False
        self._pending_exit = True
        if self.preview:
            self.cancel()
        return True

    def restore_on_exit(self, port=None):
        errors = []
        if port is None:
            port = self.ports(background=True)
        layers = [self.auto, self.manual]
        if self.preview:
            layers.insert(0, self.preview.result)
        for layer in layers:
            if layer.before:
                result = changes.restore(port, layer.before, layer.after)
                if not result.ok:
                    errors.append(result.note)
        return errors
