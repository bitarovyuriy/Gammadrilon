# -*- coding: utf-8 -*-
"""Поиск известных «перебивателей» цвета (не лезем в чужое управление)."""
from __future__ import annotations

#: префикс имени процесса → человеческое имя утилиты
GAMMA_CONFLICT_PROGRAMS = (
    ("flux", "f.lux"),
    ("lightbulb", "LightBulb"),
    ("redshift", "Redshift"),
    ("sunsetscreen", "SunsetScreen"),
    ("twinkletray", "Twinkle Tray"),
    ("twinkle tray", "Twinkle Tray"),
    ("win10braut", "Windows 10 Brightness"),
)


def gamma_conflict() -> str | None:
    """Имя работающей утилиты, которая тоже управляет цветом/гаммой, или None."""
    try:
        import psutil
    except Exception:  # noqa: BLE001
        return None
    try:
        names = set()
        for proc in psutil.process_iter(["name"]):
            info = getattr(proc, "info", None) or {}
            name = str(info.get("name") or "").lower().replace(" ", "")
            if name:
                names.add(name)
    except Exception:  # noqa: BLE001 — список процессов не должен ронять проверку
        return None
    for prefix, label in GAMMA_CONFLICT_PROGRAMS:
        needle = prefix.lower().replace(" ", "")
        if any(name.startswith(needle) for name in names):
            return label
    return None
