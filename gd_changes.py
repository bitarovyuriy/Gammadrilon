"""Проверяемые изменения и снимки сеанса. Здесь нет Qt и чтения команд из журнала."""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from typing import Any

import gd_devices
import gd_gpu
import gd_hz
import gd_i18n as i18n
import gd_power

# При смене режима монитора может сброситься LUT. Применяем цвет последним.
ORDER = ("cpu", "gpu", "ddc", "hz", "gamma")


@dataclass(frozen=True)
class Color:
    ramps: dict
    values: tuple | None
    bypass: bool = False
    preset: str | None = None


@dataclass(frozen=True)
class Light:
    monitor: object
    level: int


@dataclass
class Result:
    ok: bool = True
    note: str = ""
    before: dict = field(default_factory=dict)
    after: dict = field(default_factory=dict)
    skipped: dict = field(default_factory=dict)
    conflicts: set = field(default_factory=set)
    failed: dict = field(default_factory=dict)

    def fail(self, key, reason):
        self.ok = False
        self.failed[str(key)] = str(reason)
        self.note = "; ".join(filter(None, (self.note, f"{key.upper()}: {reason}")))


def target_label(key) -> str:
    """Короткое имя устройства/параметра для итога режима."""
    return {
        "gamma": i18n.t("Гамма"),
        "gpu": "GPU",
        "cpu": "CPU",
        "ddc": "DDC",
        "hz": i18n.t("Частота экрана"),
    }.get(str(key), str(key).upper())


def _reason_text(key: str, error) -> str:
    text = str(error or "").strip()
    if key == "gpu" and text:
        try:
            import gd_gpu_reason

            info = gd_gpu_reason.describe(text)
            if info.get("category") != gd_gpu_reason.UNKNOWN:
                return str(info.get("reason") or text)
        except Exception:  # noqa: BLE001 — причина не должна ломать итог
            pass
    if len(text) > 160:
        text = text[:157].rstrip() + "…"
    return text or i18n.t("причина неизвестна")


def outcome(result: Result, title: str, preview: bool = False) -> str:
    """Итог режима: что применено, что нет и почему (для UI и журнала).

    В предпросмотре применённое — временное и не называется итоговым успехом.
    """
    after = result.after if isinstance(result.after, dict) else {}
    applied = [key for key in list(ORDER) + sorted(set(after) - set(ORDER)) if key in after]
    failed = dict(getattr(result, "failed", {}) or {})
    skipped = dict(getattr(result, "skipped", {}) or {})
    keys = list(ORDER) + sorted((set(failed) | set(skipped)) - set(ORDER))
    missing = []
    for key in keys:
        if key in failed:
            reason = failed[key]
        elif key in skipped:
            reason = skipped[key]
        else:
            continue
        missing.append(f"{target_label(key)} — {_reason_text(str(key), reason)}")
    parts: list[str] = []
    if applied:
        labels = ", ".join(target_label(key) for key in applied)
        parts.append(i18n.t("временно применено: {v0}", v0=labels) if preview else
                     i18n.t("применено: {v0}", v0=labels))
    elif result.ok and not missing:
        parts.append(i18n.t("ничего не применено"))
    if missing:
        parts.append(i18n.t("не применено: {v0}", v0="; ".join(missing)))
    if not parts:
        parts.append(result.note or i18n.t("ничего не применено"))
    return f"{title}: " + "; ".join(parts)


def describe(key, value):
    if key == "gamma":
        if value.bypass:
            return i18n.t("Без коррекции цвета")
        if not value.values:
            return i18n.t("Таблица монитора")
        b, c, g, t, s = value.values
        return i18n.t("Яркость {b}% · контраст {c}% · γ {g} · {t} K · тени {s}%",
                      b=round(b * 100), c=round(c * 100), g=round(g, 3), t=t, s=s)
    if key == "hz":
        return i18n.t("{v0} Гц", v0=value)
    if key == "ddc":
        return f"DDC {value.level}%"
    return key.upper() + " " + gd_devices.describe(key, value)


def summary(states):
    return "; ".join(describe(key, value) for key, value in states.items())


def not_ready():
    return ValueError(i18n.t("Нет данных для безопасного возврата."))


def mismatch():
    return ValueError(i18n.t("Параметры уже изменились. Обновите данные."))


