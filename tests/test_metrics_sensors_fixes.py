# -*- coding: utf-8 -*-
"""Регрессии метрик и сенсоров: DNS-кэш, потеря пробуждения, гонка start, stale CPU/сенсоры."""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import gd_metrics  # noqa: E402
import gd_sensors  # noqa: E402


# -- общие заглушки ----------------------------------------------------------

_SENSOR_EMPTY = {"cpu": None, "cpu_max": None, "vrm": None, "board": [],
                 "ok": False, "error": ""}


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch):
    """Чистое состояние обоих модулей до и после каждого теста."""
    c = gd_metrics
    saved = {
        "_state": c._state, "_ts": c._ts, "_thread": c._thread,
        "_wake": c._wake, "_activity": c._activity, "_closing": c._closing,
        "_dns_request": c._dns_request, "_gpu_miss": c._gpu_miss,
        "_gpu_last_success": c._gpu_last_success, "_cpu_miss": getattr(c, "_cpu_miss", 0),
        "_cpu_last_success": getattr(c, "_cpu_last_success", 0.0),
    }
    c._state = {"cpu": None, "ram": None, "gpu": None, "dns": None}
    c._ts = {"cpu": 0.0, "gpu": 0.0, "dns": 0.0}
    c._thread = None
    c._wake = threading.Event()
    c._activity = {"visible": True, "gpu_focus": False}
    c._closing = False
    c._dns_request = False
    c._gpu_miss = 0
    c._gpu_last_success = 0.0
    c._cpu_miss = 0
    c._cpu_last_success = 0.0
    c._stop.clear()

    saved_last_good = gd_sensors._last_good
    saved_last_good_ts = getattr(gd_sensors, "_last_good_ts", 0.0)
    gd_sensors._last_good = dict(_SENSOR_EMPTY)
    gd_sensors._last_good_ts = 0.0
    gd_sensors.set_vrm_channel(0)
    yield
    t = c._thread
    if t is not None and t.is_alive():
        c._stop.set()
        c._wake.set()
        t.join(2.0)
    for name, value in saved.items():
        setattr(c, name, value)
    gd_sensors._last_good = saved_last_good
    gd_sensors._last_good_ts = saved_last_good_ts
    gd_sensors.set_vrm_channel(0)


class _LoopWake:
    """Event-обёртка для одного прохода _loop: wait останавливает цикл."""

    def __init__(self, on_clear=None):
        self._event = threading.Event()
        self._on_clear = on_clear

    def set(self):
        self._event.set()

    def clear(self):
        if self._on_clear is not None:
            callback, self._on_clear = self._on_clear, None
            callback()
        self._event.clear()

    def is_set(self):
        return self._event.is_set()

    def wait(self, timeout=None):
        gd_metrics._stop.set()
        return True


def _put_sensor(tmp_path, monkeypatch, payload, age=0.0):
    path = tmp_path / "sensors.json"
    path.write_text(payload if isinstance(payload, str) else json.dumps(payload),
                    encoding="utf-8")
    if age:
        old = time.time() - age
        os.utime(path, (old, old))
    monkeypatch.setattr(gd_sensors, "sample_path", lambda: path)
    return path


def _raw_sensors():
    """CpuSensors без PDH: нужен только путь sample() с температурами."""
    sensors = object.__new__(gd_sensors.CpuSensors)
    sensors._ok = False
    return sensors


# -- 1. DNS-кэш не затирается сбоем -----------------------------------------


@pytest.mark.parametrize("failure", ["empty", "raise", "no_iface"])
def test_dns_failure_keeps_cache_and_age(monkeypatch, failure):
    import gd_dns

    c = gd_metrics
    now = time.monotonic()
    cached = {"iface": "Ethernet", "mode": "static", "servers": ["1.1.1.1"]}
    old_ts = now - 100.0
    c._state["dns"] = dict(cached)
    c._ts["dns"] = old_ts
    c._ts["cpu"] = now
    c._ts["gpu"] = now

    if failure == "raise":
        def fake_state(*_args, **_kwargs):
            raise RuntimeError("netsh упал")
    elif failure == "empty":
        def fake_state(*_args, **_kwargs):
            return {"mode": None, "servers": []}
    else:
        def fake_state(*_args, **_kwargs):
            return {"iface": "Ethernet", "mode": None, "servers": []}
    monkeypatch.setattr(gd_dns, "current_state", fake_state)
    monkeypatch.setattr(c, "_wake", _LoopWake())

    c.request_dns()
    c._loop()

    assert c._state["dns"] == cached
    assert c._ts["dns"] == old_ts
    age = c.dns_age()
    assert age is not None and age >= 90.0


