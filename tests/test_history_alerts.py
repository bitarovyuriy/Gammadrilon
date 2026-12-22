# -*- coding: utf-8 -*-
"""История метрик, графики и необязательные пороговые предупреждения."""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import main as gd_main  # noqa: E402,F401 — QT_PLUGIN_PATH
from PyQt5.QtWidgets import QApplication  # noqa: E402
from PyQt5.QtGui import QPixmap  # noqa: E402

import gd_alerts  # noqa: E402
import gd_extra_ui as extra_ui  # noqa: E402
import gd_history  # noqa: E402
import gd_history_ui  # noqa: E402
import gd_i18n as i18n  # noqa: E402
import gd_metrics  # noqa: E402

_APP = QApplication.instance() or QApplication([])


def _clean():
    gd_history.clear()
    gd_alerts.reset()


def _high_cpu_series(start: float, end: float, step: float, temp=95.0):
    t = start
    while t <= end + 1e-6:
        gd_history.record_cpu({"load_pct": 10.0, "temp_c": temp}, ts=t)
        t += step


def test_history_keeps_five_minutes_ignores_missing_and_out_of_order():
    _clean()
    gd_history.record_cpu({"load_pct": 10.0, "temp_c": 55.0}, ts=100.0)
    gd_history.record_cpu({"load_pct": 20.0, "temp_c": 99.0}, ts=90.0)  # старый — мимо
    gd_history.record_gpu({"util": 30.0, "temp": float("nan")}, ts=100.0)
    gd_history.record_gpu(None, ts=101.0)

    assert gd_history.series(gd_history.CPU_LOAD, 100.0) == [(100.0, 10.0)]
    assert gd_history.series(gd_history.CPU_TEMP, 100.0) == [(100.0, 55.0)]
    assert gd_history.series(gd_history.GPU_LOAD, 100.0) == [(100.0, 30.0)]
    assert gd_history.series(gd_history.GPU_TEMP, 100.0) == []

    gd_history.record_cpu({"load_pct": 50.0, "temp_c": 60.0}, ts=401.0)
    assert gd_history.series(gd_history.CPU_LOAD, 401.0) == [(401.0, 50.0)], (
        "точка старше 5 минут должна выпасть")


def test_history_memory_is_bounded_and_recording_is_cheap():
    _clean()
    started = time.perf_counter()
    for index in range(5000):
        gd_history.record_cpu({"load_pct": float(index % 100), "temp_c": 50.0},
                              ts=1000.0 + index * 0.01)
    elapsed = time.perf_counter() - started
    assert elapsed < 1.0, f"запись истории не должна быть тяжёлой: {elapsed:.3f} с"
    assert len(gd_history.series(gd_history.CPU_LOAD, 1000.0 + 49.99)) <= gd_history.MAX_POINTS
    assert len(gd_history.series(gd_history.CPU_TEMP, 1000.0 + 49.99)) <= gd_history.MAX_POINTS


def test_metrics_record_gpu_into_history(monkeypatch):
    _clean()
    try:
        monkeypatch.setattr(gd_metrics, "_state", {"gpu": None})
        monkeypatch.setattr(gd_metrics, "_ts", {"gpu": 0.0})
        monkeypatch.setattr(gd_metrics, "_gpu_miss", 0)
        monkeypatch.setattr(gd_metrics, "_gpu_last_success", 0.0)
        now = time.monotonic()
        gd_metrics._record_gpu({"temp": 61.0, "util": 42.0}, now)
        assert gd_history.latest(gd_history.GPU_TEMP) == (now, 61.0)
        assert gd_history.latest(gd_history.GPU_LOAD) == (now, 42.0)

        monkeypatch.setattr(gd_metrics, "_gpu_last_success", now + 10)
        gd_metrics._record_gpu({"temp": 99.0, "util": 99.0}, now)
        assert gd_history.latest(gd_history.GPU_TEMP) == (now, 61.0), (
            "опоздавший старый замер не должен попадать в историю")
    finally:
        _clean()


def test_alert_needs_sustained_threshold_and_ignores_missing_sensor():
    _clean()
    settings = {"alerts_enabled": True, "alerts_cpu_temp": 90, "alerts_cpu_load": 95,
                "alerts_gpu_temp": 85, "alerts_gpu_load": 95,
                "alerts_sustain_sec": 60, "alerts_cooldown_sec": 900}
    assert gd_alerts.check(settings, now=1000.0) == [], "без датчиков/истории — тишина"

    gd_history.record_cpu({"load_pct": 10, "temp_c": 70}, ts=930.0)
    _high_cpu_series(940.0, 990.0, 10.0, temp=95.0)
    assert gd_alerts.check(settings, now=1000.0) == [], "окно начиналось с 70 °C — не длительно"

    _high_cpu_series(940.0, 1000.0, 10.0, temp=95.0)
    alerts = gd_alerts.check(settings, now=1001.0)
    assert [a["metric"] for a in alerts] == ["cpu_temp"]
    assert alerts[0]["threshold"] == 90.0 and alerts[0]["value"] == 95.0

    # свежие высокие замеры, но cooldown ещё не прошёл — повтора нет
    _high_cpu_series(1000.0, 1040.0, 10.0, temp=95.0)
    assert gd_alerts.check(settings, now=1041.0) == []
    assert gd_alerts.check({**settings, "alerts_enabled": False}, now=2000.0) == []


