"""Расчёт гаммы и доступ к GDI. Исходные LUT принадлежат конкретному DC и сеансу."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import math


def clamp(value: float, minimum: float, maximum: float) -> float:
    return max(minimum, min(maximum, value))


def safe_float(value, fallback: float) -> float:
    """float без исключения: конфиг правит и пользователь, а не только код."""
    try:
        number = float(value)
        return number if math.isfinite(number) else fallback
    except (TypeError, ValueError, OverflowError):
        return fallback


def safe_int(value, fallback: int) -> int:
    """int без исключения: конфиг правит и пользователь, а не только код."""
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return fallback


def kelvin_to_rgb_multipliers(kelvin: int) -> tuple[float, float, float]:

    kelvin = int(clamp(kelvin, 3000, 10000))
    temp = kelvin / 100.0

    if temp <= 66:
        red = 255
    else:
        red = temp - 60
        red = 329.698727446 * (red ** -0.1332047592)
        red = clamp(red, 0, 255)

    if temp <= 66:
        green = 99.4708025861 * math.log(temp) - 161.1195681661
        green = clamp(green, 0, 255)
    else:
        green = temp - 60
        green = 288.1221695283 * (green ** -0.0755148492)
        green = clamp(green, 0, 255)

    if temp >= 66:
        blue = 255
    elif temp <= 19:
        blue = 0
    else:
        blue = temp - 10
        blue = 138.5177312231 * math.log(blue) - 305.0447927307
        blue = clamp(blue, 0, 255)

    return red / 255.0, green / 255.0, blue / 255.0


class GammaController:
    """Гамма через SetDeviceGammaRamp.

    Обычно рампа ставится на DC всего экрана, но некоторые драйверы его не
    принимают — тогда пробуем DC отдельных дисплеев (CreateDC("\\\\.\\DISPLAYn")).
    Чтение (GetDeviceGammaRamp) идёт тем же путём: оно нужно сторожу гаммы,
    который возвращает рампу после сброса системой.
    """

    def __init__(self):
        self.user32 = ctypes.windll.user32
        self.gdi32 = ctypes.windll.gdi32
        # Даже если чтение не удалось, не запоминать затем собственную коррекцию.
        self._original = {}
        self._written = {}  # Последняя записанная кривая для каждого DC.

        self.user32.GetDC.argtypes = [wintypes.HWND]
        self.user32.GetDC.restype = wintypes.HDC

        self.user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        self.user32.ReleaseDC.restype = ctypes.c_int

        self.gdi32.CreateDCW.argtypes = [
            wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p
        ]
        self.gdi32.CreateDCW.restype = wintypes.HDC

        self.gdi32.DeleteDC.argtypes = [wintypes.HDC]
        self.gdi32.DeleteDC.restype = wintypes.BOOL

        self.gdi32.SetDeviceGammaRamp.argtypes = [wintypes.HDC, ctypes.c_void_p]
        self.gdi32.SetDeviceGammaRamp.restype = wintypes.BOOL

        self.gdi32.GetDeviceGammaRamp.argtypes = [wintypes.HDC, ctypes.c_void_p]
        self.gdi32.GetDeviceGammaRamp.restype = wintypes.BOOL

    def build_ramp(
        self,
        brightness: float,
        contrast: float,
        gamma: float = 1.0,
        temperature: int = 6500,
        shadow: float = 0.0,
    ) -> tuple[list[int], list[int], list[int]]:
        brightness = clamp(brightness, 0.5, 2.0)
        contrast = clamp(contrast, 0.3, 2.0)
        gamma = clamp(gamma, 0.5, 2.5)
        temperature = int(clamp(temperature, 3000, 10000))
        shadow = clamp(float(shadow), 0.0, 0.25)

        red_multiplier, green_multiplier, blue_multiplier = kelvin_to_rgb_multipliers(temperature)

        red = []
        green = []
        blue = []

        for i in range(256):
            x = i / 255.0

            # 1) Контраст вокруг 0.5
            x = 0.5 + (x - 0.5) * contrast

            # 2) Яркость
            x = x * brightness

            # 3) Гамма — обрабатываем отрицательные значения корректно
            if x <= 0.0:
                x = 0.0
            else:
                # гамма работает только на положительной части,
                # верхнюю часть НЕ клипуем здесь, чтобы яркость
                # реально влияла после умножения на температуру
                x = x ** (1.0 / gamma)

            # 4) Shadow Boost — поднимаем только тени, света не трогаем.
            # Подъём затухает кубом к белому и потому не даёт изломов и
            # «серой пелены»: (1-x)^3 на x=0.75 даёт всего 1.5% подъёма.
            # Максимум 0.25 держит кривую монотонной (производная ≥ 0.25).
            if shadow > 0.0 and 0.0 <= x < 1.0:
                x = x + shadow * (1.0 - x) ** 3

            # 5) Температура — каждый канал отдельно
            r_val = x * red_multiplier
            g_val = x * green_multiplier
            b_val = x * blue_multiplier

            # 6) Финальный клип — только сейчас
            r = int(clamp(r_val, 0.0, 1.0) * 65535)
            g = int(clamp(g_val, 0.0, 1.0) * 65535)
            b = int(clamp(b_val, 0.0, 1.0) * 65535)

            red.append(r)
            green.append(g)
            blue.append(b)

        return red, green, blue

    @staticmethod
    def ramp_array(red: list[int], green: list[int], blue: list[int]):
        gamma_array_type = ctypes.c_ushort * (3 * 256)
        gamma_array = gamma_array_type()

        for i in range(256):
            gamma_array[i] = red[i]
            gamma_array[256 + i] = green[i]
            gamma_array[512 + i] = blue[i]

        return gamma_array

    @staticmethod
    def ramp_max_diff(left, right) -> int:
        """Максимальное расхождение двух рамп по всем каналам (0..65535)."""
        return max(
            max(abs(a - b) for a, b in zip(left_channel, right_channel))
            for left_channel, right_channel in zip(left, right)
        )

    def _display_dc_names(self) -> tuple[str, ...]:
        """DC дисплеев: «DISPLAY» (основной) и \\\\.\\DISPLAY1..16 (пропуски бывают)."""
        return ("DISPLAY",) + tuple(f"\\\\.\\DISPLAY{i}" for i in range(1, 17))

    def _set_on_hdc(self, hdc, gamma_array) -> bool:
        try:
            return bool(self.gdi32.SetDeviceGammaRamp(hdc, ctypes.byref(gamma_array)))
        except Exception:  # noqa: BLE001 — сбой драйвера не должен ронять окно
            return False

    def _read_from_hdc(self, hdc):
        gamma_array = (ctypes.c_ushort * (3 * 256))()

        try:
            ok = self.gdi32.GetDeviceGammaRamp(hdc, ctypes.byref(gamma_array))
        except Exception:  # noqa: BLE001
            return None

        if not ok:
            return None

        return (
            [gamma_array[i] for i in range(256)],
            [gamma_array[256 + i] for i in range(256)],
            [gamma_array[512 + i] for i in range(256)],
        )

    def _apply_to(self, name, hdc, ramp) -> bool:
        if name not in self._original:
            self._original[name] = self._read_from_hdc(hdc)
        if not self._set_on_hdc(hdc, ramp):
            return False
        self._written[name] = (ramp[:256], ramp[256:512], ramp[512:])
        return True

    @property
    def can_restore(self) -> bool:
        return bool(self._written) and all(self._original.get(key) is not None for key in self._written)

    def _visit(self, name, operation):
        hdc = (self.user32.GetDC(None) if name is None else
               self.gdi32.CreateDCW(name, None, None, None))
        if not hdc:
            return None
        try:
            return operation(hdc)
        finally:
            if name is None:
                self.user32.ReleaseDC(None, hdc)
            else:
                self.gdi32.DeleteDC(hdc)

    def snapshot(self):
        """Только затронутые дисплеи. Неполный снимок для отмены непригоден."""
        ramps = {}
        for name in self._written:
            ramp = self._visit(name, self._read_from_hdc)
            if ramp is None:
                return None
            ramps[name] = ramp
        return ramps or None

    def original(self):
        if not self.can_restore:
            return None
        return {key: self._original[key] for key in self._written}

    def matches(self, actual, target):
        return bool(actual and target and actual.keys() == target.keys() and all(
            self.ramp_max_diff(actual[key], ramp) <= 257 for key, ramp in target.items()))

    def restore_snapshot(self, ramps, *, remember=True) -> bool:
        """При смене частоты сохраняем и чужую LUT, но не присваиваем её себе."""
        if not ramps or self._written.keys() != ramps.keys():
            return False
        previous = self.snapshot() if remember else {}
        if previous is None:
            return False
        written = {}
        ok = True
        for name, channels in ramps.items():
            buffer = self.ramp_array(*channels)
            if not self._visit(name, lambda dc: self._set_on_hdc(dc, buffer)):
                ok = False
                if remember:
                    break
            elif remember:
                written[name] = self._written[name]
                self._written[name] = channels
        if ok and self.matches(self.snapshot(), ramps):
            return True
        # Проба не началась, если второй дисплей отказал. Первый не должен
        # остаться в новом режиме без таймера. Чужую правку не откатываем.
        for name, last in written.items():
            if self._restore_if_unchanged(name, ramps[name], previous[name]):
                self._written[name] = last
        return False

    def restore_original(self) -> bool:
        return self.restore_snapshot(self.original())

    def _restore_if_unchanged(self, name, last, original) -> bool:
        def restore(dc):
            current = self._read_from_hdc(dc)
            if current is None:
                return False
            if self.ramp_max_diff(current, original) <= 257:
                return True
            if self.ramp_max_diff(current, last) > 257:
                return False  # другой процесс уже поменял цвет
            if not self._set_on_hdc(dc, self.ramp_array(*original)):
                return False
            actual = self._read_from_hdc(dc)
            return actual is not None and self.ramp_max_diff(actual, original) <= 257

        return bool(self._visit(name, restore))

    def restore_on_exit(self) -> bool:
        """Вернуть только собственные изменения. Не синтезировать отсутствующую LUT."""
        ok = True
        for name, last in self._written.items():
            original = self._original.get(name)
            if original is None or not self._restore_if_unchanged(name, last, original):
                ok = False
        return ok

    def apply(
        self,
        brightness: float,
        contrast: float,
        gamma: float = 1.0,
        temperature: int = 6500,
        shadow: float = 0.0,
    ) -> bool:
        gamma_array = self.ramp_array(
            *self.build_ramp(brightness, contrast, gamma, temperature, shadow))

        # 1) прежний путь: DC всего экрана (принимает гамму у большинства систем)
        hdc = self.user32.GetDC(None)

        if hdc:
            try:
                if self._apply_to(None, hdc, gamma_array):
                    return True
            finally:
                self.user32.ReleaseDC(None, hdc)

        # 2) запасной путь: DC отдельных дисплеев — некоторые драйверы
        #    принимают гамму только так (screen DC отвечает FALSE)
        applied = False

        for name in self._display_dc_names():
            hdc = self.gdi32.CreateDCW(name, None, None, None)

            if not hdc:
                continue

            try:
                if self._apply_to(name, hdc, gamma_array):
                    applied = True
            finally:
                self.gdi32.DeleteDC(hdc)

        return applied

    def read_current(self):
        """Фактическая рампа дисплея или None, если система её не отдаёт."""
        hdc = self.user32.GetDC(None)

        if hdc:
            try:
                current = self._read_from_hdc(hdc)
            finally:
                self.user32.ReleaseDC(None, hdc)

            if current is not None:
                return current

        for name in self._display_dc_names():
            hdc = self.gdi32.CreateDCW(name, None, None, None)

            if not hdc:
                continue

            try:
                current = self._read_from_hdc(hdc)
            finally:
                self.gdi32.DeleteDC(hdc)

            if current is not None:
                return current

        return None

    def reset(self) -> bool:
        return self.apply(1.0, 1.0, 1.0, 6500)
