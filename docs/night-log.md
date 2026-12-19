# Журнал ночной смены — 19.12.2026

Формат записи: время MSK — коммит — что сделано/почему — файлы — чем проверено.

## 03:10 — базовая линия (ветка main, ecb171a, v3.6.6)

- `./.venv/Scripts/ruff.exe check .` — чисто.
- `./.venv/Scripts/python.exe -m pytest` — 656 passed, 1 skipped (52 с).
- `tools/pages_check.py` — ок (ru, `--lang en`, `--no-sensors`).
- `tools/utils_check.py` — ок (ru, `--lang en`).
- `tools/lang_check.py` — ок.
- `tools/a11y_check.py` — ок.

Границы и план смены: `docs/roadmap-night.md`, `docs/night-brief.md`.
