# -*- coding: utf-8 -*-
"""Необязательные предупреждения по длительному превышению порогов.

Пороги и время удержания живут в ``settings.alerts_*`` (по умолчанию
выключено). Движок без Qt: проверяет историю ``gd_history`` и возвращает
сработавшие метрики; частоту ограничивает cooldown на метрику.
"""
from __future__ import annotations

import time

import gd_history

#: ключ метрики → (серия истории, ключ порога, порог по умолчанию, единица)
METRICS: dict[str, tuple[str, str, float, str]] = {
    "cpu_temp": (gd_history.CPU_TEMP, "alerts_cpu_temp", 90.0, "°C"),
    "gpu_temp": (gd_history.GPU_TEMP, "alerts_gpu_temp", 85.0, "°C"),
    "cpu_load": (gd_history.CPU_LOAD, "alerts_cpu_load", 95.0, "%"),
    "gpu_load": (gd_history.GPU_LOAD, "alerts_gpu_load", 95.0, "%"),
}

SUSTAIN_DEFAULT = 60
COOLDOWN_DEFAULT = 900
#: запас на дрожание таймера: замер раз в 5–20 с не должен срывать «держится N с»
SPAN_TOLERANCE = 1.0
#: если свежих замеров нет дольше этого, предупреждать не о чем (GPU в трее 20 с)
MAX_SAMPLE_AGE = 25.0

#: время последнего срабатывания по метрике (monotonic)
_fired: dict[str, float] = {}


def reset() -> None:
    _fired.clear()


def _clamp_int(value, default: int, minimum: int, maximum: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = default
    return max(minimum, min(maximum, number))


def settings_values(settings: dict | None) -> dict:
    """Нормализованные значения настроек (для UI и проверки)."""
    data = settings if isinstance(settings, dict) else {}
    return {
        "enabled": bool(data.get("alerts_enabled", False)),
        "cpu_temp": _clamp_int(data.get("alerts_cpu_temp"), 90, 40, 115),
        "gpu_temp": _clamp_int(data.get("alerts_gpu_temp"), 85, 40, 115),
        "cpu_load": _clamp_int(data.get("alerts_cpu_load"), 95, 50, 100),
        "gpu_load": _clamp_int(data.get("alerts_gpu_load"), 95, 50, 100),
        "sustain_sec": _clamp_int(data.get("alerts_sustain_sec"), SUSTAIN_DEFAULT, 5, 600),
        "cooldown_sec": _clamp_int(data.get("alerts_cooldown_sec"), COOLDOWN_DEFAULT, 60, 3600),
    }


def check(settings: dict | None, now: float | None = None) -> list[dict]:
    """Проверить историю; вернуть сработавшие предупреждения.

    Метрика срабатывает, только если *все* замеры за последние
    ``sustain_sec`` секунд не ниже порога и история покрывает этот срок.
    Нет датчика/истории — нет предупреждения. После срабатывания метрика
    молчит ``cooldown_sec`` секунд.
    """
    cfg = settings_values(settings)
    if not cfg["enabled"]:
        return []
    current = time.monotonic() if now is None else float(now)
    sustain = cfg["sustain_sec"]
    cooldown = cfg["cooldown_sec"]
    alerts: list[dict] = []
    thresholds = {
        "cpu_temp": cfg["cpu_temp"],
        "gpu_temp": cfg["gpu_temp"],
        "cpu_load": cfg["cpu_load"],
        "gpu_load": cfg["gpu_load"],
    }
    for metric, (_series_name, _key, _default, unit) in METRICS.items():
        threshold = float(thresholds[metric])
        points = gd_history.series(METRICS[metric][0], current)
        if not points:
            continue
        latest_ts = points[-1][0]
        if current - latest_ts > MAX_SAMPLE_AGE:
            continue           # датчик замолчал — не тревожим по старому замеру
        # Окно замыкаем на последнем замере: если датчик перестал отвечать,
        # старое «высокое» значение не должно до бесконечности слать тревоги.
        start = latest_ts - float(sustain)
        window = [(ts, value) for ts, value in points
                  if start - 1e-6 <= ts <= latest_ts]
        if len(window) < 2:
            continue
        if latest_ts - window[0][0] < float(sustain) - SPAN_TOLERANCE:
            continue
        if any(value < threshold for _ts, value in window):
            continue
        last = _fired.get(metric)
        if last is not None and current - last < cooldown:
            continue
        _fired[metric] = current
        alerts.append({
            "metric": metric,
            "value": window[-1][1],
            "threshold": threshold,
            "sustain_sec": sustain,
            "unit": unit,
        })
    return alerts
