# -*- coding: utf-8 -*-
"""Журнал изменений (ТЗ 5.5).

Отвечает на вопрос «что произошло»: было → стало, чем вызвано, можно ли откатить.
Пишется в %ProgramData%\\Gammadrilon\\journal.jsonl (по строке JSON на событие);
в портативном режиме (маркер рядом с exe) — рядом с приложением, см. gd_paths.

Журнал — обещание «история не теряется», поэтому отказ записи здесь не глушится:
`record` запоминает причину (`write_error`), один раз за сессию говорит о мёртвом
журнале тостом, а окно «Что произошло» показывает состояние файла, его путь и
пропущенные повреждённые строки (`read_report`).
"""
from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime
from pathlib import Path

import gd_i18n as i18n
import gd_paths
import gd_state

MAX_LINES = 800        # хвост, который держим на диске

_last_error = ""       # причина последнего отказа записи ("" — запись прошла)
_warned = False        # тост о мёртвом журнале — один раз за сессию
_journal_lock = threading.Lock()


def write_error() -> str:
    """Причина последнего отказа записи. Пусто — журнал писался успешно."""
    return _last_error


def journal_path() -> Path:
    return gd_paths.data_dir() / "journal.jsonl"


def record(
    kind: str,
    target: str,
    before=None,
    after=None,
    why: str = "",
    source: str = "UI",
    reversible: bool = True,
) -> dict:
    """Добавить событие. kind: cpu_profile | gpu_pl | gpu_clocks | restore."""
    global _last_error
    entry = {
        "id": uuid.uuid4().hex,
        "ts": datetime.now().isoformat(timespec="seconds"),
        "kind": kind,
        "target": target,
        "before": before,
        "after": after,
        "why": why,
        "source": source,
        "reversible": bool(reversible),
    }
    try:
        with _journal_lock:
            p = journal_path()
            p.parent.mkdir(parents=True, exist_ok=True)
            with p.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            _last_error = ""
            _trim(p)
    except OSError as exc:
        _last_error = f"{type(exc).__name__}: {exc}"
        _warn_dead_journal()
    return entry


def _warn_dead_journal() -> None:
    """Сказать о мёртвом журнале один раз за сессию — аудит не должен умирать молча."""
    global _warned
    if _warned or threading.current_thread() is not threading.main_thread():
        return
    _warned = True
    try:
        import gd_toast

        gd_toast.show_toast(
            i18n.t("Журнал изменений не пишется: {v0} — история изменений не сохранится.",
                   v0=_last_error),
            kind="warn")
    except Exception:  # noqa: BLE001
        pass


def probe() -> tuple[bool, str]:
    """Можно ли писать журнал прямо сейчас: (можно?, причина отказа).

    Окно «Что произошло» показывает это состояние при открытии, чтобы «пусто»
    отличалось от «файл недоступен для записи».
    """
    global _last_error
    try:
        p = journal_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8"):
            pass
    except OSError as exc:
        _last_error = f"{type(exc).__name__}: {exc}"
        return False, _last_error
    _last_error = ""
    return True, ""


def _trim(path: Path) -> None:
    try:
        with path.open("r", encoding="utf-8") as f:
            lines = f.readlines()
        if len(lines) > MAX_LINES:
            # обрезка атомарная: обрыв посреди неё не оставит пустой журнал
            gd_state.write_text_atomic(path, "".join(lines[-MAX_LINES:]))
    except (OSError, UnicodeError):
        pass


def read_report(n: int = 60) -> dict:
    """Хвост журнала и честная сводка: {'items', 'broken', 'total'}.

    `items` — последние `n` строк, разобранные как JSON-объекты (свежие сверху);
    строки, которые не разобрались или не являются объектом, в `items` не
    попадают и считаются в `broken`. `total` — число непустых строк во всём
    файле, а не только в хвосте: иначе счётчик в окне врал бы на длинном
    журнале. `broken` тоже считается по всему файлу — одна битая строка не
    должна ломать отрисовку и не должна теряться за пределами хвоста.
    """
    p = journal_path()
    if not p.exists():
        return {"items": [], "broken": 0, "total": 0}
    try:
        with p.open("rb") as f:
            lines = f.readlines()
    except OSError:
        return {"items": [], "broken": 0, "total": 0}
    parsed: list[dict | None] = []
    broken = 0
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        try:
            entry = json.loads(line.decode("utf-8"))
            if not isinstance(entry, dict):
                raise ValueError("journal entry must be an object")
            parsed.append(entry)
        except (UnicodeError, ValueError):
            broken += 1
            parsed.append(None)
    tail = parsed[-n:] if n > 0 else []
    out = [entry for entry in tail if entry is not None]
    out.reverse()          # свежие сверху
    return {"items": out, "broken": broken, "total": len(parsed)}


