# -*- coding: utf-8 -*-
"""Диагностика: обезличивание отчёта и устойчивость проверок."""
from __future__ import annotations

import io
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import gd_diagnose  # noqa: E402


def test_anonymize_hides_user_ip_and_mac():
    user = os.environ.get("USERNAME") or "user"
    text = f"{user} 192.168.1.5 127.0.0.1 AA:BB:CC:DD:EE:FF"

    out = gd_diagnose.anonymize(text)

    assert "<USER>" in out, "имя пользователя не должно уходить в отчёт"
    assert "192.168.1.5" not in out
    assert "127.0.0.1" in out, "локальный адрес — суть проверки, его оставляем"
    assert "<MAC>" in out


def test_anonymize_hides_host_email_ipv6_paths_and_extra_roots(monkeypatch):
    monkeypatch.setenv("USERNAME", "TestUser")
    monkeypatch.setenv("USER", "TestUser")
    monkeypatch.setenv("LOGNAME", "TestUser")
    monkeypatch.setattr(gd_diagnose.platform, "node", lambda: "WS-TEST-42")
    text = (
        "TestUser C:\\Users\\TestUser\\AppData\\secret.txt "
        "D:\\Personal\\zapret\\state.json WS-TEST-42 ivan@example.com "
        "10.0.0.7 192.168.10.5 fe80::1 2001:db8::cafe 127.0.0.1 12:34:56"
    )

    out = gd_diagnose.anonymize(text, extra_roots=[r"D:\Personal\zapret"])

    assert "TestUser" not in out and "testuser" not in out.lower()
    assert "WS-TEST-42" not in out
    assert "ivan@example.com" not in out
    for needle in ("10.0.0.7", "192.168.10.5", "fe80::1", "2001:db8::cafe"):
        assert needle not in out
    assert "C:\\Users\\TestUser" not in out and "<USERPROFILE>" in out
    assert "D:\\Personal\\zapret" not in out and "<PATH>" in out
    assert "<EMAIL>" in out and "<HOST>" in out
    assert "127.0.0.1" in out, "локальный адрес — суть проверки"
    assert "12:34:56" in out, "время не должно путаться с IPv6"


def test_report_text_shows_status_marks():
    items = [
        {"key": "a", "title": "Первое", "status": gd_diagnose.OK, "detail": "всё хорошо", "action": ""},
        {"key": "b", "title": "Второе", "status": gd_diagnose.FAIL, "detail": "сломано",
         "action": "починить"},
    ]

    text = gd_diagnose.report_text(items)

    assert "✓ Первое" in text
    assert "× Второе" in text and "починить" in text


def test_checks_cover_key_sections_and_never_raise():
    items = gd_diagnose.checks()
    keys = {item["key"] for item in items}

    assert {"windows", "admin", "mode", "write", "gpu", "sensors",
            "dotnet", "zapret", "proxy", "uac"} <= keys
    for item in items:
        assert item["status"] in (gd_diagnose.OK, gd_diagnose.WARN,
                                  gd_diagnose.FAIL, gd_diagnose.SKIP), item
        assert item["title"] and item["detail"] is not None


def test_tls_diagnosis_reports_context_creation_failure(monkeypatch):
    import ssl

    def missing_policy():
        raise FileNotFoundError("codex-rejected-cas.pem")

    monkeypatch.setattr(ssl, "create_default_context", missing_policy)

    item = gd_diagnose.check_tls()

    assert item["status"] == gd_diagnose.FAIL
    assert "FileNotFoundError: codex-rejected-cas.pem" in item["detail"]


@pytest.mark.parametrize("status, exit_code", [(gd_diagnose.OK, 0), (gd_diagnose.FAIL, 1)])
def test_selftest_writes_utf8_to_redirected_stdout(monkeypatch, status, exit_code):
    import main

    items = [{"title": "Запись данных", "status": status, "detail": "Доступна"}]
    monkeypatch.setattr(gd_diagnose, "checks", lambda: items)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "argv", ["Gammadrilon.exe", "--selftest"])

    with io.BytesIO() as stream, io.TextIOWrapper(stream, encoding="cp1251") as stdout:
        with monkeypatch.context() as patch:
            patch.setattr(sys, "stdout", stdout)
            with pytest.raises(SystemExit) as raised:
                main.main()
        stdout.flush()
        report = stream.getvalue().decode("utf-8")

    assert raised.value.code == exit_code
    assert "Запись данных: Доступна" in report
    assert f"провалов: {exit_code} из 1" in report


def test_selftest_writes_report_without_stdout(monkeypatch, tmp_path):
    import main

    items = [{"title": "Запись данных", "status": gd_diagnose.FAIL, "detail": "Недоступна"}]
    report = tmp_path / "отчёт.txt"
    monkeypatch.setattr(gd_diagnose, "checks", lambda: items)
    monkeypatch.setenv("GD_SELFTEST_REPORT", str(report))
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "argv", ["Gammadrilon.exe", "--selftest"])

    with monkeypatch.context() as patch:
        patch.setattr(sys, "stdout", None)
        with pytest.raises(SystemExit) as raised:
            main.main()

    assert raised.value.code == 1
    assert "Запись данных: Недоступна" in report.read_text(encoding="utf-8")