@contextmanager
def keep_color(gamma):
    """Смена Гц может сбросить LUT. Защищаем таблицу на момент записи, а не из журнала."""
    saved = gamma.snapshot() if gamma is not None else None
    try:
        yield
    finally:
        if saved and not gamma.matches(gamma.snapshot(), saved):
            if not gamma.restore_snapshot(saved, remember=False):
                raise ValueError(i18n.t("Не удалось подтвердить возврат исходной таблицы цвета."))


class Devices:
    """Один снимок зависимостей для воркера. Никаких обращений к виджетам из потока."""

    def __init__(self, *, cpu=None, gpu=None, monitor=None, gamma=None, values=None, bypass=False,
                 preset=None, gpu_profile=None, background=False, keep=False, persist=False):
        self.clients: dict[str, Any] = {"cpu": cpu, "gpu": gpu}
        self.monitor: Any = monitor
        self.gamma: Any = gamma
        self.values, self.bypass, self.preset = values, bypass, preset
        self.gpu_profile = gpu_profile
        self.background, self.keep, self.persist = background, keep, persist

    def same(self, key, left, right):
        if key in self.clients:
            return gd_devices.same(key, left, right)
        if key == "gamma":
            return self.gamma.matches(left.ramps, right.ramps)
        if key == "ddc":
            return left.monitor is right.monitor and left.level == right.level
        return left == right

    def read(self, key):
        if key in self.clients:
            if self.clients[key] is not None:
                state = gd_devices.read(key)
                if gd_devices.reversible(key, state):
                    if key == "gpu" and self.gpu_profile:
                        target = gd_gpu.profile_target(state, self.gpu_profile)
                        if target.get("pl") == state["pl"]:
                            return {**state, "profile": self.gpu_profile}
                    return state
        elif key == "gamma" and self.gamma is not None:
            ramps = self.gamma.snapshot()
            if ramps:
                return Color(ramps, self.values, self.bypass, self.preset)
        elif key == "ddc" and self.monitor is not None:
            level = self.monitor.brightness()
            if type(level) is int and 0 <= level <= 100:
                return Light(self.monitor, level)
        elif key == "hz":
            current = gd_hz.refresh_rate()
            if current and current > 1:
                return current
        raise not_ready()

    def prepare(self, key, value, before):
        if key in self.clients:
            if isinstance(value, dict):
                payload = gd_devices.previous_payload(key, value)
                if payload is None or (key == "gpu" and value["uuid"] != before["uuid"]):
                    raise not_ready()
                if key == "cpu" and payload["cmd"] == "restore" and (
                        value["active_scheme"] != before.get("original_scheme")):
                    raise mismatch()
            elif key == "cpu" and value in gd_power.PROFILES:
                payload = {"cmd": "apply", "profile": value}
            elif key == "gpu" and value in gd_gpu.GPU_PROFILES:
                if value == "default" and not before.get("pl_default"):
                    raise not_ready()
                target = gd_gpu.profile_target(before, value)
                payload = {"v": 1, "cmd": "apply", **target}
            else:
                raise not_ready()
            if key == "gpu":
                if not gd_devices.gpu_in_range(before, payload.get("pl")):
                    raise not_ready()
                payload["keep_on_exit"] = self.keep
            if self.background:
                client = self.clients[key]
                live = client.has_session() if key == "gpu" else client.alive()
                if not live:
                    raise ValueError(i18n.t("компаньон не запущен"))
            if key == "gpu":
                # Имя — для возврата выбора в UI, в протоколе помощника только ватты.
                return payload, value.get("profile") if isinstance(value, dict) else value
            return payload
        if key == "gamma":
            if isinstance(value, Color):
                if value.ramps.keys() != before.ramps.keys():
                    raise mismatch()
                return value
            if value == "original":
                ramps = self.gamma.original()
                if not ramps:
                    raise not_ready()
                return Color(ramps, before.values, True, before.preset)
            b, c, g, t, strength = value
            ramp = self.gamma.build_ramp(b, c, g, t, strength / 400)
            return Color(dict.fromkeys(before.ramps, ramp), value)
        if key == "ddc":
            if isinstance(value, Light):
                if value.monitor is not self.monitor:
                    raise mismatch()
                return value.level
            if type(value) is int and 0 <= value <= 100:
                return value
        if key == "hz":
            rates = [n for n in gd_hz.supported_rates() if n > 1]
            if before not in rates:
                raise not_ready()
            rate = max(rates) if value == "max" else value
            if type(rate) is not int or rate not in rates:
                raise ValueError(i18n.t("Частота недоступна для текущего разрешения."))
            ok, note = gd_hz.set_refresh(None, rate, test_only=True, persist=False)
            if not ok:
                raise ValueError(note)
            return rate
        raise not_ready()

    def write(self, key, value, before):
        if key in self.clients:
            if key == "gpu":
                value, profile = value
            response = gd_devices.perform(key, self.clients[key], value, background=self.background, expected=before)
            if response.get("ok") is not True:
                raise ValueError(response.get("error") or i18n.t("Не подтверждено"))
            if key == "gpu":
                self.gpu_profile = profile
                return {**response["after"], "profile": profile}
            return response["after"]
        if key == "gamma":
            if not self.gamma.restore_snapshot(value.ramps):
                raise ValueError(i18n.t("гамма не применена"))
            self.values, self.bypass, self.preset = value.values, value.bypass, value.preset
        elif key == "ddc":
            if not self.monitor.set_brightness(value):
                raise ValueError(i18n.t("монитор не принял яркость"))
        elif key == "hz":
            ok, note = gd_hz.set_refresh(None, value, persist=self.persist)
            if not ok:
                raise ValueError(note)
        actual = self.read(key)
        if key == "ddc":
            match = abs(actual.level - value) <= 1
        else:
            match = self.same(key, actual, value)
        if not match:
            raise ValueError(i18n.t("Повторное чтение не подтвердило изменение {v0}.", v0=key.upper()))
        return actual


