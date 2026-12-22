# -*- coding: utf-8 -*-
"""Яркость монитора по DDC/CI через `dxva2.dll`.

Зачем: гамма-кривая меняет картинку программно, а подсветка матрицы остаётся
яркой — в тёмной комнате это слепит. DDC/CI говорит с монитором по шине и
меняет именно подсветку.

Три правила, без которых это ломает UX:
  * вызовы медленные (до 200 мс) — только из фонового потока, никогда в GUI;
  * дескриптор монитора кэшируется: получение списка — самый дорогой шаг;
  * `DestroyPhysicalMonitors` обязателен, иначе драйвер копит дескрипторы.

Матрицы ноутбуков и часть мониторов DDC/CI не понимают — тогда честный отказ
(`supported=False`), а не ползунок, который ничего не делает.
"""
from __future__ import annotations

import ctypes
import threading
from ctypes import wintypes as wt

MC_CAPS_BRIGHTNESS = 0x00000002

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.MonitorFromWindow.argtypes = [wt.HWND, wt.DWORD]
_user32.MonitorFromWindow.restype = wt.HANDLE
_user32.GetDesktopWindow.restype = wt.HWND

MONITOR_DEFAULTTOPRIMARY = 0x00000001
_MONITOR_CALLBACK = ctypes.WINFUNCTYPE(wt.BOOL, wt.HANDLE, wt.HDC, ctypes.POINTER(wt.RECT), wt.LPARAM)
_user32.EnumDisplayMonitors.argtypes = [wt.HDC, ctypes.POINTER(wt.RECT), _MONITOR_CALLBACK, wt.LPARAM]
_user32.EnumDisplayMonitors.restype = wt.BOOL


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("rcMonitor", wt.RECT),
        ("rcWork", wt.RECT),
        ("dwFlags", wt.DWORD),
        ("szDevice", wt.WCHAR * 32),
    ]


class _DISPLAY_DEVICEW(ctypes.Structure):
    _fields_ = [
        ("cb", wt.DWORD),
        ("DeviceName", wt.WCHAR * 32),
        ("DeviceString", wt.WCHAR * 128),
        ("StateFlags", wt.DWORD),
        ("DeviceID", wt.WCHAR * 128),
        ("DeviceKey", wt.WCHAR * 128),
    ]


_user32.GetMonitorInfoW.argtypes = [wt.HANDLE, ctypes.c_void_p]
_user32.GetMonitorInfoW.restype = wt.BOOL
_user32.EnumDisplayDevicesW.argtypes = [wt.LPCWSTR, wt.DWORD, ctypes.c_void_p, wt.DWORD]
_user32.EnumDisplayDevicesW.restype = wt.BOOL


def _monitor_device_id(handle) -> str:
    """ID устройства монитора (EDID/PnP), а не позиция в списке.

    Один и тот же экран после переподключения может оказаться другим по счёту;
    ``DeviceID`` (MONITOR\\VEN...\\...) остаётся тем же. Если Windows не отдала
    его, вернуть пустую строку — привязка пойдёт по описанию.
    """
    try:
        info = _MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(info)
        if not _user32.GetMonitorInfoW(handle, ctypes.byref(info)):
            return ""
        device = _DISPLAY_DEVICEW()
        device.cb = ctypes.sizeof(device)
        if _user32.EnumDisplayDevicesW(info.szDevice, 0, ctypes.byref(device), 0):
            return str(device.DeviceID or "").strip()
        return str(info.szDevice or "").strip()
    except Exception:  # noqa: BLE001 — привязка не должна ронять поиск яркости
        return ""


def monitor_key(monitor, monitors=None) -> str:
    """Стабильный ключ настройки для конкретного монитора.

    Устройство важнее описания; при отсутствии и того и другого ключа нет —
    настройку нельзя безопасно переносить на другой экран.
    """
    device = str(getattr(monitor, "device_id", "") or "").strip().casefold()
    description = str(getattr(monitor, "description", "") or "").strip().casefold()
    base = device or description
    if not base:
        return ""
    if monitors is None:
        return base
    same = []
    for item in monitors:
        item_device = str(getattr(item, "device_id", "") or "").strip().casefold()
        item_description = str(getattr(item, "description", "") or "").strip().casefold()
        if (item_device or item_description) == base:
            same.append(item)
    if len(same) > 1 and any(item is monitor for item in same):
        position = next(i + 1 for i, item in enumerate(same) if item is monitor)
        return f"{base}#{position}"
    return base


class _PhysicalMonitor(ctypes.Structure):
    _fields_ = [("handle", wt.HANDLE), ("description", wt.WCHAR * 128)]


def _load_dxva2():
    try:
        lib = ctypes.WinDLL("dxva2.dll", use_last_error=True)
    except OSError:
        return None
    lib.GetNumberOfPhysicalMonitorsFromHMONITOR.argtypes = [wt.HANDLE,
                                                             ctypes.POINTER(wt.DWORD)]
    lib.GetNumberOfPhysicalMonitorsFromHMONITOR.restype = wt.BOOL
    lib.GetPhysicalMonitorsFromHMONITOR.argtypes = [wt.HANDLE, wt.DWORD,
                                                    ctypes.POINTER(_PhysicalMonitor)]
    lib.GetPhysicalMonitorsFromHMONITOR.restype = wt.BOOL
    lib.DestroyPhysicalMonitors.argtypes = [wt.DWORD, ctypes.POINTER(_PhysicalMonitor)]
    lib.DestroyPhysicalMonitors.restype = wt.BOOL
    lib.GetMonitorCapabilities.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD),
                                           ctypes.POINTER(wt.DWORD)]
    lib.GetMonitorCapabilities.restype = wt.BOOL
    lib.GetMonitorBrightness.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD),
                                         ctypes.POINTER(wt.DWORD),
                                         ctypes.POINTER(wt.DWORD)]
    lib.GetMonitorBrightness.restype = wt.BOOL
    lib.SetMonitorBrightness.argtypes = [wt.HANDLE, wt.DWORD]
    lib.SetMonitorBrightness.restype = wt.BOOL
    return lib


