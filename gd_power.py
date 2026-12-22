# -*- coding: utf-8 -*-
"""Ядро управления профилями питания CPU через powrprof (Windows).

Уровни доступа:
  * чтение — без прав (активная схема, значения настроек), см. :func:`state_snapshot`;
  * запись/клонирование/активация — прав тоже не требует, но делается компаньоном
    (gd_power_service.py): он живёт дольше UI и откатывает схему, если UI умрёт.

Подтверждено на живой системе (Win11 26200, Ryzen 5 5600, 2026-10-09):
  * все GUID'ы найдены в PowerEnumerate подгруппы SUB_PROCESSOR (95 настроек);
  * PERFEPP — шкала 0–100 %: 0 = производительность, 100 = энергосбережение
    (energy performance preference register: 0 -> favor performance,
     100 -> favor energy savings);
  * PERFBOOSTMODE: 0 Disabled / 1 Enabled / 2 Aggressive / 3 Efficient Enabled
    / 4 Efficient Aggressive / 5,6 ... At Guaranteed;
  * SYSCOOLPOL: 0 Passive / 1 Active.
"""

from __future__ import annotations

import ctypes
import json
import os
import time
import uuid
from ctypes import POINTER, byref, wintypes
from typing import Optional

import gd_i18n as i18n
import gd_paths
import gd_state

# --------------------------------------------------------------------------
# GUID'ы (подтверждены на живой системе, см. шапку файла)
# --------------------------------------------------------------------------

SUB_PROCESSOR = "54533251-82be-4824-96c1-47b60b740d00"

SETTINGS = {
    "max_state":    "bc5038f7-23e0-4960-96da-33abaf5935ec",  # макс. состояние, %
    "min_state":    "893dee8e-2bef-41e0-89c6-b55d0929964c",  # мин. состояние, %
    "boost_mode":   "be337238-0d82-4146-a960-4f3749d470c7",  # режим усиления
    "epp":          "36687f9e-e3a5-4dbf-b1dc-15eb381c6863",  # 0=perf .. 100=power
    "cool_policy":  "94d3a615-a899-4ac5-ae2b-e4d8f634367f",  # 0=passive, 1=active
}

#: метка в имени своей копии схемы. Нужна для одного случая: файл состояния
#: пропал или повреждён, и без метки копию в списке схем Windows невозможно
#: отличить от пользовательской — она осталась бы в системе навсегда и молча.
CLONE_MARK = "Gammadrilon"

#: стандартные схемы Windows. Нужны как последний вариант, когда свою копию
#: надо убрать, а исходную схему по имени уже не узнать (её переименовали или
#: удалили): активную копию Windows не даёт удалить, пока не выбран другой план.
DEFAULT_SCHEMES = (
    "381B4222-F694-41F0-9685-FF5BB260DF2E",  # Сбалансированная
    "8C5E7FDA-E8BF-4A96-9A85-A6E23A8C635C",  # Высокая производительность
    "A1841308-3541-4FAB-BC81-F71556F20B4A",  # Экономия энергии
)

# --------------------------------------------------------------------------
# Профили
# --------------------------------------------------------------------------
# EPP-шкала адаптирована под современную Windows (0–100 %, 0 = макс.
# производительность, 100 = макс. энергосбережение) — не старая 0–4.

PROFILES = {
    "eco":    {"max_state": 50,  "boost_mode": 0, "epp": 100, "cool_policy": 0},
    "normal": {"max_state": 99,  "boost_mode": 1, "epp": 50,  "cool_policy": 1},
    "boost":  {"max_state": 100, "boost_mode": 2, "epp": 0,   "cool_policy": 1},
}

# --------------------------------------------------------------------------
# ctypes / powrprof
# --------------------------------------------------------------------------


class GUID(ctypes.Structure):
    _fields_ = [
        ("d1", wintypes.DWORD),
        ("d2", wintypes.WORD),
        ("d3", wintypes.WORD),
        ("d4", ctypes.c_ubyte * 8),
    ]


def guid_from_str(s: str) -> GUID:
    u = uuid.UUID(s)
    return GUID(u.time_low, u.time_mid, u.time_hi_version,
                (ctypes.c_ubyte * 8)(*u.bytes[8:]))


