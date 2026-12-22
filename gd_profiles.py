# -*- coding: utf-8 -*-
"""Прочие утилиты (ТЗ 6.3, п.4–5): экспорт/импорт настроек и планировщик «Тихий час».

Экспорт — обычный JSON, чтобы профилями можно было делиться. Импорт валидирует поля
и не падает на мусоре. «Тихий час» в заданные часы включает ЭКО CPU и уводит яркость
экрана в минимум, а по окончании окна возвращает прежнее состояние.
"""
from __future__ import annotations

import datetime as _dt
import json
from pathlib import Path

import gd_i18n as i18n
import gd_paths
import gd_state
import gd_presets

APP_TAG = "Gammadrilon"
#: 4 — появился раздел "settings" (настройки приложения и пресеты гаммы);
#: 5 — в экспорт входит раскладка виджетов "dashboard". Старые файлы (без
#:     dashboard) импортируются по разделам, текущая раскладка остаётся.
FORMAT_VERSION = 5


# -- пути --------------------------------------------------------------------
def _base_dir() -> Path:
    import gd_rules

    return gd_rules._base_dir()


def quiet_path() -> Path:
    return _base_dir() / "quiet_hour.json"


# -- «Тихий час» --------------------------------------------------------------
DEFAULT_QUIET = {"enabled": False, "start": "23:00", "end": "08:00", "applied": False}


def load_quiet() -> dict:
    data = gd_state.read_json(quiet_path(), {})
    out, _errors = _clean_quiet(data)
    return out


def save_quiet(data: dict) -> bool:
    """Записать «тихий час» атомарно. False — не получилось (вызывающий скажет)."""
    out, _errors = _clean_quiet(data)
    return gd_state.write_json_atomic(quiet_path(), out)


def _parse_hhmm(text: str):
    try:
        h, m = text.strip().split(":")
        h, m = int(h), int(m)
        if 0 <= h < 24 and 0 <= m < 60:
            return h, m
    except Exception:  # noqa: BLE001
        pass
    return None


def _clean_quiet(data: object) -> tuple[dict, list[str]]:
    """Проверить/привести «тихий час» к схеме; вернуть (значения, список неверных полей)."""
    out = dict(DEFAULT_QUIET)
    if not isinstance(data, dict):
        return out, ["формат"]
    errors: list[str] = []
    for key in ("enabled", "applied"):
        if key in data:
            value = data[key]
            if isinstance(value, bool):        # строго bool: строка "false" не включает режим
                out[key] = value
            else:
                errors.append(key)
    for key in ("start", "end"):
        if key in data:
            value = data[key]
            if isinstance(value, str) and _parse_hhmm(value) is not None:
                out[key] = value.strip()
            else:
                errors.append(key)
    return out, errors


def in_window(data: dict, now: _dt.datetime | None = None) -> bool:
    """Сейчас внутри окна «тихого часа»? Корректно обрабатывает переход через полночь."""
    if not isinstance(data, dict) or data.get("enabled") is not True:
        return False
    start, end = data.get("start"), data.get("end")
    s = _parse_hhmm(start) if isinstance(start, str) else None
    e = _parse_hhmm(end) if isinstance(end, str) else None
    if not s or not e:
        return False
    now = now or _dt.datetime.now()
    cur = now.hour * 60 + now.minute
    a = s[0] * 60 + s[1]
    b = e[0] * 60 + e[1]
    if a == b:
        return False
    if a < b:
        return a <= cur < b
    return cur >= a or cur < b


