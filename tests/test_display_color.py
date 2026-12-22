# -*- coding: utf-8 -*-
"""Сведения Windows о цвете: HDR, ночной свет, ICM-профиль — и их отсутствие."""
from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import main as gd_main  # noqa: E402
import gd_display  # noqa: E402
import gd_gamma_ui as gamma_ui  # noqa: E402
import gd_i18n as i18n  # noqa: E402
from PyQt5.QtWidgets import QApplication, QLabel  # noqa: E402

_APP = QApplication.instance() or QApplication([])


_BUFFER_FN = ctypes.CFUNCTYPE(
    ctypes.c_int32, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32),
    ctypes.POINTER(ctypes.c_uint32))
_QUERY_FN = ctypes.CFUNCTYPE(
    ctypes.c_int32, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32),
    ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p, ctypes.c_void_p)
_GET_INFO_FN = ctypes.CFUNCTYPE(
    ctypes.c_int32, ctypes.POINTER(ctypes.c_uint8))


class _FakePathsUser32:
    """DisplayConfig с несколькими active paths: у каждого свой ответ."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.path_count = len(self.answers)
        self.GetDisplayConfigBufferSizes = _BUFFER_FN(self._sizes)
        self.QueryDisplayConfig = _QUERY_FN(self._query)
        self.DisplayConfigGetDeviceInfo = _GET_INFO_FN(self._info)

    def _sizes(self, _flags, paths, modes):
        paths[0] = self.path_count
        modes[0] = 0
        return 0

    def _query(self, _flags, _paths, buffer, _modes, _modes_buf, _progress):
        base = int(buffer)
        for index in range(self.path_count):
            ptr = base + index * 72
            ctypes.memmove(ptr + 20, b"ADAPTER" + bytes([index]), 8)
            ctypes.c_uint32.from_address(ptr + 28).value = index
        return 0

    def _info(self, info_ptr):
        info = ctypes.cast(info_ptr, ctypes.POINTER(gd_display._AdvancedColorInfo)).contents
        rc, enabled = self.answers[info.header.id]
        if rc:
            return rc
        info.value = (1 << 1) if enabled else 0
        return 0


def test_hdr_partial_path_failure_is_unknown_not_off(monkeypatch):
    monkeypatch.setattr(gd_display.ctypes, "WinDLL",
                        lambda _name: _FakePathsUser32([(0, False), (87, False)]),
                        raising=False)
    assert gd_display.hdr_active() is None

    monkeypatch.setattr(gd_display.ctypes, "WinDLL",
                        lambda _name: _FakePathsUser32([(0, False), (0, True)]),
                        raising=False)
    assert gd_display.hdr_active() is True

    monkeypatch.setattr(gd_display.ctypes, "WinDLL",
                        lambda _name: _FakePathsUser32([(0, False), (0, False)]),
                        raising=False)
    assert gd_display.hdr_active() is False


def _state(marker: int) -> bytes:
    data = bytearray(25)
    data[18] = marker
    return bytes(data)


def test_night_light_reads_state_bytes_and_reports_unknown(monkeypatch):
    monkeypatch.setattr(gd_display, "_night_light_data", lambda: _state(0x15))
    assert gd_display.night_light_enabled() is True

    monkeypatch.setattr(gd_display, "_night_light_data", lambda: _state(0x13))
    assert gd_display.night_light_enabled() is False

    monkeypatch.setattr(gd_display, "_night_light_data", lambda: _state(0x01))
    assert gd_display.night_light_enabled() is None

    monkeypatch.setattr(gd_display, "_night_light_data", lambda: b"\x15")
    assert gd_display.night_light_enabled() is None
    monkeypatch.setattr(gd_display, "_night_light_data", lambda: None)
    assert gd_display.night_light_enabled() is None


class _Fn:
    def __init__(self, impl):
        self.impl = impl
        self.argtypes = None
        self.restype = None

    def __call__(self, *args):
        return self.impl(*args)


def _profile_dlls(monkeypatch, name, dc=123):
    gdi = NS()
    gdi.GetICMProfileW = _Fn(lambda hdc, size, buffer: (
        setattr(buffer, "value", name) or 1) if name else 0)
    user = NS()
    user.GetDC = _Fn(lambda _hwnd: dc)
    user.ReleaseDC = _Fn(lambda _hwnd, _hdc: 1)
    monkeypatch.setattr(gd_display.ctypes, "WinDLL",
                        lambda dll: gdi if dll == "gdi32" else user, raising=False)


def test_color_profile_returns_basename_or_none(monkeypatch):
    _profile_dlls(monkeypatch, r"C:\Windows\System32\spool\drivers\color\sRGB Color Space Profile.icm")
    assert gd_display.color_profile_name() == "sRGB Color Space Profile.icm"

    _profile_dlls(monkeypatch, "")
    assert gd_display.color_profile_name() is None

    _profile_dlls(monkeypatch, "x.icm", dc=0)
    assert gd_display.color_profile_name() is None

    def boom(_name):
        raise OSError("нет WinAPI")

    monkeypatch.setattr(gd_display.ctypes, "WinDLL", boom, raising=False)
    assert gd_display.color_profile_name() is None


def test_color_status_combines_three_sources_and_keeps_none(monkeypatch):
    monkeypatch.setattr(gd_display, "hdr_active", lambda: None)
    monkeypatch.setattr(gd_display, "night_light_enabled", lambda: True)
    monkeypatch.setattr(gd_display, "color_profile_name", lambda: None)

    assert gd_display.color_status() == {
        "hdr": None, "night_light": True, "profile": None}


def test_gamma_card_texts_show_known_and_unknown_without_calibration_claim():
    fake = NS(color_refresh=Mock(), color_hdr=QLabel(), color_night=QLabel(),
              color_profile=QLabel(), is_quitting=False)
    gamma_ui.GammaControls._color_status_done(
        fake, {"hdr": True, "night_light": None, "profile": "sRGB.icm"})

    assert fake.color_hdr.text() == i18n.t("HDR: {v0}", v0=i18n.t("включён"))
    assert fake.color_night.text() == i18n.t(
        "Ночной свет: {v0}", v0=i18n.t("Windows не сообщает"))
    assert fake.color_profile.text() == i18n.t(
        "Цветовой профиль: {v0}", v0="sRGB.icm")
    assert fake.color_refresh.setEnabled.call_args.args == (True,)

    gamma_ui.GammaControls._color_status_done(
        fake, {"hdr": False, "night_light": False, "profile": None})
    assert fake.color_hdr.text() == i18n.t("HDR: {v0}", v0=i18n.t("выключен"))
    assert fake.color_night.text() == i18n.t(
        "Ночной свет: {v0}", v0=i18n.t("выключен"))
    assert fake.color_profile.text() == i18n.t(
        "Цветовой профиль: {v0}", v0=i18n.t("Windows не сообщает"))

    source = Path(gd_main.__file__).read_text(encoding="utf-8")
    assert "Это не калибровка монитора" in source
    assert "refresh_color_status" in source
