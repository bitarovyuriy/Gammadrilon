"""Проверенные операции питания. Выполняются в рабочем потоке, без зависимости от Qt."""
from __future__ import annotations

import math

import gd_gpu
import gd_i18n as i18n
import gd_power


def _number(value):
    return type(value) in (float, int) and math.isfinite(value) and value > 0


def read(kind):
    data = gd_power.state_snapshot() if kind == "cpu" else gd_gpu.read_state()
    return data if isinstance(data, dict) else {}


def cpu_matches(data, values):
    actual = data.get("values") or {}
    return bool(values) and all((actual.get(key) or {}).get(supply) == value
                                for key, value in values.items() for supply in ("ac", "dc"))


def same(kind, old, now):
    """Игнорируем телеметрию, но не подмену устройства или смену схемы питания."""
    if not old or not now:
        return False
    if kind == "cpu":
        return bool(old.get("active_scheme")) and all(old.get(k) == now.get(k) for k in
                                                     ("active_scheme", "profile", "values", "original_scheme"))
    return (bool(old.get("uuid")) and old.get("uuid") == now.get("uuid")
            and _number(old.get("pl")) and _number(now.get("pl")) and abs(old["pl"] - now["pl"]) < 0.01)


def gpu_in_range(data, watts):
    low, high = data.get("pl_min"), data.get("pl_max")
    return (_number(watts) and _number(low) and _number(high) and low <= watts <= high)


def reversible(kind, before):
    if kind == "gpu":
        return bool(before.get("uuid")) and gpu_in_range(before, before.get("pl"))
    if not before.get("active_scheme") or before.get("state_problem"):
        return False
    if not before.get("active_is_clone"):
        return not before.get("profile")
    profile = before.get("profile")
    return (bool(before.get("original_scheme")) and before.get("active_scheme") == before.get("clone_scheme")
            and cpu_matches(before, gd_power.PROFILES.get(profile)))


def previous_payload(kind, before):
    if not reversible(kind, before):
        return None
    if kind == "gpu":
        return {"v": 1, "cmd": "apply", "pl": before["pl"]}
    if before.get("profile"):
        return {"cmd": "apply", "profile": before["profile"]}
    return {"cmd": "restore"}


def verify(kind, payload, before, after, original=None):
    if kind == "gpu":
        target = payload.get("pl") if payload["cmd"] == "apply" else (original or {}).get("pl")
        return (bool(before.get("uuid")) and before.get("uuid") == after.get("uuid")
                and _number(target) and _number(after.get("pl")) and abs(target - after["pl"]) < 0.01)
    if payload["cmd"] == "restore":
        target = before.get("original_scheme") if before.get("active_is_clone") else before.get("active_scheme")
        return (bool(target) and str(after.get("active_scheme")).lower() == target.lower()
                and not after.get("active_is_clone") and not after.get("profile"))
    name = payload.get("profile")
    values = payload.get("custom") if name == "custom" else gd_power.PROFILES.get(name)
    return (bool(after.get("active_scheme")) and after.get("active_scheme") == after.get("clone_scheme")
            and after.get("profile") == name and cpu_matches(after, values))


def perform(kind, client, payload, *, background=False, expected=None):
    """Успех — положительный ответ *и* новое чтение. None — исход неизвестен."""
    sent = False
    before = {}
    try:
        before = read(kind)
        if expected is not None and not same(kind, expected, before):
            return {"ok": False, "error": i18n.t("Параметры уже изменились. Обновите данные.")}
        call = client.call_existing if background else client.call
        original = None
        if kind == "gpu":
            if payload["cmd"] == "apply" and not gpu_in_range(before, payload.get("pl")):
                return {"ok": False, "error": i18n.t("Лимит вне диапазона или драйвер не сообщил границы.")}
            if payload["cmd"] == "restore":
                snap = call({"v": 1, "cmd": "status"}, timeout=10)
                if snap.get("ok") is not True:
                    return snap
                original = (snap.get("data") or {}).get("original") or {}
                if not original:
                    return {"ok": False, "error": i18n.t("Нет сохранённого лимита GPU.")}
        sent = True
        response = call(payload, timeout=None)
        if not isinstance(response, dict):
            raise ValueError(i18n.t("Некорректный ответ помощника."))
        if response.get("ok") is not True:
            return {**response, "ok": False if response.get("ok") is False else None, "before": before}
        after = read(kind)
        details = {**response, "before": before, "after": after}
        if not verify(kind, payload, before, after, original):
            details.update(ok=None, error=i18n.t("Повторное чтение не подтвердило изменение {v0}.", v0=kind.upper()))
        return details
    except Exception as exc:  # noqa: BLE001 — обрыв IPC после записи не равен отказу
        return {"ok": None if sent else False, "error": str(exc), "before": before}


def describe(kind, data):
    if kind == "gpu":
        return i18n.t("{v0} Вт", v0=data["pl"]) if _number(data.get("pl")) else "—"
    name = data.get("profile") or data.get("active_name") or data.get("active_scheme") or "—"
    limit = ((data.get("values") or {}).get("max_state") or {}).get("ac")
    return f"{name} · {limit}%" if limit is not None else str(name)


def record(page, kind, reply, target, source, *, restore=False):
    import gd_journal

    before, after = reply.get("before") or {}, reply.get("after") or {}
    recorder = getattr(page, "record_device_change", None)
    if recorder is not None:
        recorder(kind, before, after, target, source, restore=restore)
    else:
        gd_journal.record("restore" if restore else ("cpu_profile" if kind == "cpu" else "gpu_pl"),
                          target, describe(kind, before), describe(kind, after), source=source, reversible=False)


def finish(response, update, on_done):
    if not isinstance(response, dict):
        response = {"ok": None, "error": str(response) or i18n.t("Не подтверждено")}
    try:
        update(response)
    finally:
        if on_done is not None:
            on_done(response)
