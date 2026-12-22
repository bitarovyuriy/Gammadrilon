# -*- coding: utf-8 -*-
"""Причина отказа при переключении GPU — одна классификация для вкладки и плитки.

Сообщения слоёв (хелпер, сервис, сверка чтения) приходят уже локализованными
строками, а сырой вывод nvidia-smi — по-английски. Поэтому причины ищем по
характерным фразам обоих языков, а не по одному точному тексту. Плитка на
главном экране показывает короткую причину, полный текст остаётся в подсказке.
"""
from __future__ import annotations

import gd_i18n as i18n

RIGHTS = "rights"
DRIVER = "driver"
SNAPSHOT = "snapshot"
CONFLICT = "conflict"
BUSY = "busy"
UNCONFIRMED = "unconfirmed"
UNKNOWN = "unknown"

CATEGORIES = (RIGHTS, DRIVER, SNAPSHOT, CONFLICT, BUSY, UNCONFIRMED, UNKNOWN)

_SNAPSHOT_MARKERS = (
    "не удалось связать снимок",
    "сохранённого снимка",
    "не удалось сохранить снимок",
    "снимок gpu с конкретной картой",
    "could not match the gpu snapshot",
    "from the saved snapshot",
    "could not save the gpu rollback snapshot",
)

_RIGHTS_MARKERS = (
    "нужны права администратора",
    "хелпер не запустился",
    "компаньон не запущен",
    "companion is not running",
    "administrator rights",
    "helper did not start",
    "uac",
    "insufficient permissions",
    "does not have permission",
    "do not have permission",
    "отказано в доступе",
    "access is denied",
    "winerror 5",
)

_UNCONFIRMED_MARKERS = (
    "неизвестен",
    "неизвестно",
    "не подтверждено",
    "результат операции не подтверждён",
    "unconfirmed",
    "outcome is unknown",
)

_BUSY_MARKERS = (
    "уже выполняется",
    "уже запущена",
    "уже примен",
    "already running",
    "already being applied",
    "another operation",
)

_DRIVER_MARKERS = (
    "видеокарта не ответила",
    "gpu did not respond",
    "nvidia-smi",
    "nvml",
    "драйвер",
    "driver",
    "не сообщил",
    "reported no",
    "no power limits",
    "не удалось определить видеокарту",
    "could not identify the gpu",
    "вне диапазона",
    "out of range",
    "not supported",
    "не поддерживается",
    "failed to set",
    "terminating early",
    "код ",
    "code ",
)


def _has(text: str, markers: tuple[str, ...]) -> bool:
    return any(marker in text for marker in markers)


def classify(error: str | None) -> str:
    """Короткая категория причины по тексту ошибки (нижний регистр не нужен)."""
    text = (error or "").casefold()
    if not text.strip():
        return UNKNOWN
    if _has(text, _SNAPSHOT_MARKERS):
        return SNAPSHOT
    if _has(text, _RIGHTS_MARKERS):
        return RIGHTS
    if _has(text, _UNCONFIRMED_MARKERS):
        return UNCONFIRMED
    if _has(text, _BUSY_MARKERS):
        return BUSY
    if _has(text, _DRIVER_MARKERS):
        return DRIVER
    return UNKNOWN


def label(category: str, *, conflict: str = "") -> str:
    """Короткая человеческая причина для строки на главной."""
    if category == RIGHTS:
        return i18n.t("нужны права администратора")
    if category == DRIVER:
        return i18n.t("ошибка драйвера NVIDIA")
    if category == SNAPSHOT:
        return i18n.t("проблема со снимком отката")
    if category == CONFLICT:
        if conflict:
            return i18n.t("конфликт с {v0}", v0=conflict)
        return i18n.t("конфликт с другим приложением")
    if category == BUSY:
        return i18n.t("операция с GPU уже выполняется")
    if category == UNCONFIRMED:
        return i18n.t("результат операции не подтверждён")
    return i18n.t("видеокарта не ответила")


def describe(error: str | None = "", *, category: str | None = None,
             conflict: str | None = None) -> dict:
    """Структура для страницы и плитки: категория, короткая причина, полный текст.

    Явная категория важнее текста (например, если код сам знает, что драйвер
    не ответил). Если причину по тексту не узнать, но на ПК работает известный
    «перебиватель» лимита (MSI Afterburner и др.) — называем конфликт.
    """
    cat = category if category in CATEGORIES else classify(error)
    name = (conflict or "").strip()
    if cat == UNKNOWN and name:
        cat = CONFLICT
    if cat == CONFLICT and not name:
        name = ""
    reason = label(cat, conflict=name)
    return {
        "category": cat,
        "reason": reason,
        "detail": str(error or ""),
        "conflict": name,
    }