def test_alert_repeats_after_cooldown_and_works_for_gpu_load():
    _clean()
    settings = {"alerts_enabled": True, "alerts_cpu_temp": 90, "alerts_gpu_temp": 85,
                "alerts_cpu_load": 95, "alerts_gpu_load": 95,
                "alerts_sustain_sec": 60, "alerts_cooldown_sec": 900}
    t = 2000.0
    while t <= 2060.0:
        gd_history.record_gpu({"util": 99.0, "temp": None}, ts=t)
        t += 5.0
    first = gd_alerts.check(settings, now=2061.0)
    assert [a["metric"] for a in first] == ["gpu_load"]  # температуры нет — не выдумана

    t = 3000.0
    while t <= 3060.0:
        gd_history.record_gpu({"util": 99.0, "temp": None}, ts=t)
        t += 5.0
    second = gd_alerts.check(settings, now=3061.0)
    assert [a["metric"] for a in second] == ["gpu_load"]
    assert second[0]["value"] == 99.0


def test_alert_does_not_fire_on_dropped_temperature_or_stale_samples():
    _clean()
    settings = {"alerts_enabled": True, "alerts_cpu_temp": 90,
                "alerts_sustain_sec": 60, "alerts_cooldown_sec": 900}
    for t in range(50):
        # 50 секунд выше, затем сброс — длительного превышения нет
        gd_history.record_cpu({"temp_c": 95.0 if t < 50 else 70.0}, ts=100.0 + t)
    gd_history.record_cpu({"temp_c": 70.0}, ts=150.0)
    assert gd_alerts.check(settings, now=151.0) == []

    _clean()
    _high_cpu_series(1000.0, 1060.0, 10.0, temp=96.0)
    assert gd_alerts.check(settings, now=1180.0) == [], (
        "замеры старше MAX_SAMPLE_AGE не должны слать тревогу")


def test_alert_settings_are_clamped_and_ui_persists_them(monkeypatch, tmp_path):
    normalized = gd_alerts.settings_values({
        "alerts_enabled": True, "alerts_cpu_temp": 500, "alerts_sustain_sec": 1,
        "alerts_cooldown_sec": 999999,
    })
    assert normalized["cpu_temp"] == 115 and normalized["sustain_sec"] == 5
    assert normalized["cooldown_sec"] == 3600

    monkeypatch.setattr(extra_ui.gd_extra, "timer_ms", lambda: 15.6)
    monkeypatch.setattr(extra_ui.gd_paths, "mode_note", lambda: "")
    monkeypatch.setattr(extra_ui.gd_profiles, "quiet_path",
                        lambda: tmp_path / "quiet_hour.json")
    host = NS(config={"settings": {}}, save_settings=Mock())
    panel = extra_ui.ExtraPanel(host=host)
    assert not panel.chk_alerts.isChecked()
    assert panel.spin_alert_cpu_temp.value() == 90
    panel.chk_alerts.setChecked(True)
    panel.spin_alert_sustain.setValue(45)
    panel.spin_alert_cooldown.setValue(5)
    saved = host.config["settings"]
    assert saved["alerts_enabled"] is True
    assert saved["alerts_sustain_sec"] == 45 and saved["alerts_cooldown_sec"] == 300
    assert host.save_settings.called
    panel.deleteLater()


def test_main_alert_notification_uses_tray_when_hidden_and_toast_when_visible(monkeypatch):
    alert = {"metric": "cpu_temp", "value": 96.0, "threshold": 90.0, "sustain_sec": 60}
    hidden = NS(isVisible=Mock(return_value=False), tray=NS(showMessage=Mock()))
    gd_main.MainWindow._show_metric_alert(hidden, alert)
    args = hidden.tray.showMessage.call_args.args
    assert args[0] == i18n.t("Gammadrilon: предупреждение")
    assert "96" in args[1] and "90" in args[1] and "60" in args[1]

    import gd_toast

    toasted = Mock()
    monkeypatch.setattr(gd_toast, "show_toast", toasted)
    visible = NS(isVisible=Mock(return_value=True), tray=NS(showMessage=Mock()))
    gd_main.MainWindow._show_metric_alert(visible, alert)
    toasted.assert_called_once()
    assert toasted.call_args.args[1] == "warn"


def test_chart_draws_empty_and_short_history_without_crash():
    _clean()
    chart = gd_history_ui.HistoryChart(gd_history.CPU_TEMP, 110.0)
    chart.resize(220, 48)
    pix = chart.grab()
    assert isinstance(pix, QPixmap) and not pix.isNull()
    gd_history.record_cpu({"temp_c": 55.0}, ts=time.monotonic() - 30.0)
    gd_history.record_cpu({"temp_c": 61.0}, ts=time.monotonic())
    chart.refresh()
    assert not chart.grab().isNull()
    chart.deleteLater()