# -- экспорт / импорт ---------------------------------------------------------
def export_all(path: str | Path, app_settings: dict | None = None) -> tuple[bool, str]:
    """Собрать всё настраиваемое в один файл.

    ``app_settings`` — конфиг приложения (presets.json) как есть: настройки,
    пресеты гаммы, горячие клавиши. Без него экспорт прежний — правила, тихий
    час, автоочистка, состояние DNS.
    """
    import gd_dashboard
    import gd_dns
    import gd_gpu
    import gd_power
    import gd_rules

    payload = {
        "app": APP_TAG,
        "format": FORMAT_VERSION,
        "exported": _dt.datetime.now().isoformat(timespec="seconds"),
        "cpu_profiles": {k: v for k, v in getattr(gd_power, "PROFILES", {}).items()},
        "gpu_profiles": {k: (v if not isinstance(v, tuple) else list(v))
                         for k, v in getattr(gd_gpu, "GPU_PROFILES", {}).items()},
        "rules": gd_rules.load_rules(),
        "quiet_hour": load_quiet(),
        "dns": gd_dns.current_state(),
        "autoclean": _read_autoclean(),
        "dashboard": gd_dashboard.load_layout(),
    }
    if isinstance(app_settings, dict) and app_settings:
        payload["settings"] = app_settings
    try:
        p = Path(path)
        p.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        msg = i18n.t("Экспортировано в {v0}: правила — {v1}, настройки — таймер/тихий час/DNS.",
                     v0=p.name, v1=len(payload['rules']))
        if "settings" in payload:
            msg += " " + i18n.t("Настройки приложения и пресеты гаммы — внутри.")
        return True, msg
    except OSError as exc:
        return False, i18n.t("не удалось записать файл: {v0}", v0=exc)


def make_suitcase(destination: str | Path, app_settings: dict | None = None) -> tuple[bool, str]:
    """«Чемоданчик»: папка для переноса настроек на другой ПК.

    Кладём туда `presets.json` (именно его читает приложение) и маркер
    `portable.txt` — запущенная из этой папки программа берёт настройки
    рядом с собой. Правила, тихий час и DNS живут в профиле Windows и
    переносятся отдельным экспортом: смешивать их в один файл значит
    обещать перенос, которого не будет.
    """
    try:
        target = Path(destination) / "Gammadrilon-portable"
        target.mkdir(parents=True, exist_ok=True)
        if isinstance(app_settings, dict) and app_settings:
            (target / "presets.json").write_text(
                json.dumps(app_settings, ensure_ascii=False, indent=4), encoding="utf-8")
        (target / "portable.txt").write_text(
            "Портативный режим Gammadrilon: настройки читаются из этой папки.\n"
            "Положите presets.json рядом с Gammadrilon.exe и запустите программу.\n",
            encoding="utf-8")
        return True, i18n.t("Чемоданчик собран: {v0}", v0=str(target))
    except (OSError, ValueError) as exc:      # ValueError — кривой путь с нулём
        return False, i18n.t("не удалось записать файл: {v0}", v0=exc)


def _read_transfer(path: str | Path) -> tuple[dict | None, str | None]:
    """Прочитать и проверить общий файл переноса до любых записей."""
    try:
        raw = Path(path).read_text(encoding="utf-8")
        data = json.loads(raw)
    except Exception as exc:  # noqa: BLE001
        return None, i18n.t("файл не читается как JSON: {v0}", v0=exc)
    if not isinstance(data, dict) or data.get("app") != APP_TAG:
        return None, i18n.t("это не файл настроек Gammadrilon")
    if not gd_state.valid_json_utf8(data):
        return None, i18n.t("Повреждён раздел настроек: {v0}.", v0="Unicode")
    fmt = data.get("format")
    if isinstance(fmt, int) and not isinstance(fmt, bool) and fmt > FORMAT_VERSION:
        return None, i18n.t(
            "Файл создан более новой версией Gammadrilon (формат {v0}) — сначала обновите программу.",
            v0=fmt)
    if "settings" in data:
        error = gd_presets.import_error(data["settings"])
        if error:
            return None, error
    return data, None


def _backup_name(source: Path) -> str:
    return f"{source.stem}.before-import{source.suffix}"


