# -*- coding: utf-8 -*-
"""Временная пауза автоматики: правила и автопрофили не переключают параметры.

Пауза не выключает и не меняет сами правила/автопрофили и не откатывает уже
применённые настройки: она лишь запрещает новые срабатывания до срока.
Хранится в ``settings["automation_paused_until"]`` как unix-время; ``0`` — идёт.
"""
from __future__ import annotations

import math
import time

SETTING_KEY = "automation_paused_until"


def until(config: dict) -> float:
    settings = config.get("settings") if isinstance(config, dict) else None
    value = settings.get(SETTING_KEY) if isinstance(settings, dict) else 0
    try:
        return max(0.0, float(value or 0))
    except (TypeError, ValueError):
        return 0.0


def paused(config: dict, now: float | None = None) -> bool:
    return until(config) > (time.time() if now is None else float(now))


def remaining(config: dict, now: float | None = None) -> int:
    delta = until(config) - (time.time() if now is None else float(now))
    return max(0, int(math.ceil(delta))) if delta > 0 else 0


def start(config: dict, minutes: float, now: float | None = None) -> float:
    minutes = float(minutes)
    if minutes <= 0:
        raise ValueError("pause minutes must be positive")
    settings = config.setdefault("settings", {})
    stamp = (time.time() if now is None else float(now)) + minutes * 60.0
    settings[SETTING_KEY] = stamp
    return stamp


def resume(config: dict) -> None:
    if isinstance(config, dict):
        settings = config.setdefault("settings", {})
        settings[SETTING_KEY] = 0
