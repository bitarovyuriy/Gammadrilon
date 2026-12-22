"""Формат переносимых режимов. В конфиге только ссылки и проверенные значения, не команды."""
from __future__ import annotations

import re

import gd_i18n as i18n
import gd_presets

BUILTINS = {
    "normal": {},
    "edit": {"gamma": "@original", "cpu": "boost", "gpu": "game"},
    "game": {"gamma": "game", "cpu": "boost", "gpu": "game", "hz": "max"},
    "night": {"gamma": "night", "ddc": 25, "cpu": "eco", "gpu": "quiet"},
    "eco": {"cpu": "eco", "gpu": "quiet"},
}


def labels(config):
    result = {"normal": i18n.t("Обычный"), "edit": i18n.t("Монтаж"), "game": i18n.t("Игра"),
              "night": i18n.t("Ночь"), "eco": i18n.t("Экономия")}
    for item in config["settings"].get("modes", []):
        result[item["id"]] = item["name"]
    return result


def valid_app(name):
    return (isinstance(name, str) and len(name) <= 255 and name == name.strip()
            and bool(re.fullmatch(r'[^<>:"/\\|?*;\x00-\x1f]+[.]exe', name, flags=re.I)))


def valid_mode(item):
    if not isinstance(item, dict) or not gd_presets.valid_id(item.get("id")) or item["id"] in BUILTINS:
        return False
    title = item.get("name")
    if not isinstance(title, str) or not title.strip() or len(title) > 48 or not title.isprintable():
        return False
    color = item.get("gamma", "")
    level, rate = item.get("ddc", -1), item.get("hz", 0)
    return (item.get("cpu", "") in ("", "normal", "boost", "eco")
            and item.get("gpu", "") in ("", "default", "quiet", "game", "max")
            and (color in ("", "@original") or gd_presets.valid_id(color))
            and type(level) is int and -1 <= level <= 100
            and (rate == "max" or (type(rate) is int and 0 <= rate <= 2000 and rate != 1))
            and bool(color or item.get("cpu") or item.get("gpu") or rate or level >= 0))


def cleaned(settings):
    modes, apps = [], []
    ids, seen = set(BUILTINS), set()
    if isinstance(settings.get("modes"), list):
        for item in settings["modes"]:
            if valid_mode(item) and item["id"] not in ids:
                modes.append(item)
                ids.add(item["id"])
    if isinstance(settings.get("mode_apps"), list):
        for row in settings["mode_apps"]:
            if not isinstance(row, dict) or not valid_app(row.get("exe")):
                continue
            name, uid = row["exe"].casefold(), row.get("mode_id")
            if name not in seen and gd_presets.valid_id(uid) and uid != "normal" and uid in ids:
                apps.append(row)
                seen.add(name)
    return modes, apps


def import_error(settings):
    modes, apps = cleaned(settings)
    for field, valid in (("modes", modes), ("mode_apps", apps)):
        if settings.get(field, []) != valid:
            return i18n.t("Повреждён раздел настроек: {v0}.", v0=field)
    return ""


def for_app(config, exe):
    settings = config["settings"]
    if not exe or settings.get("auto_profiles_on", True) is not True:
        return None
    return next((r["mode_id"] for r in settings.get("mode_apps", []) if r["exe"].casefold() == exe.casefold()), None)


def spec(config, uid):
    if uid in BUILTINS:
        return dict(BUILTINS[uid])
    for item in config["settings"].get("modes", []):
        if item["id"] == uid:
            return dict(item)
    raise ValueError(i18n.t("Режим недоступен."))


def color_tuple(preset):
    return tuple(preset.get(key, default) for key, default in zip(
        ("brightness", "contrast", "gamma", "temperature", "shadow"), (1.0, 1.0, 1.0, 6500, 0)))


def targets(config, uid, draft=None):
    row = spec(config, uid) if draft is None else draft
    out = {k: row[k] for k in ("cpu", "gpu", "hz") if row.get(k)}
    color = row.get("gamma")
    if color == "@original":
        out["gamma"] = "original"
    elif color:
        presets = config["presets"]
        idx = gd_presets.resolve(presets, {"preset_id": color})
        if idx < 0:
            raise ValueError(i18n.t("Профиль гаммы: пресет недоступен"))
        out["gamma"] = color_tuple(presets[idx])
    if row.get("ddc", -1) >= 0:
        out["ddc"] = row["ddc"]
    return out