def _backup_plan(data: dict, *, include_presets: bool) -> list[tuple[Path, Path]]:
    """Какие существующие файлы будут скопированы перед импортом (без записи)."""
    import gd_dashboard
    import gd_rules

    pairs: list[tuple[Path, Path]] = []

    def add(source: Path, target: Path) -> None:
        try:
            if source.is_file():
                pairs.append((source, target))
        except OSError:
            pass

    if include_presets and "settings" in data:
        settings = data.get("settings")
        if isinstance(settings, dict) and settings:
            try:
                source = Path(gd_paths.config_path())
                add(source, source.with_name("presets.before-import.json"))
            except Exception:  # noqa: BLE001
                pass
    rules = data.get("rules")
    if "rules" in data and isinstance(rules, list):
        clean, dropped = gd_rules.filter_rules(rules)
        if clean or not dropped:
            source = Path(gd_rules.rules_path())
            add(source, source.with_name(_backup_name(source)))
    quiet = data.get("quiet_hour")
    if "quiet_hour" in data and isinstance(quiet, dict):
        _clean, errors = _clean_quiet(quiet)
        if not any(field in ("start", "end", "формат") for field in errors):
            source = quiet_path()
            add(source, source.with_name(_backup_name(source)))
    autoclean = data.get("autoclean")
    if "autoclean" in data and isinstance(autoclean, dict) and autoclean:
        source = _base_dir() / "autoclean.json"
        add(source, source.with_name(_backup_name(source)))
    dashboard = data.get("dashboard")
    if ("dashboard" in data and isinstance(dashboard, dict)
            and isinstance(dashboard.get("rows"), list) and dashboard.get("rows")):
        source = Path(gd_dashboard.layout_path())
        add(source, source.with_name(_backup_name(source)))
    return pairs


def _prepare_import_backups(data: dict) -> tuple[list[str], str | None]:
    """Скопировать заменяемые файлы до первой записи импорта.

    presets.json копирует окно (``import_app_settings``: presets.before-import.json);
    здесь — правила, тихий час, автоочистка и раскладка виджетов.
    """
    import shutil

    try:
        names = []
        for source, target in _backup_plan(data, include_presets=False):
            shutil.copyfile(source, target)
            names.append(target.name)
        return names, None
    except OSError as exc:
        return [], i18n.t("Не удалось сохранить резервную копию перед импортом: {v0}", v0=exc)