def test_dns_success_updates_cache_and_timestamp(monkeypatch):
    import gd_dns

    c = gd_metrics
    now = time.monotonic()
    fresh = {"iface": "Ethernet", "mode": "static", "servers": ["9.9.9.9"]}
    old_ts = now - 100.0
    c._state["dns"] = {"iface": "Ethernet", "mode": "static", "servers": ["1.1.1.1"]}
    c._ts["dns"] = old_ts
    c._ts["cpu"] = now
    c._ts["gpu"] = now
    monkeypatch.setattr(gd_dns, "current_state", lambda *_a, **_k: dict(fresh))
    monkeypatch.setattr(c, "_wake", _LoopWake())

    c.request_dns()
    c._loop()

    assert c._state["dns"] == fresh
    assert c._ts["dns"] > old_ts


# -- 2. request_dns не теряется между чтением флага и clear ----------------
# (3 тоже ниже: гонка start)


def test_dns_request_racing_with_wake_clear_is_not_lost(monkeypatch):
    import gd_dns

    c = gd_metrics
    now = time.monotonic()
    c._ts["cpu"] = now
    c._ts["gpu"] = now
    calls = []
    new_state = {"iface": "Ethernet", "mode": "static", "servers": ["77.88.8.8"]}

    def fake_state(*_args, **_kwargs):
        calls.append(1)
        return dict(new_state)

    monkeypatch.setattr(gd_dns, "current_state", fake_state)
    # Оркестрованная гонка: request_dns приходит ровно перед _wake.clear(),
    # который в старом коде стоял уже после чтения _dns_request.
    monkeypatch.setattr(c, "_wake", _LoopWake(on_clear=c.request_dns))

    c._loop()

    assert calls == [1]
    assert c._state["dns"] == new_state


# -- 3. start() идемпотентен под гонкой потоков ------------------------------


def test_start_is_idempotent_under_concurrent_calls(monkeypatch):
    c = gd_metrics
    real_thread = threading.Thread
    barrier = threading.Barrier(2)
    started = threading.Event()
    created = []

    def fake_loop():
        started.set()
        c._stop.wait(2.0)

    class SlowThread(real_thread):
        def __init__(self, *args, **kwargs):
            time.sleep(0.15)   # расширяем окно гонки старого кода
            super().__init__(*args, **kwargs)
            created.append(self)

    monkeypatch.setattr(c, "_loop", fake_loop)
    monkeypatch.setattr(c.threading, "Thread", SlowThread)

    errors = []

    def call_start():
        try:
            barrier.wait(timeout=2.0)
            c.start()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    callers = [real_thread(target=call_start) for _ in range(2)]
    for thread in callers:
        thread.start()
    for thread in callers:
        thread.join(3.0)

    try:
        assert not errors
        assert len(created) == 1
        assert started.wait(1.0)
    finally:
        c._stop.set()
        c._wake.set()
        if c._thread is not None:
            c._thread.join(2.0)


# -- 4. CPU: сбой не делает старые данные свежими ---------------------------


class _RaisingSensors:
    def sample(self):
        raise RuntimeError("PDH сломался")

    def close(self):
        pass


class _GoodSensors:
    def __init__(self):
        self.closed = False

    def sample(self):
        return {"mhz": 4000.0, "perf_pct": 100.0, "load_pct": 12.0,
                "temp_c": 50.0, "vrm_c": None}

    def close(self):
        self.closed = True


def test_cpu_failure_keeps_old_state_and_timestamp(monkeypatch):
    c = gd_metrics
    old_cpu = {"mhz": 3200.0, "perf_pct": 80.0, "load_pct": 10.0,
               "temp_c": 60.0, "vrm_c": None}
    now = time.monotonic()
    old_ts = now - 100.0
    c._ts["cpu"] = old_ts
    c._ts["gpu"] = now
    c._state["cpu"] = dict(old_cpu)
    c._state["ram"] = 40.0

    monkeypatch.setattr(gd_sensors, "CpuSensors", _RaisingSensors)
    monkeypatch.setattr(gd_sensors, "ram_usage", lambda: 41.0)
    monkeypatch.setattr(c, "_wake", _LoopWake())
    monkeypatch.setattr(c, "start", lambda: None)   # snapshot() не поднимает поток

    c._loop()

    assert c._state["cpu"] == old_cpu
    assert c._state["ram"] == 41.0
    assert c._ts["cpu"] == old_ts
    assert c._cpu_miss == 1
    snap = c.snapshot()
    assert snap["cpu"] == old_cpu
    assert snap["ts"]["cpu"] == old_ts
    assert "cpu" in snap and "ts" in snap


