# -*- coding: utf-8 -*-
"""Прогон матрицы главного экрана отдельными процессами (100% и 150%)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "tests" / "dashboard_layout_check.py"


def _run(scale: str) -> dict:
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "QT_SCALE_FACTOR": scale}
    proc = subprocess.run([sys.executable, str(SCRIPT)], cwd=str(ROOT), env=env,
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, (proc.stdout[-3000:], proc.stderr[-2000:])
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_dashboard_matrix_100_and_150_percent():
    for scale in ("1", "1.5"):
        result = _run(scale)
        assert result["ok"] is True, result["violations"][:10]
        assert result["violations"] == []
        assert result["file_kept"] is True
        assert result["checks"], "матрица должна была прогнать окна и темы"
        assert any(c["layout"] == "saved_user" for c in result["checks"])
        assert any(c["layout"] == "all_tiles_short" for c in result["checks"])
        assert {c["theme"] for c in result["checks"]} == {"dark", "light"}
        assert {c["width"] for c in result["checks"]} == {720, 1280}