def guid_to_str(g: GUID) -> str:
    return "%08X-%04X-%04X-%02X%02X-%02X%02X%02X%02X%02X%02X" % (
        g.d1, g.d2, g.d3, g.d4[0], g.d4[1], g.d4[2],
        g.d4[3], g.d4[4], g.d4[5], g.d4[6], g.d4[7])


_p = ctypes.WinDLL("powrprof.dll")

_p.PowerGetActiveScheme.argtypes = [ctypes.c_void_p, POINTER(POINTER(GUID))]
_p.PowerGetActiveScheme.restype = wintypes.DWORD

_p.PowerReadACValueIndex.argtypes = [ctypes.c_void_p, POINTER(GUID), POINTER(GUID),
                                     POINTER(GUID), POINTER(wintypes.DWORD)]
_p.PowerReadACValueIndex.restype = wintypes.DWORD
_p.PowerReadDCValueIndex.argtypes = _p.PowerReadACValueIndex.argtypes
_p.PowerReadDCValueIndex.restype = wintypes.DWORD

_p.PowerWriteACValueIndex.argtypes = [ctypes.c_void_p, POINTER(GUID), POINTER(GUID),
                                      POINTER(GUID), wintypes.DWORD]
_p.PowerWriteACValueIndex.restype = wintypes.DWORD
_p.PowerWriteDCValueIndex.argtypes = _p.PowerWriteACValueIndex.argtypes
_p.PowerWriteDCValueIndex.restype = wintypes.DWORD

_p.PowerDuplicateScheme.argtypes = [ctypes.c_void_p, POINTER(GUID), POINTER(POINTER(GUID))]
_p.PowerDuplicateScheme.restype = wintypes.DWORD

_p.PowerDeleteScheme.argtypes = [ctypes.c_void_p, POINTER(GUID)]
_p.PowerDeleteScheme.restype = wintypes.DWORD

_p.PowerSetActiveScheme.argtypes = [ctypes.c_void_p, POINTER(GUID)]
_p.PowerSetActiveScheme.restype = wintypes.DWORD

_p.PowerReadFriendlyName.argtypes = [ctypes.c_void_p, POINTER(GUID), POINTER(GUID),
                                     POINTER(GUID), ctypes.c_void_p, POINTER(wintypes.DWORD)]
_p.PowerReadFriendlyName.restype = wintypes.DWORD

# BufferSize здесь — по значению (в PowerReadFriendlyName это указатель, поэтому
# argtypes НЕ переиспользуем: с чужим argtypes в размер уезжал мусор, и вызов
# падал access violation — проверено на живой системе)
_p.PowerWriteFriendlyName.argtypes = [ctypes.c_void_p, POINTER(GUID), POINTER(GUID),
                                      POINTER(GUID), ctypes.c_void_p, wintypes.DWORD]
_p.PowerWriteFriendlyName.restype = wintypes.DWORD

# перечисление схем питания: ACCESS_SCHEME, пока не вернётся ERROR_NO_MORE_ITEMS
_p.PowerEnumerate.argtypes = [ctypes.c_void_p, POINTER(GUID), POINTER(GUID),
                              wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                              POINTER(wintypes.DWORD)]
_p.PowerEnumerate.restype = wintypes.DWORD

ACCESS_SCHEME = 16
ERROR_NO_MORE_ITEMS = 259

_SUB = guid_from_str(SUB_PROCESSOR)
_G = {name: guid_from_str(s) for name, s in SETTINGS.items()}

_local_free = ctypes.windll.kernel32.LocalFree

# --------------------------------------------------------------------------
# Операции
# --------------------------------------------------------------------------


def get_active_scheme() -> str:
    """GUID активной схемы питания, строка в верхнем регистре."""
    pg = POINTER(GUID)()
    r = _p.PowerGetActiveScheme(None, byref(pg))
    if r != 0:
        raise OSError(i18n.t("PowerGetActiveScheme: код {v0}", v0=r))
    try:
        return guid_to_str(pg.contents)
    finally:
        _local_free(ctypes.cast(pg, ctypes.c_void_p))


def _read_index(scheme: GUID, setting: GUID, ac: bool) -> Optional[int]:
    v = wintypes.DWORD(0)
    fn = _p.PowerReadACValueIndex if ac else _p.PowerReadDCValueIndex
    r = fn(None, byref(scheme), byref(_SUB), byref(setting), byref(v))
    return v.value if r == 0 else None


