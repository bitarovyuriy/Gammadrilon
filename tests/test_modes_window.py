"""Qt и воркеры запускаются отдельно от процесса pytest."""
import os
from pathlib import Path
import subprocess
import sys


def test_modes_window(tmp_path):
    script = Path(__file__).with_name("modes_check.py")
    env = dict(os.environ, GD_QUIET="1", PYTHONUTF8="1", TEMP=str(tmp_path), TMP=str(tmp_path), TMPDIR=str(tmp_path))
    r = subprocess.run([sys.executable, "-B", str(script)], env=env, capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=60)
    assert r.returncode == 0 and "MODE WINDOW OK" in r.stdout, (r.stdout + r.stderr)[-3000:]
