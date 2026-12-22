# -*- coding: utf-8 -*-
"""Номер сборки, вшитый в exe (build_info.json рядом в _internal/внутри onefile)."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

DEV_BUILD_ID = "dev"


def _read(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def build_info() -> dict:
    """Сведения о сборке. В исходниках — ``dev``, если не задан GD_BUILD_ID."""
    env_id = str(os.environ.get("GD_BUILD_ID") or "").strip()
    if env_id:
        return {"format": 1, "app_version": "", "build_id": env_id, "source": "env"}
    if getattr(sys, "frozen", False):
        candidates = []
        meipass = getattr(sys, "_MEIPASS", "")
        if meipass:
            candidates.append(Path(meipass) / "build_info.json")
        try:
            candidates.append(Path(sys.executable).resolve().parent / "build_info.json")
            candidates.append(Path(sys.executable).resolve().parent / "_internal" / "build_info.json")
        except OSError:
            pass
        for candidate in candidates:
            info = _read(candidate)
            if info and str(info.get("build_id") or "").strip():
                return info
    return {"format": 1, "app_version": "", "build_id": DEV_BUILD_ID, "source": "dev"}


def build_id() -> str:
    return str(build_info().get("build_id") or DEV_BUILD_ID).strip() or DEV_BUILD_ID