def preview_import(path: str | Path) -> tuple[bool, dict | str]:
    """Показать до импорта, что будет заменено, что пропущено и какие копии будут сняты."""
    import gd_rules

    data, error = _read_transfer(path)
    if error or data is None:
        return False, error or i18n.t("файл не читается как JSON")
    fmt = data.get("format")
    old_format = not (isinstance(fmt, int) and not isinstance(fmt, bool)) or fmt < FORMAT_VERSION
    replace: list[str] = []
    warnings: list[str] = []
    backup_names = [target.name for _source, target in _backup_plan(data, include_presets=True)]

    settings = data.get("settings")
    if isinstance(settings, dict) and settings:
        nested = settings.get("settings") if isinstance(settings.get("settings"), dict) else {}
        modes = nested.get("modes")
        presets = settings.get("presets")
        replace.append(i18n.t(
            "настройки приложения и пресеты гаммы (режимов: {v0}, пресетов: {v1})",
            v0=len(modes) if isinstance(modes, list) else 0,
            v1=len(presets) if isinstance(presets, list) else 0))
    elif "settings" in data:
        warnings.append(i18n.t("Раздел «настройки приложения» пуст или повреждён — пропустится."))

    rules = data.get("rules")
    if "rules" in data:
        if isinstance(rules, list):
            clean, dropped = gd_rules.filter_rules(rules)
            if dropped:
                warnings.append(i18n.t("Правила: будет отброшено повреждённых записей — {v0}.",
                                       v0=dropped))
            if clean or not dropped:
                replace.append(i18n.t("правила ({v0})", v0=len(clean)))
            else:
                warnings.append(i18n.t(
                    "Правила: все записи повреждены — текущие правила останутся."))
        else:
            warnings.append(i18n.t("Раздел «правила» повреждён и не будет импортирован."))

    quiet = data.get("quiet_hour")
    if "quiet_hour" in data:
        if isinstance(quiet, dict):
            _clean, quiet_errors = _clean_quiet(quiet)
            fatal = [field for field in quiet_errors if field in ("start", "end", "формат")]
            if fatal:
                warnings.append(i18n.t("Тихий час не будет импортирован: неверные поля — {v0}.",
                                       v0=", ".join(fatal)))
            else:
                replace.append(i18n.t("тихий час"))
                if quiet_errors:
                    warnings.append(i18n.t(
                        "Тихий час: неверные поля будут приведены к безопасным значениям — {v0}.",
                        v0=", ".join(quiet_errors)))
        else:
            warnings.append(i18n.t("Раздел «тихий час» повреждён и не будет импортирован."))

    autoclean = data.get("autoclean")
    if "autoclean" in data:
        if isinstance(autoclean, dict) and autoclean:
            replace.append(i18n.t("автоочистка ОЗУ"))
        else:
            warnings.append(i18n.t("Раздел «автоочистка ОЗУ» пуст или повреждён — пропустится."))

    if "dns" in data:
        warnings.append(i18n.t(
            "Раздел «DNS» в файле не переносится: DNS меняется только через вкладку «DNS» вручную."))

    dashboard = data.get("dashboard")
    if "dashboard" in data:
        if isinstance(dashboard, dict) and isinstance(dashboard.get("rows"), list) and dashboard["rows"]:
            rows = dashboard["rows"]
            tiles = sum(len(row.get("tiles") or []) for row in rows if isinstance(row, dict))
            replace.append(i18n.t("раскладка виджетов (строк: {v0}, плиток: {v1})",
                                  v0=len(rows), v1=tiles))
        else:
            warnings.append(i18n.t(
                "Раздел «виджеты» повреждён и не будет импортирован — текущая раскладка останется."))
    else:
        warnings.append(i18n.t(
            "Виджеты в файле не переносятся (старый формат) — текущая раскладка останется."))

    if old_format:
        warnings.append(i18n.t("Формат файла старый ({v0}) — импорт по знакомым разделам.",
                               v0=fmt if fmt is not None else "—"))

    lines: list[str] = []
    if replace:
        lines.append(i18n.t("Будут заменены: {v0}.", v0=", ".join(replace)))
    lines.extend(warnings)
    if backup_names:
        lines.append(i18n.t("Перед импортом сохранятся резервные копии: {v0}.",
                            v0=", ".join(backup_names)))
    if not replace:
        return False, " ".join(lines) or i18n.t("в файле нет знакомых разделов")
    return True, {
        "format": fmt,
        "old_format": old_format,
        "replace": replace,
        "warnings": warnings,
        "backups": backup_names,
        "lines": lines,
    }


def _read_autoclean() -> dict:
    data = gd_state.read_json(_base_dir() / "autoclean.json", {})
    return data if isinstance(data, dict) else {}


def _write_autoclean(data: dict) -> bool:
    return gd_state.write_json_atomic(_base_dir() / "autoclean.json", data)


