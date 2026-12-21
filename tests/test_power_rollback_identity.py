# -*- coding: utf-8 -*-
"""Откат питания: удалённая исходная схема, регистр GUID и владелец снимка.

Все вызовы powrprof подменены моделью системы: настоящие схемы питания не
меняются. Снимок отката пишется во временный файл.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import gd_power  # noqa: E402 — путь проекта добавлен выше
import gd_rollback  # noqa: E402


class FakePower:
    """Схемы питания с поведением Windows: активную/несуществующую не удалить."""

    def __init__(self):
        self.schemes = {"ORIG": "Сбалансированная"}
        self.active = "ORIG"
        self.state = None
        self.deleted = []
        self.duplicated = []

    def _resolve(self, guid):
        guid = str(guid)
        if guid in self.schemes:
            return guid
        for key in self.schemes:
            if key.upper() == guid.upper():
                return key
        return None

    def get_active(self):
        return self.active

    def name(self, guid):
        key = self._resolve(guid)
        return self.schemes.get(key, "") if key else ""

    def list(self):
        return list(self.schemes)

    def duplicate(self, src):
        guid = f"CLONE-{len(self.duplicated) + 1}"
        self.duplicated.append(src)
        self.schemes[guid] = self.schemes.get(self._resolve(src), "")
        return guid

    def rename(self, guid, name):
        key = self._resolve(guid)
        if not key:
            return False
        self.schemes[key] = name
        return True

    def activate(self, guid):
        key = self._resolve(guid)
        if not key:
            return False
        self.active = key
        return True

    def delete(self, guid):
        key = self._resolve(guid)
        if not key or key.upper() == str(self.active).upper():
            return False
        self.deleted.append(key)
        self.schemes.pop(key, None)
        return True

    def write(self, guid, values):
        return {"ok": list(values), "failed": {}}

    def save_state(self, state):
        self.state = state

    def clear_state(self):
        self.state = None
        return True

    def install(self, monkeypatch):
        monkeypatch.setattr(gd_power, "read_state_report", lambda: (self.state, ""))
        monkeypatch.setattr(gd_power, "save_state", self.save_state)
        monkeypatch.setattr(gd_power, "clear_state", self.clear_state)
        monkeypatch.setattr(gd_power, "get_active_scheme", self.get_active)
        monkeypatch.setattr(gd_power, "scheme_name", self.name)
        monkeypatch.setattr(gd_power, "list_schemes", self.list)
        monkeypatch.setattr(gd_power, "duplicate_scheme", self.duplicate)
        monkeypatch.setattr(gd_power, "rename_scheme", self.rename)
        monkeypatch.setattr(gd_power, "set_active_scheme", self.activate)
        monkeypatch.setattr(gd_power, "delete_scheme", self.delete)
        monkeypatch.setattr(gd_power, "write_values", self.write)


def test_restore_after_deleted_original_switches_to_other_scheme(monkeypatch):
    """Исходную схему удалили, но есть другая обычная — откат завершается."""
    system = FakePower()
    system.schemes["BALANCED"] = "Высокая производительность"
    system.install(monkeypatch)

    state = gd_power.apply_profile("eco")
    clone = state["clone_scheme"]
    del system.schemes["ORIG"]

    report = gd_power.restore_report()

    assert report["ok"] is True, report
    assert system.active == "BALANCED"
    assert clone not in system.schemes
    assert system.state is None
    assert gd_power.list_clones(include_tracked=True) == []


def test_restore_after_deleted_original_without_fallback_strips_mark(monkeypatch):
    """Другой обычной схемы нет: копия остаётся обычной, state очищается."""
    system = FakePower()
    system.install(monkeypatch)

    state = gd_power.apply_profile("eco")
    clone = state["clone_scheme"]
    del system.schemes["ORIG"]

    report = gd_power.restore_report()

    assert report["ok"] is True, report
    assert system.state is None
    assert clone in system.schemes
    assert system.schemes[clone] == "Сбалансированная"
    assert gd_power.list_clones(include_tracked=True) == []


def test_snapshot_recognizes_profile_with_lowercase_clone_guid(monkeypatch):
    """GUID клона в state в нижнем регистре не отменяет активный профиль."""
    system = FakePower()
    system.install(monkeypatch)
    monkeypatch.setattr(gd_power, "read_values", lambda guid: {})

    state = gd_power.apply_profile("eco")
    clone = state["clone_scheme"]
    system.active = clone
    system.state = {**state, "clone_scheme": clone.lower(),
                    "original_scheme": "ORIG"}

    snap = gd_power.state_snapshot()

    assert snap["profile"] == "eco"
    assert snap["active_is_clone"] is True


def test_failed_reapply_restores_prev_with_lowercase_clone_guid(monkeypatch):
    """Ошибка записи откатывает к прежним значениям, даже если GUID был ниже."""
    system = FakePower()
    system.install(monkeypatch)
    first = gd_power.apply_profile("eco")
    clone = first["clone_scheme"]
    prev = {**first, "clone_scheme": clone.lower()}
    system.state = prev
    system.active = clone

    def write(guid, values):
        if values == first["values"]:
            return {"ok": list(values), "failed": {}}
        return {"ok": [], "failed": {"max_state": [("AC", 1)]}}

    monkeypatch.setattr(gd_power, "write_values", write)

    with pytest.raises(OSError):
        gd_power.apply_profile("normal")

    assert system.state["profile"] == "eco"
    assert system.state["values"] == first["values"]
    assert system.state["clone_scheme"] == clone.lower()


def test_restore_with_lowercase_clone_guid(monkeypatch):
    system = FakePower()
    system.install(monkeypatch)
    state = gd_power.apply_profile("eco")
    clone = state["clone_scheme"]
    system.state = {**state, "clone_scheme": clone.lower()}

    report = gd_power.restore_report()

    assert report["ok"] is True, report
    assert system.active == "ORIG"
    assert clone not in system.schemes
    assert system.state is None


def test_cleanup_switches_from_active_clone_with_lowercase_guid(monkeypatch):
    system = FakePower()
    system.install(monkeypatch)
    system.schemes["clone-x"] = "Gammadrilon — Сбалансированная"
    system.active = "CLONE-X"  # Windows отдаёт активный GUID в верхнем регистре

    report = gd_power.cleanup_clones()

    assert report["activated"] == "ORIG"
    assert report["removed"] == ["clone-x"]
    assert system.active == "ORIG"
    assert "clone-x" not in system.schemes


def _use_tmp_rollback(monkeypatch, tmp_path):
    target = tmp_path / "rollback_state.json"
    monkeypatch.setattr(gd_rollback, "state_path", lambda: target)
    return target


def test_real_live_owner_and_foreign_pid_reuse(monkeypatch, tmp_path):
    """Живой parent с совпавшей идентичностью — владелец, чужой PID — сирота."""
    _use_tmp_rollback(monkeypatch, tmp_path)
    parent_pid = os.getppid()

    assert gd_rollback.save({"hz": {"hz": 60}}, pid=parent_pid) is True
    owned = gd_rollback.load()
    assert owned["owner_name"]
    assert isinstance(owned["owner_created"], float)
    assert gd_rollback.owner_alive(owned) is True
    assert gd_rollback.orphaned(owned) is None

    foreign_name = {**owned, "owner_name": "definitely-foreign.exe"}
    assert gd_rollback.owner_alive(foreign_name) is False
    assert gd_rollback.orphaned(foreign_name) is not None

    foreign_time = {**owned, "owner_created": float(owned["owner_created"]) - 3600.0}
    assert gd_rollback.owner_alive(foreign_time) is False
    assert gd_rollback.orphaned(foreign_time) is not None


def test_owner_name_comparison_is_case_insensitive(monkeypatch, tmp_path):
    _use_tmp_rollback(monkeypatch, tmp_path)
    assert gd_rollback.save({"hz": 60}, pid=os.getpid()) is True
    data = gd_rollback.load()
    data["owner_name"] = data["owner_name"].upper()

    assert gd_rollback.owner_alive(data) is True
    assert gd_rollback.orphaned(data) is None


def test_old_snapshot_without_identity_still_checks_pid(monkeypatch, tmp_path):
    _use_tmp_rollback(monkeypatch, tmp_path)
    assert gd_rollback.save({"hz": 60}, pid=os.getpid()) is True
    data = gd_rollback.load()
    data.pop("owner_name", None)
    data.pop("owner_created", None)

    assert gd_rollback.owner_alive(data) is True
    assert gd_rollback.orphaned(data) is None

    data["pid"] = 999_999_999
    assert gd_rollback.owner_alive(data) is False
    assert gd_rollback.orphaned(data) is not None


def test_owner_alive_without_psutil_does_not_declare_dead(monkeypatch, tmp_path):
    _use_tmp_rollback(monkeypatch, tmp_path)
    assert gd_rollback.save({"hz": 60}, pid=os.getpid()) is True
    data = gd_rollback.load()
    monkeypatch.setitem(sys.modules, "psutil", None)

    assert gd_rollback.owner_alive(data) is True
    assert gd_rollback.orphaned(data) is None


def test_merge_refreshes_owner_identity(monkeypatch, tmp_path):
    _use_tmp_rollback(monkeypatch, tmp_path)
    assert gd_rollback.save({"hz": 60}, pid=123_456) is True
    assert gd_rollback.merge("gamma", {"brightness": 1.0}) is True
    data = gd_rollback.load()

    assert data["pid"] == os.getpid()
    assert data["owner_name"]
    assert isinstance(data["owner_created"], float)
    assert gd_rollback.owner_alive(data) is True
