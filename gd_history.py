# -*- coding: utf-8 -*-
"""История живых метрик за последние минуты (без Qt).

Сборщик ``gd_metrics`` кладёт сюда удачные замеры CPU и GPU; UI рисует
графики из этой истории, а ``gd_alerts`` проверяет длительное превышение
порогов. Записи только в памяти процесса: на диск история не пишется.
"""
from __future__ import annotations

import math
import threading
import time

#: глубина истории — 5 минут
HISTORY_SECONDS = 300.0
#: жёсткий предел точек на серию: даже при частом ручном обновлении не течь
MAX_POINTS = 1800

#: имена серий
CPU_LOAD = "cpu_load"
CPU_TEMP = "cpu_temp"
GPU_LOAD = "gpu_load"
GPU_TEMP = "gpu_temp"
_ALL = (CPU_LOAD, CPU_TEMP, GPU_LOAD, GPU_TEMP)

_lock = threading.Lock()
_data: dict[str, list[tuple[float, float]]] = {name: [] for name in _ALL}


def _number(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _append(name: str, ts: float, value) -> None:
    number = _number(value)
    if number is None:
        return
    ts = float(ts)
    with _lock:
        points = _data.setdefault(name, [])
        # монотонность: опоздавший старый замер не должен ломать график
        if points and ts < points[-1][0]:
            return
        points.append((ts, number))
        cutoff = ts - HISTORY_SECONDS
        if len(points) > MAX_POINTS:
            del points[:-MAX_POINTS]
        if points and points[0][0] < cutoff:
            drop = 0
            while drop < len(points) and points[drop][0] < cutoff:
                drop += 1
            del points[:drop]


def record_cpu(sample: dict, ts: float | None = None) -> None:
    """Записать замер CPU: загрузка (%) и температура (°C), если есть."""
    if not isinstance(sample, dict):
        return
    now = time.monotonic() if ts is None else float(ts)
    _append(CPU_LOAD, now, sample.get("load_pct"))
    _append(CPU_TEMP, now, sample.get("temp_c"))


def record_gpu(state: dict | None, ts: float | None = None) -> None:
    """Записать замер GPU: util (%) и temperature (°C), если драйвер отдал."""
    if not isinstance(state, dict):
        return
    now = time.monotonic() if ts is None else float(ts)
    _append(GPU_LOAD, now, state.get("util"))
    _append(GPU_TEMP, now, state.get("temp"))


def series(name: str, now: float | None = None) -> list[tuple[float, float]]:
    """Точки серии (время, значение) за последние 5 минут — копия."""
    current = time.monotonic() if now is None else float(now)
    cutoff = current - HISTORY_SECONDS
    with _lock:
        points = list(_data.get(name, ()))
    return [(ts, value) for ts, value in points if ts >= cutoff]


def snapshot() -> dict[str, list[tuple[float, float]]]:
    """Все серии разом (для тестов и отрисовки)."""
    now = time.monotonic()
    return {name: series(name, now) for name in _ALL}


def latest(name: str) -> tuple[float, float] | None:
    points = series(name)
    return points[-1] if points else None


def clear() -> None:
    """Сбросить историю (тесты/ручной сброс)."""
    with _lock:
        for name in _ALL:
            _data[name].clear()
