# -*- coding: utf-8 -*-
"""Сгенерировать build_info.json — единый номер сборки для всех артефактов.

Запуск: python tools/make_build_info.py [output] [--build-id ID]
Версия берётся из APP_VERSION в main.py, коммит — из git, время — UTC.
Один вызов на релиз: build_release.ps1 кладёт файл в exe/zip/установщик и
проверяет, что все они сообщают один и тот же build_id.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT = ROOT / "build" / "build_info.json"


def app_version(source: Path | None = None) -> str:
    text = (source or ROOT / "main.py").read_text(encoding="utf-8", errors="replace")
    match = re.search(r'^APP_VERSION\s*=\s*"([^"]+)"', text, re.M)
    if not match:
        raise SystemExit("в main.py не найден APP_VERSION")
    return match.group(1)


def _git(*args: str) -> str:
    try:
        result = subprocess.run(
            ["git", *args], cwd=str(ROOT), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=15)
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def git_info() -> tuple[str, bool]:
    commit = _git("rev-parse", "--short=12", "HEAD")
    dirty = bool(_git("status", "--porcelain"))
    return commit or "unknown", dirty


def make_build_id(version: str, commit: str, dirty: bool,
                  now: datetime.datetime | None = None) -> str:
    stamp = (now or datetime.datetime.now(datetime.timezone.utc)).strftime("%Y%m%d-%H%M%S")
    suffix = ".dirty" if dirty else ""
    return f"{version}+{stamp}.g{commit}{suffix}"


def build_state(now: datetime.datetime | None = None,
                build_id: str | None = None) -> dict:
    version = app_version()
    commit, dirty = git_info()
    moment = now or datetime.datetime.now(datetime.timezone.utc)
    chosen = str(build_id or os.environ.get("GD_BUILD_ID") or "").strip()
    if not chosen:
        chosen = make_build_id(version, commit, dirty, moment)
    return {
        "format": 1,
        "app_version": version,
        "build_id": chosen,
        "git_commit": commit,
        "dirty": dirty,
        "built_at": moment.replace(microsecond=0).isoformat().replace("+00:00", "Z"),
    }


def write_build_info(output: Path | None = None, build_id: str | None = None) -> dict:
    target = Path(output) if output else DEFAULT_OUTPUT
    state = build_state(build_id=build_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n",
                      encoding="utf-8")
    return state


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="build_info.json для релиза Gammadrilon")
    parser.add_argument("output", nargs="?", default=str(DEFAULT_OUTPUT))
    parser.add_argument("--build-id", default="")
    args = parser.parse_args(argv)
    state = write_build_info(Path(args.output), args.build_id or None)
    print(f"сборка: {state['build_id']} -> {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
