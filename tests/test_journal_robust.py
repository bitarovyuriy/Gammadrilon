# -*- coding: utf-8 -*-
"""Устойчивость журнала изменений.

Проверяет мусор в полях записей (ts/kind), локализацию всех kind, которые
реально пишет gd_journal.record, фильтрацию не-объектов в read_report,
подтверждение очистки журнала, честный счётчик записей на файле длиннее
хвоста и сохранение предупреждения probe() после reload/очистки.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import gd_i18n as i18n  # noqa: E402
import gd_journal  # noqa: E402
import gd_journal_ui  # noqa: E402
from PyQt5.QtWidgets import QApplication  # noqa: E402

# QApplication держим в модульной переменной: локальный объект соберёт GC
_APP = QApplication.instance() or QApplication([])

# Все kind, которые реально передаются в gd_journal.record в коде приложения.
RECORD_KINDS = (
    "cpu_profile",
    "gpu_pl",
    "gpu_clocks",
    "zapret",
    "restore",
    "dns",
    "timer",
    "memory_purge",
    "memory_working_sets",
    "game_boost",
    "power_service",
    "dns_apply",
    "reset",
    "quiet_hour",
    "perf_toggle",
    "settings",
    "update",
    "exit_restore",
)


def _write_entries(path: Path, count: int) -> None:
    lines = [
        json.dumps(
            {
                "ts": "2026-01-01T12:04:00",
                "kind": "timer",
                "target": f"event-{i}",
                "before": None,
                "after": None,
            },
            ensure_ascii=False,
        )
        for i in range(count)
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _dialog():
    return gd_journal_ui.JournalDialog()


# -- (1) human(): мусор в ts/kind не должен ронять --------------------------


def test_human_handles_null_and_non_string_ts():
    for ts in (None, 5, [], {}, "not-a-date"):
        line = gd_journal.human({"ts": ts, "kind": "timer", "target": "цель"})
        assert isinstance(line, str)
        assert line.startswith("--:--"), line
        assert "цель" in line


def test_human_handles_non_string_kind():
    cases = [(None, "?"), ([], "[]"), ({}, "{}"), (5, "5")]
    for kind, shown in cases:
        line = gd_journal.human(
            {"ts": "2026-01-01T12:04:00", "kind": kind, "target": "цель"}
        )
        assert line == f"12:04  {shown} · цель", line


def test_human_tolerates_garbage_fields_and_non_dict():
    entry = {
        "ts": "2026-01-01T12:04:00",
        "kind": "timer",
        "target": None,
        "before": [],
        "after": {"a": 1},
        "why": 123,
        "source": [],
        "reversible": "нет",
    }
    line = gd_journal.human(entry)
    assert isinstance(line, str)
    assert "12:04" in line
    assert "точность системного таймера" in line
    assert "[] → {'a': 1}" in line
    assert "123" in line
    assert isinstance(gd_journal.human(None), str)
    assert isinstance(gd_journal.human(["не", "dict"]), str)


# -- (2) локализация всех реальных kind -------------------------------------


def test_human_localizes_every_kind_record_writes(monkeypatch):
    monkeypatch.setattr(i18n, "_current", "ru")
    for kind in RECORD_KINDS:
        line = gd_journal.human(
            {"ts": "2026-01-01T12:04:00", "kind": kind, "target": "цель"}
        )
        assert "цель" in line
        assert kind not in line, f"{kind} показан сырым ключом: {line}"
        assert "?" not in line, line


def test_human_kind_names_follow_language(monkeypatch):
    monkeypatch.setattr(i18n, "_current", "en")
    expected = {
        "cpu_profile": "CPU power",
        "gpu_pl": "GPU limit",
        "gpu_clocks": "GPU clocks",
        "zapret": "DPI bypass",
        "restore": "Rollback",
        "memory_purge": "standby list purge",
        "memory_working_sets": "working set trim",
        "game_boost": "boost",
        "timer": "system timer resolution",
        "dns_apply": "DNS server change",
        "quiet_hour": "quiet hour",
        "update": "Update",
        "exit_restore": "restore on exit",
        "reset": "Reset",
        "perf_toggle": "Performance toggle",
    }
    for kind, name in expected.items():
        line = gd_journal.human({"ts": "2026-01-01T12:04:00", "kind": kind, "target": "x"})
        assert name in line, f"{kind}: {line!r} без {name!r}"


def test_human_restore_without_target_uses_localized_placeholder(monkeypatch):
    monkeypatch.setattr(i18n, "_current", "ru")
    line = gd_journal.human({"ts": "2026-01-01T12:04:00", "kind": "restore"})
    assert "Откат" in line
    assert "исходное состояние возвращено" in line


# -- (3) read_report: только dict-записи, мусор не ломает отрисовку ---------


def test_read_report_keeps_only_dict_entries(monkeypatch, tmp_path):
    path = tmp_path / "journal.jsonl"
    monkeypatch.setattr(gd_journal, "journal_path", lambda: path)
    lines = [
        json.dumps({"ts": "2026-01-01T12:00:00", "kind": "timer", "target": "ok"}),
        '{"ts": null, "kind": [], "target": "garbage-fields"}',
        "not json",
        "[]",
        "null",
        '{"ts": 5, "kind": null, "target": "numeric-ts"}',
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    report = gd_journal.read_report()

    assert report["total"] == 6
    assert report["broken"] == 3  # not json, [], null
    assert len(report["items"]) == 3
    assert all(isinstance(item, dict) for item in report["items"])
    assert [item["target"] for item in report["items"]] == [
        "numeric-ts", "garbage-fields", "ok",
    ]
    rendered = [gd_journal.human(item) for item in report["items"]]
    assert all(isinstance(text, str) for text in rendered)


def test_dialog_renders_journal_with_garbage_and_broken_lines(monkeypatch, tmp_path):
    monkeypatch.setattr(i18n, "_current", "ru")
    path = tmp_path / "journal.jsonl"
    monkeypatch.setattr(gd_journal, "journal_path", lambda: path)
    path.write_text(
        json.dumps({"ts": None, "kind": [], "target": "junk"}) + "\n"
        + "not-json\n"
        + json.dumps({"ts": "2026-01-01T12:04:00", "kind": "timer", "target": "ok"}) + "\n",
        encoding="utf-8",
    )

    dlg = _dialog()
    try:
        assert dlg.list.count() == 2
        assert "junk" in dlg.list.item(1).text()
        assert "точность системного таймера" in dlg.list.item(0).text()
        assert "повреждено строк: 1" in dlg.lbl_status.text()
    finally:
        dlg.close()
        dlg.deleteLater()


# -- (4) очистка только после подтверждения --------------------------------


def test_clear_requires_confirmation_and_cancel_keeps_journal(monkeypatch, tmp_path):
    monkeypatch.setattr(i18n, "_current", "ru")
    path = tmp_path / "journal.jsonl"
    monkeypatch.setattr(gd_journal, "journal_path", lambda: path)
    _write_entries(path, 3)
    before = path.read_text(encoding="utf-8")

    calls = []

    def fake_confirm(parent, title, text, **kwargs):
        calls.append((parent, title, text, kwargs))
        return False

    monkeypatch.setattr(gd_journal_ui.gd_dialog, "confirm", fake_confirm)
    dlg = _dialog()
    try:
        dlg._clear()
        assert len(calls) == 1
        parent, title, text, kwargs = calls[0]
        assert parent is dlg
        assert title == "Очистить журнал"
        assert text == "Удалить все записи журнала?"
        assert kwargs.get("destructive") is True
        assert kwargs.get("confirm_text") == "Очистить"
        assert path.exists()
        assert path.read_text(encoding="utf-8") == before
        assert dlg.list.count() == 3

        monkeypatch.setattr(gd_journal_ui.gd_dialog, "confirm", lambda *a, **kw: True)
        dlg._clear()
        assert gd_journal.read_report()["items"] == []
        assert dlg.list.count() == 0
        assert "Журнал очищен." in dlg.lbl_status.text()
    finally:
        dlg.close()
        dlg.deleteLater()


# -- (5) счётчик записей честен на файле длиннее хвоста ---------------------


def test_read_report_total_counts_whole_file_not_tail(monkeypatch, tmp_path):
    path = tmp_path / "journal.jsonl"
    monkeypatch.setattr(gd_journal, "journal_path", lambda: path)
    _write_entries(path, 250)

    report = gd_journal.read_report(200)

    assert len(report["items"]) == 200
    assert report["total"] == 250
    assert report["broken"] == 0
    assert report["items"][0]["target"] == "event-249"
    assert report["items"][-1]["target"] == "event-50"


def test_dialog_shows_total_entries_beyond_tail(monkeypatch, tmp_path):
    monkeypatch.setattr(i18n, "_current", "ru")
    path = tmp_path / "journal.jsonl"
    monkeypatch.setattr(gd_journal, "journal_path", lambda: path)
    _write_entries(path, 250)

    dlg = _dialog()
    try:
        assert dlg.list.count() == 200
        assert "записей: 250" in dlg.lbl_status.text()
    finally:
        dlg.close()
        dlg.deleteLater()


def test_read_report_counts_broken_line_outside_tail(monkeypatch, tmp_path):
    path = tmp_path / "journal.jsonl"
    monkeypatch.setattr(gd_journal, "journal_path", lambda: path)
    _write_entries(path, 250)
    path.write_text("broken-line\n" + path.read_text(encoding="utf-8"), encoding="utf-8")

    report = gd_journal.read_report(200)

    assert report["broken"] == 1
    assert report["total"] == 251
    assert len(report["items"]) == 200


# -- (6) предупреждение probe() не теряется после reload --------------------


def test_clear_keeps_probe_warning_after_reload(monkeypatch, tmp_path):
    monkeypatch.setattr(i18n, "_current", "ru")
    path = tmp_path / "journal.jsonl"
    monkeypatch.setattr(gd_journal, "journal_path", lambda: path)
    _write_entries(path, 1)
    monkeypatch.setattr(gd_journal_ui.gd_dialog, "confirm", lambda *a, **kw: True)

    dlg = _dialog()
    try:
        monkeypatch.setattr(
            gd_journal, "probe", lambda: (False, "PermissionError: denied")
        )
        monkeypatch.setattr(gd_journal, "clear", lambda: True)

        dlg._clear()

        text = dlg.lbl_status.text()
        assert "denied" in text
        assert "Журнал очищен." not in text
        assert "недоступен для записи" in text
    finally:
        dlg.close()
        dlg.deleteLater()
