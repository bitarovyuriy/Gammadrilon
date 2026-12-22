"""Пресеты, подтверждённое состояние и очередь записи экрана (владелец — MainWindow)."""
from __future__ import annotations

from typing import TYPE_CHECKING

from dataclasses import dataclass
import time
from typing import Callable

from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import QInputDialog

import gd_bg
import gd_changes
import gd_ddc
import gd_dialog
import gd_display
import gd_i18n as i18n
import gd_presets
from gd_gamma import clamp, safe_int

if TYPE_CHECKING:
    from main import MainWindow

GAMMA_WATCH_TOLERANCE = 2000
#: повторное расхождение раньше этого окна — уже не «система сбросила»,
#: а другая программа: один раз вернули, дальше не воюем
GAMMA_WATCH_CONFLICT_SECONDS = 60.0


@dataclass(frozen=True)
class GammaRequest:
    # None означает возврат LUT. У каждого запроса свой callback (даже при равных параметрах).
    values: tuple | None
    save: bool = False
    finished: Callable | None = None
    source: str = "UI"
    auto: bool = False
    intermediate: bool = False


def queue_gamma(host, request: GammaRequest):
    previous = getattr(host, "_gamma_pending", None)
    host._gamma_pending = request
    if previous is not None and previous.finished is not None:
        previous.finished(False)
    host._submit_gamma()


def as_settings(values):
    b, c, g, t, strength = values
    return {"brightness": round(b, 4), "contrast": round(c, 4), "gamma": round(g, 4),
            "temperature": int(t), "shadow": int(strength)}


def gamma_action(host, source, action, *args, automatic=False, **kwargs):
    """Зафиксировать инициатора в очереди/анимации и не передать его следующему клику."""
    previous = getattr(host, "_gamma_origin", ("UI", False))
    host._gamma_origin = source, automatic
    try:
        return action(*args, **kwargs)
    finally:
        host._gamma_origin = previous


def set_backlight(host, value, source="UI", *, auto=False):
    host._ddc_origin = source, auto
    value = int(clamp(value, 0, 100))
    blocked = host.ddc_slider.blockSignals(True)
    host.ddc_slider.setValue(value)
    host.ddc_slider.blockSignals(blocked)
    host.set_value_text(host.ddc_value, value, "%")
    host._ddc_pending = value
    host._ddc_timer.start()


def usable_monitors(ddc) -> list:
    """Мониторы, которые реально умеют яркость по DDC/CI.

    Отдельной функцией: список нужен и выпадашке, и обработчику выбора, а
    проверять его в тесте без Qt проще, чем виджет.
    """
    monitors = getattr(ddc, "monitors", None) or []
    return [item for item in monitors if getattr(item, "supported", False)]


def monitor_title(monitor, index: int = 0) -> str:
    """Человеческое имя экрана для подсказки и выпадашки."""
    description = str(getattr(monitor, "description", "") or "").strip()
    if description:
        return description
    return i18n.t("Монитор {v0}", v0=int(index) + 1)


def monitor_hint_text(monitor, index: int = 0) -> str:
    """Подпись ползунка: какой именно экран он сейчас регулирует."""
    return i18n.t("Экран: {v0}", v0=monitor_title(monitor, index))


def ddc_key(monitor, usable) -> str:
    """Ключ настройки выбранного экрана (устройство, иначе описание)."""
    return gd_ddc.monitor_key(monitor, usable)


def ddc_select_index(usable, settings) -> int | None:
    """Индекс сохранённого экрана; ``None`` — он не найден среди подключённых.

    Сохранённый ключ модели важнее старого индекса: после переподключения
    порядок экранов меняется, и индекс указывал бы на чужой монитор. Если
    сохранённого ключа нет (старый конфиг), работает прежний индекс.
    """
    if not usable:
        return None
    saved_key = str((settings or {}).get("ddc_monitor_key") or "").strip().casefold()
    if saved_key:
        for index, monitor in enumerate(usable):
            if ddc_key(monitor, usable).casefold() == saved_key:
                return index
        return None
    if len(usable) == 1:
        return 0
    saved = safe_int((settings or {}).get("ddc_monitor"), 0)
    return saved if 0 <= saved < len(usable) else 0


def remember_gamma(host, request, result):
    """Одно действие на всю анимацию, без записей каждого промежуточного кадра."""
    if request.intermediate:
        return
    session = getattr(host, "changes", None)
    if session is None:
        return
    before = getattr(host, "_stable_color", None)
    ramps = result.get("ramps")
    if not ramps:
        host._stable_color = None
        session.history.invalidate({"gamma"})
        return
    values = request.values if request.values is not None else (*host.values_from_ui(), host.shadow_strength())
    after = gd_changes.Color(ramps, values, request.values is None)
    host._stable_color = after
    if before and before != after and not getattr(host, "_reset_running", False):
        session.record("gamma" if request.save else "color", {"gamma": before}, {"gamma": after},
                       i18n.t("Гамма"), request.source, reversible=not request.auto, owned=request.auto)
    session.notify()