def test_cpu_stale_is_marked_after_miss_limit(monkeypatch):
    c = gd_metrics
    now = time.monotonic()
    c._ts["cpu"] = now - 100.0
    c._ts["gpu"] = now
    c._state["cpu"] = {"mhz": 3200.0, "perf_pct": 80.0, "load_pct": 10.0,
                       "temp_c": 60.0, "vrm_c": None}

    monkeypatch.setattr(gd_sensors, "CpuSensors", _RaisingSensors)
    monkeypatch.setattr(gd_sensors, "ram_usage", lambda: 40.0)
    monkeypatch.setattr(c, "_wake", _LoopWake())
    monkeypatch.setattr(c, "start", lambda: None)

    for _ in range(c.CPU_MISS_LIMIT):
        c._stop.clear()
        c._loop()

    snap = c.snapshot()
    assert snap["cpu"] is None
    assert snap["ts"]["cpu"] == now - 100.0
    assert c.cpu_status()["stale"] is True


def test_ram_failure_does_not_discard_fresh_cpu_sample(monkeypatch):
    c = gd_metrics
    now = time.monotonic()
    old_ts = now - 100.0
    c._ts["cpu"] = old_ts
    c._ts["gpu"] = now
    c._state["ram"] = 42.0

    monkeypatch.setattr(gd_sensors, "CpuSensors", _GoodSensors)

    def broken_ram():
        raise RuntimeError("psutil сломался")

    monkeypatch.setattr(gd_sensors, "ram_usage", broken_ram)
    monkeypatch.setattr(c, "_wake", _LoopWake())

    c._loop()

    assert c._state["cpu"]["mhz"] == 4000.0
    assert c._ts["cpu"] > old_ts
    assert c._state["ram"] == 42.0      # старую RAM не стираем из-за исключения
    assert c._cpu_miss == 0


# -- 5. Сенсоры: старый файл/ошибка не выдают температуры за живые ----------


def test_stale_sensor_file_is_not_ok_and_sample_hides_temps(tmp_path, monkeypatch):
    _put_sensor(tmp_path, monkeypatch,
                {"ok": True, "cpu": 70.0, "cpu_max": 75.0, "vrm": None,
                 "board": ["Temperature #1=50"]},
                age=gd_sensors.SAMPLE_FRESH + 1.0)

    data = gd_sensors.read()
    assert data["ok"] is False
    assert data["cpu"] == 70.0        # значение храним, но помечаем неактуальным
    assert gd_sensors.board_channels() == []

    sample = _raw_sensors().sample()
    assert sample["temp_c"] is None
    assert sample["vrm_c"] is None


def test_error_sample_keeps_values_but_sample_hides_temps(tmp_path, monkeypatch):
    _put_sensor(tmp_path, monkeypatch, {"ok": True, "cpu": 55.0, "vrm": 61.0,
                                        "board": ["Temperature #1=40"]})
    assert gd_sensors.read()["ok"] is True

    _put_sensor(tmp_path, monkeypatch, {"ok": False, "error": "драйвер PawnIO не установлен"})
    data = gd_sensors.read()
    assert data["ok"] is False
    assert "PawnIO" in data["error"]
    assert data["cpu"] == 55.0

    sample = _raw_sensors().sample()
    assert sample["temp_c"] is None
    assert sample["vrm_c"] is None


def test_read_failure_marks_aged_last_good_stale(tmp_path, monkeypatch):
    gd_sensors._last_good = {"cpu": 64.0, "cpu_max": 70.0, "vrm": None,
                             "board": [], "ok": True, "error": ""}
    gd_sensors._last_good_ts = time.time() - (gd_sensors.SAMPLE_FRESH + 1.0)
    monkeypatch.setattr(gd_sensors, "sample_path", lambda: tmp_path / "нет.json")

    data = gd_sensors.read()
    assert data["ok"] is False
    assert data["cpu"] == 64.0
    assert _raw_sensors().sample()["temp_c"] is None


def test_fresh_sensor_sample_still_live(tmp_path, monkeypatch):
    _put_sensor(tmp_path, monkeypatch, {"ok": True, "cpu": 61.5, "vrm": 65.0, "board": []})

    data = gd_sensors.read()
    assert data["ok"] is True
    sample = _raw_sensors().sample()
    assert sample["temp_c"] == 61.5
    assert sample["vrm_c"] == 65.0


def test_old_probe_cannot_replace_verified_limit_while_switching_modes(monkeypatch):
    monkeypatch.setattr(gd_metrics, "start", lambda: None)
    gd_metrics._record_gpu({"pl": 150}, 3.0)
    gd_metrics._record_gpu({"pl": 220}, 2.0)   # опрос начался до применения
    assert gd_metrics.gpu() == {"pl": 150}
    gd_metrics._record_gpu({"pl": 210}, 4.0)   # более новое ручное изменение видно
    assert gd_metrics.gpu() == {"pl": 210}