def read_values(scheme_guid: str) -> dict:
    """Все наши настройки из схемы: {имя: {'ac': int|None, 'dc': int|None}}."""
    sg = guid_from_str(scheme_guid)
    return {name: {"ac": _read_index(sg, g, True), "dc": _read_index(sg, g, False)}
            for name, g in _G.items()}


def write_values(scheme_guid: str, values: dict) -> dict:
    """Пишет значения в схему (AC и DC). Возвращает {'ok': [...], 'failed': {...}}."""
    sg = guid_from_str(scheme_guid)
    ok, failed = [], {}
    for name, val in values.items():
        g = _G[name]
        errs = []
        for ac in (True, False):
            fn = _p.PowerWriteACValueIndex if ac else _p.PowerWriteDCValueIndex
            r = fn(None, byref(sg), byref(_SUB), byref(g), wintypes.DWORD(int(val)))
            if r != 0:
                errs.append((("AC" if ac else "DC"), r))
        if errs:
            failed[name] = errs
        else:
            ok.append(name)
    return {"ok": ok, "failed": failed}


def duplicate_scheme(src_guid: str) -> str:
    """Клонирует схему, возвращает GUID клона."""
    src = guid_from_str(src_guid)
    out = POINTER(GUID)()
    r = _p.PowerDuplicateScheme(None, byref(src), byref(out))
    if r != 0:
        raise OSError(i18n.t("PowerDuplicateScheme: код {v0}", v0=r))
    try:
        return guid_to_str(out.contents)
    finally:
        _local_free(ctypes.cast(out, ctypes.c_void_p))


def delete_scheme(scheme_guid: str) -> bool:
    g = guid_from_str(scheme_guid)
    return _p.PowerDeleteScheme(None, byref(g)) == 0


def set_active_scheme(scheme_guid: str) -> bool:
    g = guid_from_str(scheme_guid)
    return _p.PowerSetActiveScheme(None, byref(g)) == 0


def scheme_name(scheme_guid: str) -> str:
    """Читаемое (локализованное) имя схемы питания."""
    g = guid_from_str(scheme_guid)
    sz = wintypes.DWORD(0)
    if _p.PowerReadFriendlyName(None, byref(g), None, None, None, byref(sz)) != 0 or not sz.value:
        return ""
    buf = (ctypes.c_ubyte * sz.value)()
    if _p.PowerReadFriendlyName(None, byref(g), None, None, buf, byref(sz)) != 0:
        return ""
    try:
        return bytes(buf).decode("utf-16-le").rstrip("\x00")
    except Exception:  # noqa: BLE001
        return ""


def list_schemes() -> list[str]:
    """GUID'ы всех схем питания в системе (порядок Windows). Без прав."""
    out = []
    index = 0
    while True:
        buf = (ctypes.c_ubyte * 16)()
        size = wintypes.DWORD(16)
        # буфер — массивом (см. rename_scheme: ctypes.cast роняет вызов)
        r = _p.PowerEnumerate(None, None, None, ACCESS_SCHEME, index, buf, byref(size))
        if r == ERROR_NO_MORE_ITEMS:
            return out
        if r != 0:
            raise ctypes.WinError(r)
        out.append(guid_to_str(ctypes.cast(buf, POINTER(GUID)).contents))
        index += 1


def rename_scheme(scheme_guid: str, name: str) -> bool:
    """Переименовать схему питания. False — не получилось (не повод падать)."""
    g = guid_from_str(scheme_guid)
    raw = name.encode("utf-16-le") + b"\x00\x00"
    buf = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
    try:
        r = _p.PowerWriteFriendlyName(None, byref(g), None, None, buf,
                                      wintypes.DWORD(len(raw)))
    except OSError:
        # нативный отказ (в т.ч. access violation при неверном argtypes) — это
        # украшение имени копии, оно не повод валить применение профиля
        return False
    return r == 0


def display_scheme_name(name: str) -> str:
    """Имя схемы без повторяющихся наших меток — для подписи в окне."""
    base = (name or "").strip()
    stripped = False
    while base.startswith(CLONE_MARK):
        base = base[len(CLONE_MARK):].lstrip(" —-")
        stripped = True
    # старые версии резали имя на 80 символах и могли оставить огрызок
    # последней метки («… — Gammadrilo»): его тоже убираем
    if stripped and base and CLONE_MARK.startswith(base):
        base = ""
    return base.strip()