def _ddc_write(monitor, level):
    ok = monitor.set_brightness(level)
    actual = monitor.brightness() if ok and hasattr(monitor, "brightness") else level
    confirmed = ok and type(actual) is int and abs(level - actual) <= 1
    return monitor, level, confirmed, actual


class GammaControls:
    def values_from_ui(self: MainWindow) -> tuple[float, float, float, int]:
        brightness = self.brightness_slider.value() / 100.0
        contrast = self.contrast_slider.value() / 100.0
        gamma = self.gamma_slider.value() / 100.0
        temperature = self.temperature_slider.value()

        return brightness, contrast, gamma, temperature

    def shadow_strength(self: MainWindow) -> int:
        """Сила Shadow Boost в процентах шкалы (0..100), не в единицах кривой."""
        slider = getattr(self, "shadow_slider", None)
        return int(slider.value()) if slider is not None else 0

    def shadow_from_ui(self: MainWindow) -> float:
        """Значение для кривой: 0..0.25."""
        return self.shadow_strength() / 100.0 * 0.25

    def set_ui_values(
        self: MainWindow,
        brightness: float,
        contrast: float,
        gamma: float,
        temperature: int,
        apply_now: bool = True,
        save: bool = True,
        shadow: int | None = None,
    ):
        brightness = clamp(brightness, 0.5, 2.0)
        contrast = clamp(contrast, 0.3, 2.0)
        gamma = clamp(gamma, 0.5, 2.5)
        temperature = int(clamp(temperature, 3000, 10000))

        sliders = (
            self.brightness_slider,
            self.contrast_slider,
            self.gamma_slider,
            self.temperature_slider,
            self.shadow_slider,
        )

        for slider in sliders:
            slider.blockSignals(True)

        self.brightness_slider.setValue(int(round(brightness * 100)))
        self.contrast_slider.setValue(int(round(contrast * 100)))
        self.gamma_slider.setValue(int(round(gamma * 100)))
        self.temperature_slider.setValue(int(temperature))
        if shadow is not None:
            self.shadow_slider.setValue(int(clamp(int(shadow), 0, 100)))

        for slider in sliders:
            slider.blockSignals(False)

        self.update_value_labels()

        if apply_now:
            self.apply_values(brightness, contrast, gamma, temperature, save=save)

    def update_value_labels(self: MainWindow):
        brightness, contrast, gamma, temperature = self.values_from_ui()

        self.set_value_text(self.brightness_value, int(round(brightness * 100)), "%")
        self.set_value_text(self.contrast_value, int(round(contrast * 100)), "%")
        self.set_value_text(self.shadow_value, self.shadow_strength(), "%")
        self.set_value_text(self.gamma_value, int(round(gamma * 100)), "%", big=True)
        self.set_value_text(self.temperature_value, int(temperature), "K")

        self.gamma_scale.set_current(int(round(gamma * 100)))
        self.curve.set_values(brightness, contrast, gamma, temperature, self.shadow_from_ui())

    def on_slider_changed(self: MainWindow):
        # ручная правка при активном «кошачьем зрении» снимает режим без отката:
        # значения, которые пользователь только что выставил, — его решение,
        # а возврат к прежним при следующем клике был бы сюрпризом
        self.gamma_animation_timer.stop()
        self.animation_data = None
        self._auto_prev_index = None
        self._auto_display = None
        self._cancel_cat_vision(announce=True)

        self.update_value_labels()

        brightness, contrast, gamma, temperature = self.values_from_ui()
        self.apply_values(brightness, contrast, gamma, temperature, save=True)

    def apply_values(
        self: MainWindow,
        brightness: float,
        contrast: float,
        gamma: float,
        temperature: int,
        save: bool = True,
        shadow: int | None = None,
        on_done=None,
    ):
        if getattr(self, "_change_locked", False):
            if on_done is not None:
                on_done(False)
            return
        strength = self.shadow_strength() if shadow is None else int(clamp(shadow, 0, 100))
        values = (brightness, contrast, gamma, int(temperature), strength)
        source, auto = getattr(self, "_gamma_origin", ("UI", False))
        animation = getattr(self, "animation_data", None)
        if animation:
            source, auto = animation.get("origin", ("UI", False))
        intermediate = bool(animation and self.gamma_animation_timer.isActive())
        queue_gamma(self, GammaRequest(values, save, on_done, source, auto, intermediate))

    def bypass_gamma(self: MainWindow, on_done=None):
        """Приостановить коррекцию, не менять сохранённые значения и не запускать сторожа."""
        self.gamma_animation_timer.stop()
        self.animation_data = None
        source, auto = getattr(self, "_gamma_origin", ("UI", False))
        queue_gamma(self, GammaRequest(None, finished=on_done, source=source, auto=auto))

    def toggle_bypass(self: MainWindow):
        if getattr(self, "_reset_running", False) or self.is_quitting or getattr(self, "_change_locked", False):
            return
        self._auto_prev_index = None
        self._auto_display = None
        self._cancel_cat_vision()
        if getattr(self, "_gamma_bypassed", False):
            self.apply_values(*self.values_from_ui(), save=False)
        else:
            self.bypass_gamma()

    def _submit_gamma(self: MainWindow):
        if getattr(self, "_gamma_busy", False) or getattr(self, "_hz_busy", False) or self._gamma_pending is None:
            return
        request = self._gamma_pending
        self._gamma_pending = None
        self._gamma_active = request
        self._gamma_busy = True
        controller = self.gamma_controller
        check = hasattr(controller, "snapshot") and not request.intermediate

        def work():
            if request.values is None:
                ok = controller.restore_original()
            else:
                b, c, g, t, strength = request.values
                ok = bool(controller.apply(b, c, g, t, strength / 400.0))
            ramps = controller.snapshot() if ok and check else None
            if ok and check and not ramps:
                return {"ok": False, "unreadable": True}
            if ramps and request.values is not None:
                target = controller.build_ramp(*request.values[:4], request.values[4] / 400.0)
                ok = controller.matches(ramps, dict.fromkeys(ramps, target))
            return {"ok": ok, "ramps": ramps}

        gd_bg.submit(work, self._gamma_done, parent=self)

    def _gamma_done(self: MainWindow, result):
        self._gamma_busy = False
        request, self._gamma_active = self._gamma_active, None
        ok = isinstance(result, dict) and result.get("ok") is True
        self._gamma_applied_ok = ok
        if ok:
            self._gamma_watch_suspended = False
            self._gamma_watch_last_mismatch = 0.0
            self._gamma_bypassed = request.values is None
            self._gamma_applied_values = request.values
            remember_gamma(self, request, result)
            if request.save and request.values is not None:
                self.config["settings"]["current"] = as_settings(request.values)
                self._save_config()
            if self._gamma_bypassed:
                self.set_status(i18n.t("Исходная таблица цвета восстановлена."))
        elif self._gamma_pending is None:
            if request.values is None:
                message = i18n.t("Не удалось подтвердить возврат исходной таблицы цвета.")
            elif isinstance(result, dict) and result.get("unreadable"):
                message = i18n.t("Повторное чтение не подтвердило изменение {v0}.", v0=i18n.t("Гамма"))
            else:
                message = self._gamma_failure_status()
            self.set_status(message, ok=False)
        button = getattr(self, "bypass_button", None)
        if button is not None:
            button.setChecked(bool(getattr(self, "_gamma_bypassed", False) and ok))
        if getattr(self, "_reset_wait_gamma", False) and self._gamma_pending is None:
            reset_ok = ok and request.values == (1.0, 1.0, 1.0, 6500, 0)
            self._reset_gamma_done(reset_ok, "" if reset_ok else i18n.t("гамма не применена"))
        if request.finished is not None:
            request.finished(ok)
        self._submit_gamma()

    def refresh_color_status(self: MainWindow) -> None:
        """Прочитать у Windows HDR, ночной свет и ICM-профиль (фоном)."""
        button = getattr(self, "color_refresh", None)
        if gd_bg.is_running(getattr(self, "_color_status_worker", None)):
            return
        if button is not None:
            button.setEnabled(False)
        self._color_status_worker = gd_bg.submit(
            gd_display.color_status, self._color_status_done, parent=self)

    def _color_status_done(self: MainWindow, status) -> None:
        button = getattr(self, "color_refresh", None)
        if button is not None:
            button.setEnabled(True)
        if getattr(self, "is_quitting", False):
            return
        if not isinstance(status, dict):
            status = {}

        def word(value):
            if value is True:
                return i18n.t("включён")
            if value is False:
                return i18n.t("выключен")
            return i18n.t("Windows не сообщает")

        if hasattr(self, "color_hdr"):
            self.color_hdr.setText(i18n.t("HDR: {v0}", v0=word(status.get("hdr"))))
        if hasattr(self, "color_night"):
            self.color_night.setText(i18n.t(
                "Ночной свет: {v0}", v0=word(status.get("night_light"))))
        if hasattr(self, "color_profile"):
            profile = status.get("profile")
            self.color_profile.setText(i18n.t(
                "Цветовой профиль: {v0}",
                v0=str(profile) if profile else i18n.t("Windows не сообщает")))

    def _gamma_failure_status(self: MainWindow) -> str:
        """Честно объясняем отказ: чаще всего Windows не даёт менять гамму при HDR."""
        if gd_display.hdr_active():
            return i18n.t(
                "Гамма не применяется: на мониторе включён HDR — Windows не разрешает менять гамму, пока HDR активен."
            )

        return i18n.t("Гамма не применяется: система или драйвер блокируют изменение гаммы.")


    def refresh_preset_combo(self: MainWindow):
        if not hasattr(self, "preset_combo"):
            return

        current_index = self.preset_combo.currentIndex()

        self.preset_combo.blockSignals(True)
        self.preset_combo.clear()

        for preset in self.config["presets"]:
            name = preset.get("name", "Unnamed")
            hotkey = preset.get("hotkey", "")

            if hotkey:
                self.preset_combo.addItem(f"{name}  [{hotkey}]")
            else:
                self.preset_combo.addItem(name)

        if self.preset_combo.count() > 0:
            safe_index = max(0, min(current_index, self.preset_combo.count() - 1))
            self.preset_combo.setCurrentIndex(safe_index)

        self.preset_combo.blockSignals(False)

        self.refresh_auto_list()
        home = getattr(self, "_home_page", None)
        if home is not None:
            home.reload()
            if hasattr(home, "modes"):
                home.modes.reload()
        utils = getattr(self, "_utils_page", None)
        page = utils.section_widget("rules") if utils is not None else None
        if page is not None and hasattr(page, "reload"):
            page.reload()

    def on_preset_selected(self: MainWindow, index: int):
        if index < 0:
            return

        self.apply_preset_by_index(index)

    def apply_preset_by_index(self: MainWindow, index: int, auto: bool = False):
        if getattr(self, "_reset_running", False) or getattr(self, "_change_locked", False):
            return
        presets = self.config["presets"]

        if not presets:
            return

        if index < 0 or index >= len(presets):
            return

        # ручной выбор пресета отменяет авто-возврат: следующая смена окна
        # не должна «откатывать» то, что человек выбрал сам
        if not auto:
            self._auto_prev_index = None
            self._auto_display = None

        self.current_preset_index = index

        self.preset_combo.blockSignals(True)
        self.preset_combo.setCurrentIndex(index)
        self.preset_combo.blockSignals(False)

        # пресет — осознанный выбор значений: режим «кошачье зрение» снимаем
        # без отката, иначе он вернёт прежние значения и затрёт пресет
        self._cancel_cat_vision()

        preset = presets[index]

        # тень — часть пресета: ставим до анимации, чтобы кривая сразу шла
        # к нужной форме, а не «догоняла» слайдер в конце
        self.shadow_slider.blockSignals(True)
        self.shadow_slider.setValue(int(clamp(safe_int(preset.get("shadow", 0), 0), 0, 100)))
        self.shadow_slider.blockSignals(False)

        # подсветка матрицы из пресета: -1 значит «не трогать» (монитор может
        # не уметь DDC/CI, а число в пресете всё равно осталось бы)
        ddc_level = safe_int(preset.get("ddc"), -1)
        origin = getattr(self, "_gamma_origin", ("UI", False))
        if ddc_level >= 0 and self._ddc_monitor is not None and self._ddc_pending is not None:
            set_backlight(self, ddc_level, origin[0], auto=origin[1])

        self.animate_to(
            preset.get("brightness", 1.0),
            preset.get("contrast", 1.0),
            preset.get("gamma", 1.0),
            preset.get("temperature", 6500),
            duration_ms=700,
            save_at_end=not auto,
        )

        self.set_status(i18n.t("Пресет: {v0}", v0=preset.get("name", "Unnamed")))

    def next_preset(self: MainWindow):
        presets = self.config["presets"]

        if not presets:
            return

        self.current_preset_index += 1

        if self.current_preset_index >= len(presets):
            self.current_preset_index = 0

        self.apply_preset_by_index(self.current_preset_index)

    def prev_preset(self: MainWindow):
        presets = self.config["presets"]

        if not presets:
            return

        self.current_preset_index -= 1

        if self.current_preset_index < 0:
            self.current_preset_index = len(presets) - 1

        self.apply_preset_by_index(self.current_preset_index)

    def save_as_preset(self: MainWindow):
        name, ok = QInputDialog.getText(
            self,
            i18n.t("Сохранить пресет"),
            i18n.t("Имя пресета:"),
        )

        if not ok:
            return

        name = name.strip()

        if not name:
            return

        brightness, contrast, gamma, temperature = self.values_from_ui()

        preset = {
            "id": gd_presets.new_id(),
            "name": name,
            "brightness": round(brightness, 4),
            "contrast": round(contrast, 4),
            "gamma": round(gamma, 4),
            "temperature": int(temperature),
            "shadow": self.shadow_strength(),
            # -1 — «подсветку не трогать»: на мониторе без DDC/CI
            # уровень остался бы выдуманным числом
            "ddc": (self._ddc_last_ok if self._ddc_monitor is not None and self._ddc_last_ok is not None else -1),
            "hotkey": "",
        }

        self.config["presets"].append(preset)
        self._save_config()

        self.refresh_preset_combo()
        self.preset_combo.setCurrentIndex(len(self.config["presets"]) - 1)

        self.hotkey_manager.register(self.config)
        self.set_status(i18n.t("Пресет сохранён: {v0}", v0=name))

    def delete_current_preset(self: MainWindow):
        index = self.preset_combo.currentIndex()

        if index < 0 or index >= len(self.config["presets"]):
            return

        if len(self.config["presets"]) <= 1:
            gd_dialog.notify(
                self,
                i18n.t("Невозможно удалить"),
                i18n.t("Нельзя удалить последний пресет."),
            )
            return

        name = self.config["presets"][index].get("name", "Unnamed")

        answer = gd_dialog.confirm(
            self,
            i18n.t("Удалить пресет"),
            i18n.t("Удалить пресет «{v0}»?", v0=name),
            confirm_text=i18n.t("Удалить"),
            destructive=True,
        )

        if not answer:
            return

        import gd_rules
        gd_presets.prepare(self.config)
        if not gd_rules.bind_presets(self.config["presets"]):
            self.set_status(i18n.t("Не удалось обновить привязки правил."), ok=False)
            return
        del self.config["presets"][index]

        self.current_preset_index = max(
            0,
            min(index, len(self.config["presets"]) - 1),
        )

        self._save_config()

        self.refresh_preset_combo()
        self.preset_combo.setCurrentIndex(self.current_preset_index)

        self.hotkey_manager.register(self.config)
        self.set_status(i18n.t("Пресет удалён: {v0}", v0=name))

    def reset_all(self: MainWindow):
        self._auto_prev_index = None
        self._auto_display = None
        self.cat_active = False
        self.cat_button.setChecked(False)
        self.cat_previous_values = None

        # тени тоже возвращаем: «сброс» обязан означать ровную кривую
        self.shadow_slider.blockSignals(True)
        self.shadow_slider.setValue(0)
        self.shadow_slider.blockSignals(False)

        self.animate_to(
            1.0,
            1.0,
            1.0,
            6500,
            duration_ms=450,
            save_at_end=True,
        )

        self.set_status(i18n.t("Сброс"))

    def _cancel_cat_vision(self: MainWindow, announce: bool = False) -> None:
        """Снять «кошачье зрение» без отката значений (ручная правка/пресет).

        Возврат к прежним значениям был бы сюрпризом: пользователь уже выбрал
        новые — слайдером или пресетом. Вызывающий сам решает, писать ли статус.
        """
        if not self.cat_active:
            return

        self.cat_active = False
        self.cat_button.setChecked(False)
        self.cat_previous_values = None

        if announce:
            self.set_status(i18n.t("Кошачье зрение снято: значения изменены вручную."))

    def toggle_cat_vision(self: MainWindow):
        if self.cat_active:
            self.stop_cat_vision()
            return

        self.cat_active = True
        self.cat_button.setChecked(True)
        self.cat_previous_values = self.values_from_ui()

        brightness, contrast, gamma, temperature = self.values_from_ui()


        cat_gamma = 2.2

        self.animate_to(
            brightness,
            contrast,
            cat_gamma,
            temperature,
            duration_ms=350,
            save_at_end=False,
    )


    def stop_cat_vision(self: MainWindow):
        if not self.cat_active:
            return

        self.cat_active = False
        self.cat_button.setChecked(False)

        if self.cat_previous_values:
            brightness, contrast, gamma, temperature = self.cat_previous_values

            self.animate_to(
                brightness,
                contrast,
                gamma,
                temperature,
                duration_ms=450,
                save_at_end=False,
            )

        self.cat_previous_values = None
        self.set_status(i18n.t("Кошачье зрение: выключено"))


    def animate_to(
        self: MainWindow,
        brightness: float,
        contrast: float,
        gamma: float,
        temperature: int,
        duration_ms: int = 700,
        save_at_end: bool = True,
    ):
        start_brightness, start_contrast, start_gamma, start_temperature = self.values_from_ui()

        self.animation_data = {
            "start_time": time.perf_counter(),
            "duration": max(100, duration_ms) / 1000.0,
            "start": (
                start_brightness,
                start_contrast,
                start_gamma,
                start_temperature,
            ),
            "end": (
                clamp(brightness, 0.5, 2.0),
                clamp(contrast, 0.3, 2.0),
                clamp(gamma, 0.5, 2.5),
                int(clamp(temperature, 3000, 10000)),
            ),
            "save_at_end": save_at_end,
            "origin": getattr(self, "_gamma_origin", ("UI", False)),
        }

        self.gamma_animation_timer.start(16)

    def animation_step(self: MainWindow):
        if not self.animation_data:
            self.gamma_animation_timer.stop()
            return

        elapsed = time.perf_counter() - self.animation_data["start_time"]
        duration = self.animation_data["duration"]

        progress = clamp(elapsed / duration, 0.0, 1.0)

        # Smoothstep easing
        eased = progress * progress * (3 - 2 * progress)

        start_b, start_c, start_g, start_t = self.animation_data["start"]
        end_b, end_c, end_g, end_t = self.animation_data["end"]

        brightness = start_b + (end_b - start_b) * eased
        contrast = start_c + (end_c - start_c) * eased
        gamma = start_g + (end_g - start_g) * eased
        temperature = int(start_t + (end_t - start_t) * eased)

        self.set_ui_values(
            brightness,
            contrast,
            gamma,
            temperature,
            apply_now=True,
            save=False,
        )

        if progress >= 1.0:
            self.gamma_animation_timer.stop()

            save_at_end = bool(self.animation_data.get("save_at_end", True))

            self.set_ui_values(
                end_b,
                end_c,
                end_g,
                int(end_t),
                apply_now=True,
                save=save_at_end,
            )

            self.animation_data = None


    def gamma_watch_tick(self: MainWindow):
        """Сторож гаммы: сверяет фактическую рампу с последней применённой.

        Сверка идёт с ``_gamma_applied_values`` (что приложение поставило на
        экран), а не с конфигом: «кошачье зрение» меняет гамму, не сохраняясь в
        настройки, — сторож обязан защищать и его. Работает, только когда гамма
        не дефолтная (её есть смысл защищать), последнее применение удалось, не
        идёт анимация и рампу вообще можно прочитать. Сброс системой возвращаем
        и говорим об этом в статусе.
        """
        if (getattr(self, "_change_locked", False) or getattr(self, "_gamma_bypassed", False)
                or getattr(self, "_hz_busy", False)
                or getattr(self, "_gamma_watch_suspended", False)
                or self.gamma_animation_timer.isActive()
                or not self._gamma_applied_ok
                or getattr(self, "_gamma_busy", False) or getattr(self, "_gamma_pending", None)):
            return
        applied = self._gamma_applied_values
        if applied is None:
            return
        b, c, g, t, shadow = applied
        if (abs(b - 1.0) < 0.001 and abs(c - 1.0) < 0.001
                and abs(g - 1.0) < 0.001 and int(t) == 6500 and shadow <= 0):
            return
        now = time.monotonic()
        last = float(getattr(self, "_gamma_watch_last_mismatch", 0.0) or 0.0)
        repeated = bool(last and now - last < GAMMA_WATCH_CONFLICT_SECONDS)
        self._gamma_busy = True
        controller = self.gamma_controller

        def work():
            actual = controller.read_current()
            if actual is None:
                return {"ok": True, "restored": False, "mismatch": False}
            target = controller.build_ramp(b, c, g, t, shadow / 400.0)
            if controller.ramp_max_diff(actual, target) <= GAMMA_WATCH_TOLERANCE:
                return {"ok": True, "restored": False, "mismatch": False}
            if repeated:
                # Второй сброс подряд: похоже, значение перехватывает другая
                # программа. Не перезаписываем её снова — объясним и отступим.
                return {"ok": True, "restored": False, "mismatch": True,
                        "conflict": True, "at": now}
            ok = bool(controller.apply(b, c, g, t, shadow / 400.0))
            return {"ok": ok, "restored": ok, "mismatch": True,
                    "conflict": False, "at": now}

        gd_bg.submit(work, self._gamma_watched, parent=self)

    def _gamma_watched(self: MainWindow, result):
        self._gamma_busy = False
        if not isinstance(result, dict):
            result = {}
        if result.get("mismatch"):
            self._gamma_watch_last_mismatch = float(result.get("at") or time.monotonic())
        if result.get("conflict"):
            self._gamma_watch_suspended = True
            text = i18n.t(
                "Гамма снова изменена после восстановления — похоже, её перехватывает "
                "другая программа. Gammadrilon не перезаписывает её повторно; "
                "примените гамму вручную, чтобы вернуть настройку.")
            self.set_status(text, ok=False)
            try:
                import gd_toast

                gd_toast.show_toast(text, "warn")
            except Exception:  # noqa: BLE001
                pass
        elif result.get("restored"):
            self.set_status(i18n.t("Гамма восстановлена после сброса системой."))
        self._gamma_applied_ok = bool(result.get("ok"))
        self._submit_gamma()

    def _refresh_ddc(self: MainWindow):
        if getattr(self, "is_quitting", False):
            return
        if self._ddc_loading or getattr(self, "_ddc_busy", False) or getattr(self, "_change_locked", False):
            QTimer.singleShot(100, self._refresh_ddc)
            return
        old = self._ddc
        self._ddc = None
        self._ddc_monitor = None
        self.ddc_slider.setEnabled(False)
        self._ddc_loading = True

        def work():
            if old is not None:
                old.close()
            return self._ddc_probe()

        gd_bg.submit(work, self._ddc_probe_done, parent=self)

    def _start_ddc_probe(self: MainWindow):
        """Поиск монитора в фоне: первый вызов dxva2 занимает секунды."""
        if self._ddc_loading or self._ddc_monitor is not None:
            return
        self._ddc_loading = True
        gd_bg.submit(self._ddc_probe, self._ddc_probe_done, parent=self)

    def _ddc_probe(self: MainWindow):
        ddc = gd_ddc.Ddc()
        if not ddc.load():
            return ddc, None, None
        monitor = ddc.main()
        level = monitor.brightness() if monitor is not None else None
        return ddc, monitor, level

    def _ddc_probe_done(self: MainWindow, result):
        self._ddc_loading = False
        if not isinstance(result, tuple) or len(result) != 3:
            self._ddc_failed(str(result or ""))
            return
        ddc, monitor, level = result
        self._ddc = ddc
        if monitor is None:
            self._ddc_failed(ddc.problem)
            return
        self._fill_ddc_pick(ddc)
        # сохранённый монитор главнее «первого найденного»: иначе в списке стоит
        # второй экран, а ползунок правит первый
        picked = self._picked_ddc_monitor(ddc)
        if picked is None:
            if usable_monitors(ddc):
                # Сохранённый экран не найден среди подключённых (другая
                # модель/переподключение): не подставляем чужой монитор молча
                # и не применяем к нему пресет; пусть человек выберет экран.
                self._ddc_monitor = None
                self._ddc_pending = None
                self._ddc_last_ok = None
                self.ddc_slider.setEnabled(False)
                self.bind_text(self.ddc_hint,
                               "Сохранённый экран не найден — выберите экран из списка.")
                return
            self._ddc_failed(ddc.problem)
            return
        if picked is not monitor or level is None:
            self._activate_ddc_monitor(picked)
            return
        self._ddc_monitor = monitor
        self._ddc_last_ok = int(level)
        self._ddc_pending = int(level)
        self.ddc_slider.blockSignals(True)
        self.ddc_slider.setValue(int(level))
        self.ddc_slider.blockSignals(False)
        self.set_value_text(self.ddc_value, int(level), "%")
        self.ddc_slider.setEnabled(True)
        self.bind_text(self.ddc_hint, monitor_hint_text(monitor, getattr(monitor, "index", 0)))

    def _activate_ddc_monitor(self: MainWindow, monitor) -> None:
        """Выбрать монитор и прочитать его яркость в фоне (единый путь)."""
        self._ddc_monitor = monitor
        self._ddc_pending = self._ddc_last_ok = None
        self.ddc_slider.setEnabled(False)
        self.bind_text(self.ddc_hint, i18n.t("читаем яркость…"))
        gd_bg.submit(lambda: (monitor, monitor.brightness()),
                     self._ddc_level_read, parent=self)

    def _fill_ddc_pick(self: MainWindow, ddc) -> None:
        """Заполнить выбор монитора: только те, что реально умеют яркость.

        Один монитор — список прячем: выбирать нечего.
        """
        usable = usable_monitors(ddc)
        settings = self.config.get("settings") or {}
        # сигналы молчат на всю пересборку, включая восстановление сохранённого
        # индекса: иначе setCurrentIndex звал бы обработчик выбора пользователя
        # и запускал второе чтение яркости
        self.ddc_pick.blockSignals(True)
        try:
            self.ddc_pick.clear()
            if not usable:
                self.ddc_pick.setVisible(False)
                return
            for index, monitor in enumerate(usable):
                self.ddc_pick.addItem(monitor_title(monitor, index))
            selected = ddc_select_index(usable, settings)
            if selected is None:
                # ключ сохранён, но такого экрана нет: не выбираем чужую модель
                # сами — показываем список и ждём явного выбора человека
                self.ddc_pick.setCurrentIndex(-1)
                if hasattr(self.ddc_pick, "setPlaceholderText"):
                    self.ddc_pick.setPlaceholderText(i18n.t("Выберите экран"))
                self.ddc_pick.setVisible(True)
            else:
                self.ddc_pick.setCurrentIndex(selected)
                self.ddc_pick.setVisible(len(usable) > 1)
        finally:
            self.ddc_pick.blockSignals(False)

    def _picked_ddc_monitor(self: MainWindow, ddc):
        """Монитор, выбранный в списке; ``None`` — выбор ещё не сделан."""
        usable = usable_monitors(ddc)
        if not usable:
            return None
        index = int(self.ddc_pick.currentIndex())
        if 0 <= index < len(usable):
            return usable[index]
        return None

    def on_ddc_monitor_picked(self: MainWindow, index: int) -> None:
        """Переключились на другой монитор: читаем его яркость, не гадаем."""
        monitors = usable_monitors(self._ddc)
        if not (0 <= int(index) < len(monitors)):
            return
        monitor = monitors[int(index)]
        settings = self.config.setdefault("settings", {})
        settings["ddc_monitor"] = int(index)
        key = ddc_key(monitor, monitors)
        if key:
            settings["ddc_monitor_key"] = key
        self._save_config()
        self._activate_ddc_monitor(monitor)

    def _ddc_level_read(self: MainWindow, result) -> None:
        if not isinstance(result, tuple) or len(result) != 2:
            self._ddc_failed(str(result or ""))
            return
        monitor, level = result
        if monitor is not self._ddc_monitor:
            return
        if level is None:
            self._ddc_failed("")
            return
        self._ddc_last_ok = int(level)
        self._ddc_pending = int(level)
        self.ddc_slider.blockSignals(True)
        self.ddc_slider.setValue(int(level))
        self.ddc_slider.blockSignals(False)
        self.set_value_text(self.ddc_value, int(level), "%")
        self.ddc_slider.setEnabled(True)
        monitor = self._ddc_monitor
        self.bind_text(self.ddc_hint,
                       monitor_hint_text(monitor, getattr(monitor, "index", 0))
                       if monitor is not None
                       else "яркость самой матрицы по DDC/CI")

    def _ddc_failed(self: MainWindow, reason: str):
        self.ddc_slider.setEnabled(False)
        self.bind_text(self.ddc_hint, "монитор не поддерживает DDC/CI")
        if reason:
            self.ddc_hint.setToolTip(reason)

    def on_ddc_changed(self: MainWindow, value: int):
        self._ddc_origin = "UI", False
        self.set_value_text(self.ddc_value, int(value), "%")
        if self._ddc_monitor is None:
            return
        self._ddc_pending = int(value)
        self._ddc_timer.start()

    def _ddc_apply(self: MainWindow):
        monitor = self._ddc_monitor
        if (getattr(self, "_ddc_busy", False) or monitor is None
                or self._ddc_pending is None
                or self._ddc_pending == self._ddc_last_ok):
            return
        value = self._ddc_pending
        self._ddc_busy = True
        self._ddc_active_origin = getattr(self, "_ddc_origin", ("UI", False))
        gd_bg.submit(lambda: _ddc_write(monitor, value), self._ddc_applied, parent=self)

    def _ddc_applied(self: MainWindow, result):
        self._ddc_busy = False
        if not isinstance(result, tuple) or len(result) not in (3, 4):
            self.set_status(i18n.t("монитор не принял яркость"), ok=False)
            return
        monitor, value, ok = result[:3]
        actual = result[3] if len(result) > 3 else value
        if monitor is not self._ddc_monitor:
            self._ddc_apply()
            return
        if not ok:
            # монитор не принял — возвращаем ползунок к тому, что реально стоит
            self.ddc_slider.blockSignals(True)
            self.ddc_slider.setValue(self._ddc_last_ok if self._ddc_last_ok is not None else value)
            self.ddc_slider.blockSignals(False)
            self.set_value_text(self.ddc_value, self._ddc_last_ok, "%")
            self.set_status(i18n.t("монитор не принял яркость"), ok=False)
            # Следующее, отличающееся значение всё ещё нужно записать.
            if self._ddc_pending != value:
                self._ddc_apply()
            else:
                self._ddc_pending = self._ddc_last_ok
            return
        previous = self._ddc_last_ok
        self._ddc_last_ok = actual
        if self._ddc_pending == value:
            self._ddc_pending = actual
            if value != actual:
                self._ddc_level_read((monitor, actual))
        session = getattr(self, "changes", None)
        if session is not None and previous is not None and previous != actual:
            source, auto = self._ddc_active_origin
            session.record("ddc", {"ddc": gd_changes.Light(monitor, previous)},
                           {"ddc": gd_changes.Light(monitor, actual)}, i18n.t("Подсветка монитора"),
                           source, reversible=not auto, owned=auto)
        self._ddc_apply()