def import_all(path: str | Path, apply_settings=None) -> tuple[bool, str]:
    """Применить файл переноса к этой машине.

    ``apply_settings`` — callback ``(settings: dict) -> (bool, str)``: применить
    настройки приложения. Путь конфига и его проверка живут в окне, поэтому
    применяет их именно оно, а не этот модуль. Без callback'а профили
    применятся, а про настройки будет честно сказано, что они остались в файле.
    """
    import gd_dashboard
    import gd_rules

    data, error = _read_transfer(path)
    if error or data is None:
        return False, error or i18n.t("файл не читается как JSON")

    backups, backup_error = _prepare_import_backups(data)
    if backup_error:
        return False, backup_error

    done = []
    failed = []
    notes = []
    imported_presets = []
    settings = data.get("settings")
    if isinstance(settings, dict) and settings:
        if apply_settings is None:
            notes.append(i18n.t(
                "Настройки приложения в файле есть, но перенос идёт без окна: применяю только профили."))
        else:
            # Один набор ID на оба файла: окно применит пресеты, а правила
            # должны ссылаться на них уже до первого перезапуска.
            imported_presets = settings.get("presets", [])
            gd_presets.identify(imported_presets)
            try:
                settings_ok, note = apply_settings(settings)
            except Exception as exc:  # noqa: BLE001 — чужой конфиг не должен ронять импорт
                settings_ok = False
                note = i18n.t("настройки приложения применить не удалось: {v0}", v0=exc)
            if settings_ok:
                done.append(i18n.t("настройки приложения"))
                if note:
                    notes.append(note)
            else:
                return False, note or i18n.t("настройки приложения применить не удалось")

    rules = data.get("rules")
    if "rules" in data:
        if isinstance(rules, list):
            clean_rules, dropped = gd_rules.filter_rules(rules)
            if dropped:
                notes.append(i18n.t("Правила: отброшено повреждённых записей — {v0}.", v0=dropped))
            if clean_rules or not dropped:
                if imported_presets:
                    gd_rules.bind_actions(clean_rules, imported_presets)
                if gd_rules.save_rules(clean_rules):
                    done.append(i18n.t("правила ({v0})", v0=len(clean_rules)))
                else:
                    failed.append(i18n.t("правила"))
        else:
            notes.append(i18n.t("Раздел «правила» повреждён и не импортирован."))

    quiet = data.get("quiet_hour")
    if "quiet_hour" in data:
        if isinstance(quiet, dict):
            clean_quiet, quiet_errors = _clean_quiet(quiet)
            fatal = [field for field in quiet_errors if field in ("start", "end", "формат")]
            if fatal:
                notes.append(i18n.t("Тихий час не импортирован: неверные поля — {v0}.",
                                    v0=", ".join(fatal)))
            else:
                if quiet_errors:
                    # строки/числа вместо bool не включают режим: приводим к безопасному false
                    notes.append(i18n.t(
                        "Тихий час: неверные поля приведены к безопасным значениям — {v0}.",
                        v0=", ".join(quiet_errors)))
                if save_quiet(clean_quiet):
                    done.append(i18n.t("тихий час"))
                else:
                    failed.append(i18n.t("тихий час"))
        else:
            notes.append(i18n.t("Раздел «тихий час» повреждён и не импортирован."))

    if "dns" in data:
        notes.append(i18n.t(
            "Раздел «DNS» в файле не перенесён: DNS меняется только через вкладку «DNS» вручную."))

    autoclean = data.get("autoclean")
    if isinstance(autoclean, dict) and autoclean:
        if _write_autoclean(autoclean):
            done.append(i18n.t("автоочистка ОЗУ"))
        else:
            failed.append(i18n.t("автоочистка ОЗУ"))

    dashboard = data.get("dashboard")
    if "dashboard" in data:
        if (isinstance(dashboard, dict) and isinstance(dashboard.get("rows"), list)
                and dashboard["rows"]):
            try:
                clean_dashboard = gd_dashboard.normalize(dashboard)
                if gd_dashboard.save_layout(clean_dashboard):
                    done.append(i18n.t("виджеты"))
                else:
                    failed.append(i18n.t("виджеты"))
            except Exception as exc:  # noqa: BLE001
                notes.append(i18n.t("Виджеты не импортированы: {v0}.", v0=exc))
        else:
            notes.append(i18n.t(
                "Раздел «виджеты» повреждён и не импортирован — текущая раскладка осталась."))
    else:
        notes.append(i18n.t(
            "Виджеты в файле не переносятся (старый формат) — текущая раскладка осталась."))

    if not done:
        if failed:
            return False, i18n.t("Не сохранено: {v0} — файл недоступен для записи.",
                                 v0=", ".join(failed))
        if notes:
            return False, " ".join(notes)
        return False, i18n.t("в файле нет знакомых разделов")
    msg = i18n.t("импортировано: {v0}. Профили CPU/GPU встроенные — их не перезаписываю.",
                 v0=", ".join(done))
    if backups:
        msg += " " + i18n.t("Резервные копии: {v0}.", v0=", ".join(backups))
    msg += "".join(" " + note for note in notes)
    if failed:
        # отказ записи не прячем: «импортировано» без оговорки было бы ложью
        msg += " " + i18n.t("Не сохранено: {v0} — файл недоступен для записи.",
                            v0=", ".join(failed))
    return True, msg
