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

## 03:32 — `4fa7526` — запись JSON с некорректным Unicode

Одиночный суррогат в импортируемых данных вызывал UnicodeEncodeError и оставлял временный файл. `gd_state.py` возвращает отказ и очищает временный файл, исходный JSON не заменяется. Регрессия: `tests/test_state_concurrency.py`, до исправления падала с UnicodeEncodeError; после — 3 теста прошли. `ruff check .` и полный `pytest -q` — код 0.

## 03:35 — `8b2a7b6` — параллельная запись журнала

Обрезка журнала могла заменить файл устаревшим снимком и стереть новую запись другого потока. В `gd_journal.py` запись с обрезкой и очистка синхронизированы внутри процесса. `tests/test_journal_concurrency.py`: до правки потеря четвёртого события, после правки тест прошёл. `ruff check .` и полный `pytest -q` — код 0. Межпроцессная синхронизация не добавлена.