def clone_name(src_guid: str) -> str:
    """Имя своей копии: метка + имя исходной схемы (видно и в панели Windows).

    Метку снимаем со всех уровней: если исходной оказалась наша же копия
    (файл состояния потерян, активна старая копия), имя не должно расти
    гармошкой «Gammadrilon — Gammadrilon — …».
    """
    base = display_scheme_name(scheme_name(src_guid)) or i18n.t("схема питания")
    # 80 символов — предел имени схемы в Windows; метка и разделитель входят
    room = max(1, 80 - len(CLONE_MARK) - 3)
    return f"{CLONE_MARK} — {base[:room]}"


def _is_own_clone(scheme_guid: str) -> bool:
    """Наша ли это копия схемы — по метке в имени (без исключений наружу)."""
    try:
        return scheme_name(scheme_guid).startswith(CLONE_MARK)
    except OSError:
        return False


def list_clones(include_tracked: bool = False) -> list[dict]:
    """Наши копии схем питания, оставшиеся без присмотра: ``[{guid, name, active}]``.

    Копию, которую помнит целый файл состояния (``clone_scheme``), остатком не
    считаем: это рабочий профиль, его нельзя ни показывать как мусор, ни убирать.
    Иначе вкладка CPU каждый раз сообщала бы о копии, которую сама же и создала.

    ``include_tracked=True`` — перечислить все копии, включая рабочую (нужно
    уборке после применения профиля: прошлая копия как раз числится в state).
    """
    active = ""
    try:
        active = get_active_scheme()
    except OSError:
        pass
    keep = ""
    if not include_tracked:
        keep = str((load_state() or {}).get("clone_scheme") or "").upper()
    out = []
    for guid in list_schemes():
        try:
            name = scheme_name(guid)
        except OSError:
            continue
        if name.startswith(CLONE_MARK) and guid.upper() != keep:
            out.append({"guid": guid, "name": name,
                        "active": bool(active) and guid.upper() == active.upper()})
    return out


def _scheme_name_safe(scheme_guid: str) -> str:
    """Имя схемы или "" — для выбора исходной, где отказ не должен ронять уборку."""
    try:
        return scheme_name(scheme_guid)
    except OSError:
        return ""


def original_for_clone(clone_guid: str, state: Optional[dict] = None) -> str:
    """Обычная схема, в которую вернуться, если копия осталась без state.

    Порядок: исходная из state (если жива и сама не наша копия) → схема с тем же
    именем без метки → стандартная схема Windows → любая не наша. Пустая строка —
    в системе не осталось ни одной обычной схемы (крайний случай).
    """
    st = state or {}
    try:
        schemes = list_schemes()
    except OSError:
        schemes = []
    if not schemes:
        return ""
    by_guid = {g.upper(): g for g in schemes}

    def usable(guid: str) -> bool:
        real = by_guid.get((guid or "").upper())
        return bool(real) and not _is_own_clone(real)

    orig = str(st.get("original_scheme") or "")
    if usable(orig):
        return by_guid[orig.upper()]

    # имя копии помнит, от какой схемы она сделана: «Gammadrilon — X» -> «X»
    base = display_scheme_name(_scheme_name_safe(clone_guid))
    if base:
        for g in schemes:
            if not _is_own_clone(g) and _scheme_name_safe(g).strip() == base:
                return g
    for g in DEFAULT_SCHEMES:
        if g.upper() in by_guid and not _is_own_clone(by_guid[g.upper()]):
            return by_guid[g.upper()]
    for g in schemes:
        if not _is_own_clone(g):
            return g
    return ""