def recent(n: int = 60) -> list[dict]:
    return read_report(n)["items"]


def clear() -> bool:
    """Очистить журнал. False — удалить не удалось (файл остался как был)."""
    global _last_error
    try:
        with _journal_lock:
            p = journal_path()
            if p.exists():
                p.unlink()
    except OSError as exc:
        _last_error = f"{type(exc).__name__}: {exc}"
        return False
    _last_error = ""
    return True


def _safe_text(value) -> str:
    """Текст поля записи: строки как есть, None — пусто, остальное — str()."""
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    try:
        return str(value)
    except Exception:  # noqa: BLE001
        return "?"


def _time_text(value) -> str:
    """Время записи «ЧЧ:ММ» или «--:--» для мусора вместо ISO-строки."""
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value).strftime("%H:%M")
        except ValueError:
            return "--:--"
    return "--:--"


def _kind_names() -> dict[str, str]:
    """Локализованные подписи всех kind, которые реально пишет record()."""
    return {
        "cpu_profile": i18n.t("Питание CPU"),
        "mode": i18n.t("Режим"),
        "gamma": i18n.t("Гамма"),
        "color": i18n.t("Гамма"),
        "ddc": i18n.t("Подсветка монитора"),
        "hz": i18n.t("Частота экрана"),
        "gpu_pl": i18n.t("Лимит GPU"),
        "gpu_clocks": i18n.t("Частоты GPU"),
        "zapret": i18n.t("Обход DPI"),
        "restore": i18n.t("Откат"),
        "memory_purge": i18n.t("очистка standby list"),
        "memory_working_sets": i18n.t("сжатие рабочих наборов"),
        "game_boost": i18n.t("буст"),
        "timer": i18n.t("точность системного таймера"),
        "dns": i18n.t("DNS"),
        "dns_apply": i18n.t("смена DNS-серверов"),
        "settings": i18n.t("Настройки"),
        "quiet_hour": i18n.t("тихий час"),
        "update": i18n.t("Обновление"),
        "exit_restore": i18n.t("восстановление при выходе"),
        "reset": i18n.t("Сброс"),
        "perf_toggle": i18n.t("Переключатель производительности"),
        "power_service": i18n.t("Служба питания"),
    }


def heading(entry: dict) -> str:
    """Заголовок подробной записи, без повторного перечисления всех значений."""
    time = _time_text(entry.get("ts"))
    raw = _safe_text(entry.get("kind"))
    kind = _kind_names().get(raw, raw or "?")
    target = _safe_text(entry.get("target"))
    suffix = f" · {target}" if target and target != kind else ""
    return f"{time}  {kind}{suffix}"


def human(entry: object) -> str:
    """Строка для списка: «12:04  ЭКО  100% → 50%  (трей)»."""
    if not isinstance(entry, dict):
        entry = {}
    t = _time_text(entry.get("ts"))
    raw_kind = entry.get("kind")
    if isinstance(raw_kind, str):
        kind = _kind_names().get(raw_kind, raw_kind or "?")
        is_restore = raw_kind == "restore"
    else:
        kind = _safe_text(raw_kind) or "?"
        is_restore = False
    target = _safe_text(entry.get("target"))
    if is_restore:
        body = target or i18n.t("исходное состояние возвращено")
    else:
        before, after = entry.get("before"), entry.get("after")
        if before is None or after is None:
            body = target
        else:
            body = f"{target}: {_safe_text(before)} → {_safe_text(after)}"
    why = _safe_text(entry.get("why"))
    src = _safe_text(entry.get("source"))
    tail = "  ".join(x for x in (why, f"({src})" if src else "") if x)
    return f"{t}  {kind} · {body}" + (f"  — {tail}" if tail else "")
