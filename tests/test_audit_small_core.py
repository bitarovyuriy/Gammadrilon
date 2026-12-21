# -*- coding: utf-8 -*-
"""Аудит мелких ядровых модулей: HDR, пути и атомарная запись состояния."""
from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import gd_display  # noqa: E402
import gd_paths  # noqa: E402
import gd_state  # noqa: E402

_GET_INFO_FN = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p)
_BUFFER_SIZES_FN = ctypes.CFUNCTYPE(
    ctypes.c_int32,
    ctypes.c_uint32,
    ctypes.POINTER(ctypes.c_uint32),
    ctypes.POINTER(ctypes.c_uint32),
)
_QUERY_FN = ctypes.CFUNCTYPE(
    ctypes.c_int32,
    ctypes.c_uint32,
    ctypes.POINTER(ctypes.c_uint32),
    ctypes.c_void_p,
    ctypes.POINTER(ctypes.c_uint32),
    ctypes.c_void_p,
    ctypes.c_void_p,
)


class _FakeUser32:
    """Мини-двойник DisplayConfig API: размер структуры проверяем как Windows."""

    def __init__(self, *, enabled=True, buffer_rc=0, query_rc=0, info_rc=0,
                 path_count=1, target_id=7, adapter=b"ABCDEFGH"):
        self.enabled = enabled
        self.buffer_rc = buffer_rc
        self.query_rc = query_rc
        self.info_rc = info_rc
        self.path_count = path_count
        self.target_id = target_id
        self.adapter = adapter
        self.info_calls = []
        self.GetDisplayConfigBufferSizes = _BUFFER_SIZES_FN(self._buffer_sizes)
        self.QueryDisplayConfig = _QUERY_FN(self._query)
        self.DisplayConfigGetDeviceInfo = _GET_INFO_FN(self._get_info)

    def _buffer_sizes(self, _flags, paths_ptr, modes_ptr):
        if self.buffer_rc == 0:
            paths_ptr[0] = self.path_count
            modes_ptr[0] = 0
        return self.buffer_rc

    def _query(self, _flags, _paths_ptr, paths_buf, _modes_ptr, _modes_buf, _progress):
        if self.query_rc == 0 and self.path_count:
            base = int(paths_buf)
            ctypes.memmove(base + gd_display._TARGET_ADAPTER_OFFSET, self.adapter, 8)
            ctypes.c_uint32.from_address(
                base + gd_display._TARGET_ID_OFFSET).value = self.target_id
        return self.query_rc

    def _get_info(self, info_ptr):
        if info_ptr is None:
            return self.info_rc or 87
        info = ctypes.cast(info_ptr, ctypes.POINTER(gd_display._AdvancedColorInfo)).contents
        self.info_calls.append((
            info.header.type,
            info.header.size,
            bytes(info.header.adapterId),
            info.header.id,
        ))
        if info.header.size != 32:
            return 87
        if self.info_rc != 0:
            return self.info_rc
        info.value = (1 << 1) if self.enabled else 0
        return 0


def _fake_user32(monkeypatch, fake: _FakeUser32) -> None:
    monkeypatch.setattr(gd_display.ctypes, "WinDLL", lambda _name: fake, raising=False)


def test_advanced_color_info_matches_windows_struct_size():
    assert ctypes.sizeof(gd_display._DeviceInfoHeader) == 20
    assert ctypes.sizeof(gd_display._AdvancedColorInfo) == 32
    assert gd_display._AdvancedColorInfo.value.offset == 20
    assert gd_display._AdvancedColorInfo.colorEncoding.offset == 24
    assert gd_display._AdvancedColorInfo.bitsPerColorChannel.offset == 28


@pytest.mark.parametrize("enabled, expected", [(True, True), (False, False)])
def test_hdr_active_reads_advanced_color_flag(monkeypatch, enabled, expected):
    fake = _FakeUser32(enabled=enabled)
    _fake_user32(monkeypatch, fake)

    assert gd_display.hdr_active() is expected
    assert fake.info_calls == [
        (gd_display._GET_ADVANCED_COLOR_INFO, 32, b"ABCDEFGH", 7),
    ]


@pytest.mark.parametrize("fake_kwargs", [
    {"buffer_rc": 5},
    {"query_rc": 5},
    {"info_rc": 87},
    {"path_count": 0},
])
def test_hdr_active_api_failures_return_none(monkeypatch, fake_kwargs):
    _fake_user32(monkeypatch, _FakeUser32(**fake_kwargs))

    assert gd_display.hdr_active() is None


def test_hdr_active_survives_winapi_load_failure(monkeypatch):
    def boom(_name):
        raise OSError("user32 недоступен")

    monkeypatch.setattr(gd_display.ctypes, "WinDLL", boom, raising=False)

    assert gd_display.hdr_active() is None


def test_empty_env_dirs_fall_back_to_absolute_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(gd_paths, "app_dir", lambda: tmp_path / "app")
    monkeypatch.delenv(gd_paths.ENV_FLAG, raising=False)
    monkeypatch.setenv("ProgramData", "")
    monkeypatch.setenv("LOCALAPPDATA", "")

    data = gd_paths.data_dir()
    logs = gd_paths.log_dir()

    assert data.is_absolute()
    assert logs.is_absolute()
    assert data == Path(r"C:\ProgramData") / gd_paths.APP_NAME
    assert logs == Path(os.path.expanduser("~")) / gd_paths.APP_NAME
    assert gd_paths.config_path().is_absolute()


def test_make_portable_reports_copy_failure_and_rolls_back(tmp_path, monkeypatch):
    app_dir = tmp_path / "app"
    profile = tmp_path / "profile"
    app_dir.mkdir()
    profile.mkdir()
    source = profile / gd_paths.CONFIG_NAME
    source.write_text('{"settings": {"theme": "dark"}}', encoding="utf-8")
    monkeypatch.setattr(gd_paths, "app_dir", lambda: app_dir)
    monkeypatch.setattr(gd_paths, "log_dir", lambda: profile)
    monkeypatch.setenv(gd_paths.ENV_FLAG, "0")

    def fail_copy(_source, target):
        Path(target).write_text("{", encoding="utf-8")
        raise OSError("диск переполнен")

    monkeypatch.setattr(gd_paths.shutil, "copy2", fail_copy)

    ok, message = gd_paths.make_portable()

    assert ok is False
    assert message and gd_paths.CONFIG_NAME in message
    assert not (app_dir / gd_paths.MARKER_NAMES[0]).exists()
    assert not (app_dir / gd_paths.CONFIG_NAME).exists()
    assert source.is_file()


@pytest.mark.parametrize("data", [{1, 2}, b"bytes"], ids=["set", "bytes"])
def test_write_json_atomic_rejects_unserializable_data_without_temp(tmp_path, data):
    path = tmp_path / "state.json"
    path.write_text('{"old": true}', encoding="utf-8")

    assert gd_state.write_json_atomic(path, data) is False
    assert path.read_text(encoding="utf-8") == '{"old": true}'
    assert list(tmp_path.iterdir()) == [path]


def test_write_text_atomic_rejects_wrong_type_and_cleans_temp(tmp_path):
    path = tmp_path / "state.txt"
    path.write_text("old", encoding="utf-8")

    assert gd_state.write_text_atomic(path, b"bytes") is False  # type: ignore[arg-type]
    assert path.read_text(encoding="utf-8") == "old"
    assert list(tmp_path.iterdir()) == [path]