def _repair_state_original(st: dict) -> tuple[dict, bool]:
    """Исправить state, в котором ``original_scheme`` — наша же старая копия.

    Такие state уже живут у пользователей: копия когда-то была сделана с копии, и
    «исходной» записалась она же. Откат тогда возвращал не обычную схему, а ещё
    один «Gammadrilon — …», который потом нельзя было удалить. Ищем настоящую
    исходную: по имени рабочей копии без метки, затем стандартную Windows.

    Возвращает ``(state, исправлен?)`` — новый словарь, если что-то поменялось.
    """
    orig = str(st.get("original_scheme") or "")
    if not orig or not _is_own_clone(orig):
        return st, False
    clone = str(st.get("clone_scheme") or "")
    fixed = original_for_clone(clone or orig, {"original_scheme": ""})
    if fixed and fixed.upper() != orig.upper() and not _is_own_clone(fixed):
        out = dict(st)
        out["original_scheme"] = fixed
        return out, True
    return st, False


def remove_clone(scheme_guid: str) -> tuple[bool, str]:
    """Убрать свою копию схемы. Возвращает (получилось?, причина отказа)."""
    try:
        if get_active_scheme().upper() == scheme_guid.upper():
            return False, i18n.t(
                "копия сейчас активна: Windows не даст её удалить — сначала выберите "
                "другую схему питания")
    except OSError:
        pass
    if delete_scheme(scheme_guid):
        return True, ""
    return False, i18n.t("PowerDeleteScheme не сработал")


def cleanup_clones() -> dict:
    """Убрать все наши копии схем: ``{removed, failed, activated}``.

    Если активна именно наша копия (файл состояния потерян), сначала возвращаем
    обычную схему: активную схему Windows удалить не даёт, и раньше такая копия
    оставалась в списке навсегда. ``activated`` — GUID схемы, на которую вернулись.
    """
    removed, failed = [], {}
    raw = load_state() or {}
    old_orig = str(raw.get("original_scheme") or "").upper()
    st, repaired = _repair_state_original(raw)
    if repaired:
        try:
            save_state(st)
        except OSError:
            # файл не обновился — старую «исходную» копию не удаляем, иначе
            # откат по state будет ссылаться на несуществующую схему
            repaired = False
    keep = {str(st.get("clone_scheme") or "").upper(),
            str(st.get("original_scheme") or "").upper()}
    if not repaired and old_orig and _is_own_clone(old_orig):
        keep.add(old_orig)
    targets = [c for c in list_clones(include_tracked=True)
               if c["guid"].upper() not in keep]
    activated = ""
    if targets:
        try:
            active = get_active_scheme()
        except OSError:
            active = ""
        active_upper = active.upper()
        active_clone = next((c for c in targets
                             if c["guid"].upper() == active_upper), None)
        if active_clone is not None:
            orig = original_for_clone(active_clone["guid"], st)
            if orig and orig.upper() != active_upper and set_active_scheme(orig):
                activated = orig
            else:
                failed[active_clone["guid"]] = i18n.t(
                    "копия сейчас активна, а вернуть обычную схему не удалось")
                targets = [c for c in targets
                           if c["guid"].upper() != active_clone["guid"].upper()]
    for clone in targets:
        ok, note = remove_clone(clone["guid"])
        if ok:
            removed.append(clone["guid"])
        else:
            failed[clone["guid"]] = note
    return {"removed": removed, "failed": failed, "activated": activated}


# --------------------------------------------------------------------------
# Состояние (файл для отката; пишет тот, кто применяет профиль — компаньон)
# --------------------------------------------------------------------------

STATE_DIR = str(gd_paths.data_dir())
STATE_FILE = os.path.join(STATE_DIR, "power_state.json")


def read_state_report() -> tuple[Optional[dict], str]:
    """Состояние для отката + причина, если файлом нельзя воспользоваться.

    Возвращает ``(state|None, problem)``. Пустая причина — два разных «нормальных»
    случая: файла нет (профиль не применяли) и файл цел. Непустая — файл есть, но
    откатывать по нему нельзя: обрезанный JSON, отказ чтения или не объект.

    Молчать об этом нельзя: по этому файлу приложение решает, что «профиль не
    применён», а клон схемы с нашими настройками при этом живёт в системе.
    """
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        return None, ""
    except UnicodeError as exc:
        return None, f"UTF-8: {exc}"
    except OSError as exc:
        return None, f"{type(exc).__name__}: {exc}"
    try:
        data = json.loads(text)
    except ValueError as exc:
        return None, f"JSON: {exc}"
    if not isinstance(data, dict):
        return None, i18n.t("в файле не объект, а {v0}", v0=type(data).__name__)
    if not data.get("original_scheme") and not data.get("clone_scheme"):
        return None, i18n.t("в файле нет ни исходной схемы, ни клона")
    for key in ("original_scheme", "clone_scheme"):
        guid = data.get(key)
        if guid not in (None, ""):
            try:
                uuid.UUID(guid)
            except (AttributeError, TypeError, ValueError):
                return None, f"{key}: {guid!r}"
    return data, ""