def _same(port, key, left, right):
    compare = getattr(port, "same", None)
    return compare(key, left, right) if compare else left == right


def _prepare(port, targets, expected, optional, result):
    prepared = {}
    for key in targets.keys() - set(ORDER):
        result.fail(key, not_ready())
    for key in ORDER:
        if key not in targets:
            continue
        try:
            current = port.read(key)
            if key in expected and not _same(port, key, current, expected[key]):
                result.conflicts.add(key)
                raise mismatch()
            prepared[key] = (current, port.prepare(key, targets[key], current))
        except Exception as exc:  # noqa: BLE001 — отказ одного устройства не мешает возврату других
            if key in optional:
                result.skipped[key] = str(exc)
            else:
                result.fail(key, exc)
    return prepared


def _apply(port, prepared, result, *, returning):
    for key, (before, target) in prepared.items():
        try:
            # После возможного UAC повторно проверяем и цвет: его мог изменить другой процесс.
            if not _same(port, key, port.read(key), before):
                result.conflicts.add(key)
                raise mismatch()
            with keep_color(getattr(port, "gamma", None)) if key == "hz" else nullcontext():
                after = port.write(key, target, before)
                # Частота уже подтверждена: при сбое возврата LUT её тоже надо откатить.
                result.before[key] = before
                result.after[key] = after
            if returning and not _same(port, key, after, returning[key]):
                raise ValueError(i18n.t("Не подтверждено"))
        except Exception as exc:  # noqa: BLE001 — после ошибки продолжаем только возврат
            result.fail(key, exc)
            if not returning:
                break


def restore(port, before, expected):
    """Отмена — сравнить с подтверждённым результатом; чужие изменения не затирать."""
    result = Result()
    if not before or before.keys() != expected.keys():
        return Result(False, str(not_ready()))
    prepared = _prepare(port, before, expected, (), result)
    _apply(port, prepared, result, returning=before)
    return result


def change(port, targets, *, optional=(), expected=None):
    result = Result()
    prepared = _prepare(port, targets, expected or {}, optional, result)
    if not prepared and result.ok:
        result.fail("—", not_ready())
    if result.ok:
        _apply(port, prepared, result, returning=None)
    if not result.ok and result.after:
        undone = restore(port, result.before, result.after)
        for key in undone.after:
            result.before.pop(key)
            result.after.pop(key)
        if not undone.ok:
            result.fail(i18n.t("Откат"), undone.note)
    return result


class History:
    """JSONL — только текст. Полномочие на откат существует в памяти этого запуска."""

    def __init__(self):
        self._active = {}

    def invalidate(self, keys):
        for ident, (_, before, _) in list(self._active.items()):
            if before.keys() & set(keys):
                del self._active[ident]

    def add(self, entry, before, after):
        self.invalidate(before)
        if entry.get("reversible") is True and before and before.keys() == after.keys():
            self._active[entry["id"]] = (dict(entry), dict(before), dict(after))

    def lookup(self, entry):
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
            return None
        data = self._active.get(entry["id"])
        return data[1:] if data and data[0] == entry else None