class Monitor:
    """Один физический монитор: яркость читается и ставится по индексу."""

    def __init__(self, lib, handle, description: str, index: int) -> None:
        self._lib = lib
        self._handle = handle
        self.description = description
        self.device_id = ""
        self.index = index
        self._min = 0
        self._max = 100
        self.supported = False
        self._lock = threading.RLock()
        self._closed = False
        self._probe()

    def _probe(self) -> None:
        capabilities = wt.DWORD()
        temperatures = wt.DWORD()
        if self._lib.GetMonitorCapabilities(self._handle, ctypes.byref(capabilities),
                                            ctypes.byref(temperatures)):
            if not capabilities.value & MC_CAPS_BRIGHTNESS:
                return
        elif not self._read_limits():
            return
        self.supported = True

    def _read_limits(self) -> bool:
        low = wt.DWORD()
        current = wt.DWORD()
        high = wt.DWORD()
        if not self._lib.GetMonitorBrightness(self._handle, ctypes.byref(low),
                                              ctypes.byref(current), ctypes.byref(high)):
            return False
        self._min, self._max = int(low.value), int(high.value)
        return True

    def brightness(self) -> int | None:
        with self._lock:
            return self._brightness()

    def _brightness(self) -> int | None:
        """Текущая яркость в процентах (0..100). None — монитор не ответил."""
        if self._closed or not self.supported:
            return None
        low = wt.DWORD()
        current = wt.DWORD()
        high = wt.DWORD()
        if not self._lib.GetMonitorBrightness(self._handle, ctypes.byref(low),
                                              ctypes.byref(current), ctypes.byref(high)):
            return None
        self._min, self._max = int(low.value), int(high.value)
        span = max(1, self._max - self._min)
        return round((int(current.value) - self._min) * 100 / span)

    def set_brightness(self, percent: float) -> bool:
        with self._lock:
            return self._set_brightness(percent)

    def _set_brightness(self, percent: float) -> bool:
        """Поставить яркость в процентах. False — монитор отказал."""
        if self._closed or not self.supported:
            return False
        if self._max <= self._min:
            self._read_limits()
        span = max(1, self._max - self._min)
        value = self._min + round(max(0.0, min(100.0, float(percent))) * span / 100)
        return bool(self._lib.SetMonitorBrightness(self._handle, value))


class Ddc:
    """Список физических мониторов и освобождение их дескрипторов."""

    def __init__(self) -> None:
        self._lib = _load_dxva2()
        self._raw: list[_PhysicalMonitor] = []
        self._count = 0
        self.monitors: list[Monitor] = []
        self.problem = "" if self._lib is not None else "dxva2.dll не загрузилась"

    def load(self) -> bool:
        """Найти мониторы. Дешёвый повторный вызов — список уже в памяти."""
        if self.monitors or self._lib is None:
            return bool(self.monitors)
        logical = []

        @_MONITOR_CALLBACK
        def collect(handle, _dc, _rect, _data):
            logical.append(handle)
            return True

        if not _user32.EnumDisplayMonitors(None, None, collect, 0):
            self.problem = "мониторы не найдены"
            return False
        physical: list[tuple[_PhysicalMonitor, str]] = []
        for handle in logical:
            count = wt.DWORD()
            if not self._lib.GetNumberOfPhysicalMonitorsFromHMONITOR(handle, ctypes.byref(count)):
                continue
            raw = (_PhysicalMonitor * count.value)()
            if count.value and self._lib.GetPhysicalMonitorsFromHMONITOR(handle, count.value, raw):
                device_id = _monitor_device_id(handle)
                physical.extend((item, device_id) for item in raw)
        self._count = len(physical)
        self._raw = (_PhysicalMonitor * self._count)()
        for i, (item, _device) in enumerate(physical):
            self._raw[i] = item
        monitors = [Monitor(self._lib, item.handle, item.description, i)
                    for i, (item, _device) in enumerate(physical)]
        for monitor, (_item, device) in zip(monitors, physical):
            monitor.device_id = device
        self.monitors = monitors
        if not self.monitors:
            self.problem = "дескрипторы мониторов не получены"
            return False
        if not any(m.supported for m in self.monitors):
            self.problem = "монитор не умеет DDC/CI"
        return True

    def main(self) -> Monitor | None:
        """Основной монитор: первый, который умеет яркость."""
        for monitor in self.monitors:
            if monitor.supported:
                return monitor
        return None

    def close(self) -> None:
        # Завершить уже начатые обращения и запретить использование старых
        # Monitor после переподключения. Освобождение не идёт параллельно DDC.
        for monitor in self.monitors:
            with monitor._lock:
                monitor._closed = True
        if self._lib is not None and self._raw:
            try:
                self._lib.DestroyPhysicalMonitors(self._count, self._raw)
            except Exception:  # noqa: BLE001 — при выходе уже неважно
                pass
        self._raw = []
        self._count = 0
        self.monitors = []

    def __enter__(self):
        self.load()
        return self

    def __exit__(self, *_exc):
        self.close()
        return False