def load_state() -> Optional[dict]:
    """Состояние отката или None (см. :func:`read_state_report`)."""
    return read_state_report()[0]


def state_problem() -> str:
    """Почему файл состояния непригоден ("" — файла нет или он цел)."""
    return read_state_report()[1]


def save_state(state: dict) -> None:
    if not gd_state.write_json_atomic(STATE_FILE, state):
        raise OSError(i18n.t("не удалось записать файл: {v0}", v0=STATE_FILE))


def clear_state() -> bool:
    """Убрать файл состояния. False — файл остался (откат нельзя считать полным)."""
    try:
        os.remove(STATE_FILE)
        return True
    except FileNotFoundError:
        return True
    except OSError:
        return False


# --------------------------------------------------------------------------
# Чтение состояния (одинаково для UI и компаньона)
# --------------------------------------------------------------------------


def state_snapshot() -> dict:
    """Снимок состояния питания: активная схема, профиль из state, значения.

    Отвечает на тот же вопрос, что команда ``status`` компаньона, но выполняется
    в самом вызывающем процессе: powercfg читается через WinAPI обычным
    пользователем (``PowerGetActiveScheme``/``PowerReadACValueIndex``), без прав
    администратора и без внешних процессов. Поэтому вкладке CPU не нужно
    поднимать компаньона, чтобы просто показать текущее состояние — он нужен
    только для записи (``apply_profile``/``restore`` под присмотром watchdog'а).

    Raises:
        OSError: powercfg не отдал активную схему.
    """
    active = get_active_scheme()
    state, problem = read_state_report()
    state = state or {}
    if state:
        # state мог записать «исходной» нашу же старую копию — показываем
        # настоящую исходную, иначе описание профиля сравнивает не с тем
        state = _repair_state_original(state)[0]
    data: dict = {
        "active_scheme": active,
        "active_is_clone": _is_own_clone(active),
        "profile": None,
        "clone_scheme": None,
        "values": read_values(active),
    }
    try:
        data["active_name"] = scheme_name(active)
    except OSError:
        data["active_name"] = ""
    if state:
        clone = state.get("clone_scheme")
        # профиль считаем применённым, только если активна именно его копия:
        # после ручного выбора другой схемы state ещё жив, но профиль уже нет
        if clone and str(clone).upper() == active.upper():
            data["profile"] = state.get("profile")
        data["clone_scheme"] = clone
        data["original_scheme"] = state.get("original_scheme")
        data["applied_at"] = state.get("applied_at")
        data["applied_values"] = (state.get("values")
                                  if isinstance(state.get("values"), dict) else None)
        orig = state.get("original_scheme")
        try:
            data["original_values"] = read_values(orig) if orig else None
        except OSError:
            data["original_values"] = None
    if problem:
        # «файл есть, но непригоден» — не то же самое, что «профиль не применён»:
        # откатывать нечем, а клон схемы с нашими настройками может быть жив
        data["state_problem"] = problem
    return data


# --------------------------------------------------------------------------
# Высокоуровневые операции (для компаньона)
# --------------------------------------------------------------------------


