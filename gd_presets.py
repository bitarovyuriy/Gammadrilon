"""Проверка вложенных полей настроек, общая для запуска и импорта."""
from __future__ import annotations

import re
from uuid import uuid4

import gd_i18n as i18n
import gd_state


def valid_id(value) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", value))


def valid_auto(rule) -> bool:
    if not isinstance(rule, dict):
        return False
    exe = rule.get("exe")
    hz = rule.get("hz", 0)
    if not isinstance(exe, str) or not exe.strip() or len(exe) > 260 or "\0" in exe:
        return False
    if type(hz) is not int or not 0 <= hz <= 2000:
        return False
    if "preset_id" in rule:
        return valid_id(rule["preset_id"])
    return type(rule.get("preset")) is int and rule["preset"] >= 0


def import_error(data: dict) -> str:
    """До первой записи: список без проверки его элементов не является схемой."""
    if not gd_state.valid_json_utf8(data):
        return i18n.t("Повреждён раздел настроек: {v0}.", v0="Unicode")
    settings = data.get("settings", {}) if isinstance(data, dict) else None
    if not isinstance(settings, dict):
        return i18n.t("Повреждён раздел настроек: {v0}.", v0="settings")
    import gd_modes
    if problem := gd_modes.import_error(settings):
        return problem
    rules = settings.get("auto_profiles", [])
    if not isinstance(rules, list) or not all(valid_auto(rule) for rule in rules):
        return i18n.t("Повреждён раздел настроек: {v0}.", v0="auto_profiles")
    presets = data.get("presets", [])
    if not isinstance(presets, list):
        return i18n.t("Повреждён раздел настроек: {v0}.", v0="presets")
    ids = set()
    for preset in presets:
        if (not isinstance(preset, dict) or not isinstance(preset.get("name"), str)
                or not preset["name"].strip()):
            return i18n.t("Повреждён раздел настроек: {v0}.", v0="presets")
        if "id" not in preset:
            continue
        uid = preset["id"]
        if not valid_id(uid) or uid in ids:
            return i18n.t("Повреждён раздел настроек: {v0}.", v0="presets.id")
        ids.add(uid)
    return ""


def new_id() -> str:
    return uuid4().hex


def identify(presets: list[dict]) -> None:
    # Импорт может смешивать старые строки без ID и уже привязанные пресеты.
    # Нельзя отдавать их ID первым попавшимся одноимённым строкам.
    reserved = {row["id"] for row in presets if valid_id(row.get("id"))}
    used = set()
    for row in presets:
        uid = row.get("id")
        if not valid_id(uid) or uid in used:
            uid = {"Normal": "normal", "Bright Game": "game", "Warm Night": "night"}.get(str(row.get("name")))
            row["id"] = uid if uid and uid not in reserved and uid not in used else new_id()
        used.add(row["id"])


def resolve(presets: list[dict], ref: dict) -> int:
    """Индекс — только для старого формата. Удалённый ID не заменяется соседом."""
    if "preset_id" in ref:
        uid = ref["preset_id"]
        if valid_id(uid):
            return next((i for i, p in enumerate(presets) if p.get("id") == uid), -1)
        return -1
    index = ref.get("preset")
    return index if type(index) is int and 0 <= index < len(presets) else -1


def bind(presets: list[dict], ref: dict) -> bool:
    if "preset_id" in ref:
        return False
    index = resolve(presets, ref)
    ref["preset_id"] = presets[index]["id"] if index >= 0 else new_id()
    ref.pop("preset", None)
    return True


def prepare(config: dict) -> None:
    presets = config["presets"]
    identify(presets)
    for rule in config["settings"].get("auto_profiles", []):
        bind(presets, rule)
