# -*- coding: utf-8 -*-
"""Сверка фактических параметров после сна с тем, что применило приложение.

Никаких записей: модуль только читает/сравнивает. Решение, что показать и
возвращать ли значение, принимает окно; при расхождении из-за другой утилиты
оно объясняет причину и не запускает повторную борьбу за настройку.
"""
from __future__ import annotations


def gamma_state(controller, values, tolerance: float) -> str:
    """``same`` / ``changed`` / ``unknown`` для фактической таблицы гаммы."""
    if controller is None or not values or len(values) < 5:
        return "unknown"
    try:
        actual = controller.read_current()
    except Exception:  # noqa: BLE001
        return "unknown"
    if actual is None:
        return "unknown"
    try:
        b, c, g, t, shadow = values
        target = controller.build_ramp(b, c, g, t, shadow / 400.0)
        diff = float(controller.ramp_max_diff(actual, target))
    except Exception:  # noqa: BLE001
        return "unknown"
    return "same" if diff <= float(tolerance) else "changed"


def power_drift(snapshot: dict | None, expected_profile: str | None = None) -> dict:
    """Расхождения питания CPU: пустой словарь — всё совпало/нечего сверять.

    Ключ ``scheme`` — активна не наша схема/профиль; остальные ключи — имена
    параметров схемы (``max_state``, ``boost_mode``, ``epp``, ``cool_policy``),
    значение — ``(ожидалось, сейчас AC, сейчас DC)``.
    """
    if not isinstance(snapshot, dict):
        return {}
    result: dict = {}
    active = snapshot.get("active_scheme")
    clone = snapshot.get("clone_scheme")
    profile = snapshot.get("profile")
    if expected_profile and profile != expected_profile:
        result["scheme"] = (expected_profile, profile, active)
    elif active and clone and str(active).upper() != str(clone).upper():
        result["scheme"] = (str(clone), profile, active)
    applied = snapshot.get("applied_values")
    current = snapshot.get("values")
    if isinstance(applied, dict) and isinstance(current, dict):
        for key, expected in applied.items():
            block = current.get(key)
            ac = block.get("ac") if isinstance(block, dict) else None
            dc = block.get("dc") if isinstance(block, dict) else None
            if ac != expected or dc != expected:
                result[key] = (expected, ac, dc)
    return result


def gpu_drift(plan, actual) -> bool | None:
    """Изменился ли фактический лимит GPU относительно сохранённого плана.

    ``None`` — плана нет или драйвер не ответил: тревожить нечем.
    """
    if plan is None or actual is None:
        return None
    try:
        return abs(float(actual) - float(plan)) >= 1.0
    except (TypeError, ValueError):
        return None