def apply_profile(profile_id: str, custom: Optional[dict] = None) -> dict:
    """Клонирует активную схему, пишет профиль, активирует клон.

    Возвращает state-словарь (сохраняется в STATE_FILE для отката).
    Данные отката сохраняются до изменения настроек и активации клона.

    Повторное применение не плодит копии: если активна наша же копия и файл
    состояния помнит настоящую исходную схему, профиль пишется в эту копию.
    Иначе копия создаётся заново, а прошлая (уже не активная) удаляется.
    """
    if profile_id not in PROFILES and profile_id != "custom":
        raise ValueError(i18n.t("неизвестный профиль: {v0}", v0=profile_id))
    values = dict(custom if profile_id == "custom" else PROFILES[profile_id])

    prev = load_state() or {}
    current = get_active_scheme()

    if _is_own_clone(current):
        # активна наша копия, а state её не помнит (потерян/повреждён) или помнит:
        # профиль пишем в неё саму, а не клонируем клон. Иначе имя растёт
        # гармошкой «Gammadrilon — Gammadrilon — …», а в списке схем Windows
        # копится по схеме на каждое применение.
        reuse = True
        clone = current
        original = original_for_clone(current, prev)
        if original.upper() == clone.upper():
            original = ""       # исходную узнать не удалось — вернёмся к переименованию
    else:
        reuse = False
        original = current
        clone = duplicate_scheme(original)

    state = {
        "version": 1,
        "original_scheme": original,
        "clone_scheme": clone,
        "profile": profile_id,
        "custom": custom,
        "values": values,
        "applied_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    try:
        save_state(state)
    except Exception:
        if not reuse:
            delete_scheme(clone)
        raise

    try:
        # Метка помогает найти копию в панели Windows и при потере state.
        rename_scheme(clone, clone_name(original or clone))
        res = write_values(clone, values)
        if res["failed"]:
            raise OSError(i18n.t("не удалось записать настройки: {v0}", v0=res['failed']))
        if not set_active_scheme(clone):
            raise OSError(i18n.t("PowerSetActiveScheme не сработал"))
    except Exception:
        # При неудачной компенсации оставляем запись, по которой сторож может
        # вернуть исходную схему. Прошлый профиль относится только к своему клону.
        try:
            if not reuse and delete_scheme(clone):
                if prev:
                    save_state(prev)
                else:
                    clear_state()
            elif (reuse and prev.get("values")
                  and str(prev.get("clone_scheme") or "").upper() == clone.upper()):
                reverted = write_values(clone, prev["values"])
                if not reverted["failed"]:
                    save_state(prev)
                else:
                    save_state({**state, "profile": None})
            else:
                save_state({**state, "profile": None})
        except Exception:  # noqa: BLE001 — the rollback record is still available
            pass
        raise

    # В системе не должно оставаться других наших копий. Одну прошлую копию
    # убирал и прежний код, но остатки от старых версий и потерянного state
    # оставались жить в списке схем Windows — теперь вычищаем всё лишнее.
    try:
        for leftover in list_clones(include_tracked=True):
            guid = leftover["guid"]
            if guid.upper() not in (clone.upper(), (original or "").upper()):
                delete_scheme(guid)
    except Exception:  # noqa: BLE001
        pass
    return state


def restore_report(state: Optional[dict] = None) -> dict:
    """Откат + честный отчёт: ``{ok, applied, note, clones}``.

    * ``ok`` — откат завершён: схема возвращена, клон удалён, файл состояния убран;
    * ``applied`` — было ли что откатывать;
    * ``note`` — что именно не получилось ("" — всё хорошо);
    * ``clones`` — свои копии схем, найденные в системе (могут остаться от старой
      версии или из-за потерянного файла состояния).

    При неполном откате файл состояния **остаётся**: он и есть признак того, что
    остаток профиля жив. Значит следующая сессия попробует снова, а UI/компаньон
    скажут причину. Раньше state удалялся всегда — повторной попытки не было,
    и о неудаче не узнавал никто.
    """
    st, problem = read_state_report() if state is None else (state, "")
    if not st:
        clones = list_clones()
        note = ""
        if problem:
            note = i18n.t("файл состояния питания непригоден: {v0}", v0=problem)
        if clones:
            names = ", ".join(c["name"] for c in clones)
            extra = i18n.t("в системе осталась наша копия схемы питания: {v0}", v0=names)
            note = f"{note}. {extra}" if note else extra
        return {"ok": not note, "applied": False, "note": note, "clones": clones}

    st, repaired = _repair_state_original(st)
    if repaired:
        try:
            save_state(st)
        except OSError:
            pass        # откат важнее: файл обновится при следующей уборке

    problems = []
    orig = str(st.get("original_scheme") or "")
    clone = str(st.get("clone_scheme") or "")
    try:
        active = get_active_scheme()
    except OSError:
        active = ""
    clone_active = bool(clone and active and clone.upper() == active.upper())
    switched = False
    if orig and (not clone or clone_active):
        try:
            scheme_guids = {g.upper() for g in list_schemes()}
        except OSError:
            scheme_guids = None
        orig_exists = scheme_guids is None or orig.upper() in scheme_guids
        if orig_exists and set_active_scheme(orig):
            switched = True
        else:
            # пользователь мог удалить исходную схему: тогда в неё не вернуться.
            # Ищем другую обычную схему, а если её нет — копию ниже оставим
            # обычной (снимем метку), но не оставим state и копию навсегда.
            fallback = original_for_clone(clone, st) if clone else ""
            if (fallback and fallback.upper() != clone.upper()
                    and fallback.upper() != orig.upper()
                    and set_active_scheme(fallback)):
                switched = True
            elif orig_exists:
                problems.append(i18n.t("не удалось вернуть исходную схему {v0}", v0=orig))
    if not problems and clone and clone.upper() != orig.upper():
        if delete_scheme(clone) or clone.upper() not in {g.upper() for g in list_schemes()}:
            pass
        elif not orig or (clone_active and not switched):
            # исходную схему вернуть некуда (удалена/не узнать), а копию нельзя
            # удалить, пока она активна: снимаем метку, чтобы она осталась
            # обычной схемой, а не вечным «Gammadrilon — …» в списке Windows
            base = display_scheme_name(_scheme_name_safe(clone)) or i18n.t("схема питания")
            if not rename_scheme(clone, base):
                problems.append(i18n.t("не удалось удалить клон схемы {v0}", v0=clone))
        else:
            problems.append(i18n.t("не удалось удалить клон схемы {v0}", v0=clone))
    if problems:
        # state не трогаем: попробуем откатить снова, а не «забудем» остаток
        return {"ok": False, "applied": True, "note": "; ".join(problems), "clones": []}
    if not clear_state():
        return {"ok": False, "applied": True,
                "note": i18n.t("не удалось убрать файл состояния {v0}", v0=STATE_FILE),
                "clones": []}
    return {"ok": True, "applied": True, "note": "", "clones": []}


def restore(state: Optional[dict] = None) -> bool:
    """Вернуть исходную схему и удалить клон. Идемпотентно (см. restore_report)."""
    return restore_report(state)["ok"]


# --------------------------------------------------------------------------
# CLI для отладки: python gd_power.py read|state|schemes|clones|clean-clones|
#                 clone-test|clone-mark-test|apply <id>|restore
# --------------------------------------------------------------------------

if __name__ == "__main__":
    import sys

    cmd = sys.argv[1] if len(sys.argv) > 1 else "read"

    if cmd == "read":
        a = get_active_scheme()
        print("active:", a)
        print(json.dumps(read_values(a), indent=2, ensure_ascii=False))
    elif cmd == "clone-test":
        a = get_active_scheme()
        c = duplicate_scheme(a)
        print("original:", a)
        print("clone:", c)
        print("clone values:", json.dumps(read_values(c), ensure_ascii=False))
        print("deleted:", delete_scheme(c))
    elif cmd == "apply":
        print(json.dumps(apply_profile(sys.argv[2]), indent=2, ensure_ascii=False))
    elif cmd == "restore":
        print(json.dumps(restore_report(), indent=2, ensure_ascii=False))
    elif cmd == "state":
        st, problem = read_state_report()
        print("state:", json.dumps(st, ensure_ascii=False))
        print("problem:", problem or "—")
    elif cmd == "schemes":
        for guid in list_schemes():
            print(guid, scheme_name(guid))
    elif cmd == "clones":
        print(json.dumps(list_clones(), indent=2, ensure_ascii=False))
    elif cmd == "clean-clones":
        print(json.dumps(cleanup_clones(), indent=2, ensure_ascii=False))
    elif cmd == "clone-mark-test":
        # проверка метки на живой системе: клон создаётся, называется, удаляется
        a = get_active_scheme()
        c = duplicate_scheme(a)
        renamed = rename_scheme(c, clone_name(a))
        found = [x for x in list_clones() if x["guid"] == c]
        removed, note = remove_clone(c)
        print("clone:", c)
        print("renamed:", renamed, "| named:", scheme_name(c))
        print("found by mark:", found)
        print("removed:", removed, note)
    else:
        # i18n: skip (CLI-подсказка для разработчика, не UI)
        print("команды: read | clone-test | clone-mark-test | schemes | clones | "
              "clean-clones | state | apply <eco|normal|boost> | restore")
