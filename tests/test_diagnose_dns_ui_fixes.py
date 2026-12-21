# -*- coding: utf-8 -*-
"""Регрессии обработки фоновых ошибок вкладок «Диагностика» и «DNS»."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import gd_bg  # noqa: E402
import gd_diagnose  # noqa: E402
import gd_diagnose_ui as diagui  # noqa: E402
import gd_dns_ui as dnsui  # noqa: E402
import gd_i18n as i18n  # noqa: E402
import gd_metrics  # noqa: E402

_APP = None


def app():
    global _APP
    from PyQt5.QtWidgets import QApplication

    _APP = QApplication.instance() or QApplication([])
    return _APP


def test_diagnose_submit_error_dict_shows_error_instead_of_crashing(monkeypatch):
    app()
    monkeypatch.setattr(gd_diagnose, "checks", Mock(side_effect=RuntimeError("WMI denied")))

    def fake_submit(fn, done, **kw):
        # как gd_helper.run_async: исключение превращается в dict ошибки
        try:
            result = fn()
        except Exception as exc:  # noqa: BLE001
            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        done(result)
        return None

    monkeypatch.setattr(gd_bg, "submit", fake_submit)
    page = diagui.DiagnoseWidget()
    page.run_checks()

    assert page.btn_check.isEnabled()
    assert page._items == []
    assert page.list.count() == 0
    assert "RuntimeError: WMI denied" in page.lbl_status.text()
    assert page.lbl_status.text() != i18n.t("Проверяю…")
    page.deleteLater()


def test_diagnose_show_items_accepts_exception_directly():
    app()
    page = diagui.DiagnoseWidget()
    page._show_items(RuntimeError("boom"))

    assert page.btn_check.isEnabled()
    assert page._items == []
    assert page.list.count() == 0
    assert "RuntimeError: boom" in page.lbl_status.text()
    page.deleteLater()


def test_dns_refresh_failure_keeps_previous_cache(monkeypatch):
    app()
    set_dns = Mock()
    monkeypatch.setattr(gd_metrics, "set_dns", set_dns)
    page = dnsui.DnsWidget()

    page._refresh_done({"iface": None, "mode": None, "servers": []})

    set_dns.assert_not_called()
    assert page.lbl_now.text() == i18n.t("Не удалось прочитать конфигурацию DNS")

    page._refresh_done({"iface": "Ethernet", "mode": "static", "servers": ["1.1.1.1"]})

    set_dns.assert_called_once_with({"iface": "Ethernet", "mode": "static", "servers": ["1.1.1.1"]})
    assert "1.1.1.1" in page.lbl_now.text()
    page.deleteLater()


def test_dns_measure_error_dict_shows_error_text(monkeypatch):
    app()
    page = dnsui.DnsWidget()
    page.btn_measure.setEnabled(False)

    page._measure_done({"ok": False, "error": "socket permission denied"})

    assert page.btn_measure.isEnabled()
    assert page._results == {}
    assert "socket permission denied" in page.status.text()
    assert "Ни один резолвер не ответил." not in page.status.text()
    page.deleteLater()


def test_dns_measure_exception_shows_error_text():
    app()
    page = dnsui.DnsWidget()

    page._measure_done(OSError("network down"))

    assert "OSError: network down" in page.status.text()
    assert "Ни один резолвер не ответил." not in page.status.text()
    page.deleteLater()


def test_dns_doh_requires_strict_true(monkeypatch):
    app()
    page = dnsui.DnsWidget()
    assert page.chk_doh.isHidden()

    page._doh_done({"ok": False, "error": "нет доступа"})

    assert page.chk_doh.isHidden(), "truthy dict ошибки не должен включать DoH"

    page._doh_done({"ok": True})
    assert page.chk_doh.isHidden(), "принимается только bool True, не truthy dict"

    page._doh_done(1)
    assert page.chk_doh.isHidden(), "принимается только bool True, не целое 1"

    page._doh_done(True)
    assert not page.chk_doh.isHidden()
    page.deleteLater()
