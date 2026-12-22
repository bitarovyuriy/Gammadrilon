# -*- coding: utf-8 -*-
"""Архив для поддержки: диагностика, журналы и версия одним zip.

Зачем: человек на другом ПК не будет пересказывать «что у меня не так» и
пересылать пять файлов по одному. Один архив — и видно версию, проверки,
журнал изменений и хвост логов.

Перед упаковкой показывается состав архива (``preview``), а все текстовые
части — отчёт, info, хвосты логов и JSONL-журналы — проходят редакцию путей
профиля, имён, адресов и почты (``gd_diagnose.anonymize``). Логи обрезаются
до последних 200 КБ: полный файл за месяц только мешает.
"""
from __future__ import annotations

import json
import os
import platform
import time
import zipfile
from pathlib import Path

import gd_diagnose
import gd_paths

#: сколько байт хвоста брать из каждого журнала
TAIL_BYTES = 200 * 1024

REPORT_FILES = ("diagnose.txt", "diagnose.json", "info.txt")
LOG_FILES = ("gammadrilon.log", "gpu_service.log", "zapret_winws.log")
JOURNAL_FILES = ("journal.jsonl", "rules_log.jsonl")
ALL_FILES = REPORT_FILES + LOG_FILES + JOURNAL_FILES


def _version() -> str:
    try:
        import main

        return str(getattr(main, "APP_VERSION", ""))
    except Exception:  # noqa: BLE001 — версия не критична для архива
        return ""


def _tail(path: Path, limit: int = TAIL_BYTES) -> bytes:
    try:
        size = path.stat().st_size
        with path.open("rb") as file:
            if size > limit:
                file.seek(size - limit)
            return file.read()
    except OSError:
        return b""


def private_roots() -> list[str]:
    """Пути, которые нельзя отдавать в поддержку: профиль, данные, логи, zapret."""
    roots: list[str] = []
    try:
        roots.extend([str(gd_paths.data_dir()), str(gd_paths.log_dir())])
    except Exception:  # noqa: BLE001 — редакция не должна ронять сборку
        pass
    for key in ("USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP"):
        value = (os.environ.get(key) or "").strip()
        if value:
            roots.append(value)
    try:
        config_file = Path(gd_paths.config_path())
        roots.append(str(config_file.parent))
        try:
            config = json.loads(config_file.read_text(encoding="utf-8"))
            zapret_path = str(((config.get("settings") or {}).get("zapret_path")) or "")
            if zapret_path:
                roots.append(zapret_path)
        except (OSError, ValueError, TypeError):
            pass
    except Exception:  # noqa: BLE001
        pass
    return [root for root in dict.fromkeys(roots) if roots and root]


def redact_text(text: str) -> str:
    """Обезличить текст для архива: известные пути + имена/адреса/почта."""
    try:
        roots = private_roots()
    except Exception:  # noqa: BLE001
        roots = []
    return gd_diagnose.anonymize(text, extra_roots=roots)


def _redact_obj(value):
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, list):
        return [_redact_obj(item) for item in value]
    if isinstance(value, dict):
        return {key: _redact_obj(item) for key, item in value.items()}
    return value


def _redacted_log(path: Path) -> bytes:
    raw = _tail(path)
    if not raw:
        return b""
    text = raw.decode("utf-8", errors="replace")
    return redact_text(text).encode("utf-8")


def _redacted_journal(path: Path) -> bytes:
    raw = _tail(path)
    if not raw:
        return b""
    text = raw.decode("utf-8", errors="replace")
    lines: list[str] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except (ValueError, TypeError):
            lines.append(redact_text(line))
        else:
            lines.append(json.dumps(_redact_obj(item), ensure_ascii=False))
    return ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")


def _info_text() -> str:
    text = "\n".join([
        f"Gammadrilon {_version()}",
        platform.platform(),
        platform.machine(),
        f"собрано: {time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"портативно: {gd_paths.portable_enabled()}",
        f"данные: {gd_paths.data_dir()}",
        f"логи: {gd_paths.log_dir()}",
    ])
    return redact_text(text)


def _payloads(checks: list[dict], include=None) -> dict[str, bytes]:
    selected = set(ALL_FILES if include is None else include) & set(ALL_FILES)
    payloads: dict[str, bytes] = {}
    if "diagnose.txt" in selected:
        payloads["diagnose.txt"] = redact_text(
            gd_diagnose.report_text(checks, ascii_only=True)).encode("utf-8")
    if "diagnose.json" in selected:
        payload = _redact_obj(gd_diagnose.report_json(checks))
        payloads["diagnose.json"] = json.dumps(
            payload, ensure_ascii=False, indent=2).encode("utf-8")
    if "info.txt" in selected:
        payloads["info.txt"] = _info_text().encode("utf-8")
    for name in LOG_FILES:
        if name not in selected:
            continue
        path = gd_paths.log_dir() / name
        if path.is_file():
            data = _redacted_log(path)
            if data:
                payloads[name] = data
    for name in JOURNAL_FILES:
        if name not in selected:
            continue
        path = gd_paths.data_dir() / name
        if path.is_file():
            data = _redacted_journal(path)
            if data:
                payloads[name] = data
    return payloads


def _file_kind(name: str) -> str:
    if name in REPORT_FILES:
        return "report"
    if name in LOG_FILES:
        return "log"
    return "journal"


def preview(items: list[dict] | None = None) -> list[dict]:
    """Состав будущего архива без записи zip: имя, вид, размер, можно ли исключить."""
    checks = items if items is not None else gd_diagnose.checks()
    payloads = _payloads(checks, None)
    return [
        {
            "name": name,
            "kind": _file_kind(name),
            "size": len(payloads[name]),
            "redacted": True,
            "optional": name not in REPORT_FILES,
        }
        for name in ALL_FILES
        if name in payloads
    ]


def build(destination: Path | None = None, items: list[dict] | None = None,
          include=None) -> tuple[bool, str]:
    """Собрать архив. Возвращает (ok, путь или причина отказа)."""
    try:
        checks = items if items is not None else gd_diagnose.checks()
        payloads = _payloads(checks, include)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        target = destination or (gd_paths.log_dir() / f"gammadrilon-support-{stamp}.zip")
        gd_paths.ensure(Path(target).parent)

        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
            for name in ALL_FILES:
                data = payloads.get(name)
                if data is not None:
                    archive.writestr(name, data)

        return True, str(target)
    except Exception as exc:  # noqa: BLE001 — архив не должен ронять окно
        return False, f"{type(exc).__name__}: {exc}"
