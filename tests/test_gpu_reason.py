# -*- coding: utf-8 -*-
"""Причина отказа переключения GPU: классификация ошибок и показ на главной.

Главная раньше на любой сбой показывала «видеокарта не ответила». Теперь
плитка берёт короткую причину со страницы GPU: права, драйвер, конфликт с
другой программой или проблема со снимком отката.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import main as _gd_main  # noqa: E402,F401 — выставляет QT_PLUGIN_PATH до PyQt5
from PyQt5.QtWidgets import QApplication, QWidget  # noqa: E402

import gd_dashboard_ui as dash  # noqa: E402
import gd_gpu_reason as reason  # noqa: E402
import gd_i18n as i18n  # noqa: E402

_APP = QApplication.instance() or QApplication([])


def test_classify_gpu_failure_categories():
    cases = {
        "хелпер не запустился (нужны права администратора)": reason.RIGHTS,
        "нужны права администратора, а фоновое действие не поднимает UAC: откройте вкладку": reason.RIGHTS,
        "Setting power limit failed: Insufficient Permissions": reason.RIGHTS,
        "The current user does not have permission to perform this operation.": reason.RIGHTS,
        "nvidia-smi не найден": reason.DRIVER,
        "Драйвер не сообщил исходный лимит мощности. Изменение отменено.": reason.DRIVER,
        "Видеокарта не ответила: профиль не применён.": reason.DRIVER,
        "Драйвер не сообщил границы лимита: профиль не применён.": reason.DRIVER,
        "Не удалось связать снимок GPU с конкретной картой. Проверьте исходный лимит": reason.SNAPSHOT,
        "Сначала восстановите настройки видеокарты из сохранённого снимка.": reason.SNAPSHOT,
        "Could not save the GPU rollback snapshot.": reason.SNAPSHOT,
        "Результат изменения GPU неизвестен. Снимок для отката сохранён. x": reason.UNCONFIRMED,
        "операция уже выполняется": reason.BUSY,
        "": reason.UNKNOWN,
        None: reason.UNKNOWN,
    }
    for error, expected in cases.items():
        assert reason.classify(error) == expected, error


def test_describe_returns_short_reason_and_detail():
    failure = reason.describe("Сначала восстановите настройки видеокарты из сохранённого снимка.")
    assert failure["category"] == reason.SNAPSHOT
    assert failure["reason"] == i18n.t("проблема со снимком отката")
    assert "восстановите" in failure["detail"]


def test_conflict_used_only_when_error_is_unrecognized():
    assert reason.describe("", conflict="MSI Afterburner")["category"] == reason.CONFLICT
    assert reason.describe("", conflict="MSI Afterburner")["reason"] == "конфликт с MSI Afterburner"
    assert reason.describe("нужны права администратора", conflict="MSI Afterburner")["category"] == reason.RIGHTS
    assert reason.describe("", category=reason.CONFLICT)["reason"] == i18n.t("конфликт с другим приложением")


def test_explicit_category_wins_over_text():
    failure = reason.describe("непонятная ошибка", category=reason.DRIVER)
    assert failure["category"] == reason.DRIVER
    assert failure["reason"] == i18n.t("ошибка драйвера NVIDIA")


def test_reason_labels_have_english_translation():
    previous = i18n.current()
    try:
        i18n.set_language("en")
        assert reason.label(reason.RIGHTS) == "administrator rights required"
        assert reason.label(reason.DRIVER) == "NVIDIA driver error"
        assert reason.label(reason.SNAPSHOT) == "rollback snapshot problem"
        assert reason.label(reason.CONFLICT, conflict="MSI Afterburner") == "conflict with MSI Afterburner"
        assert reason.label(reason.CONFLICT) == "conflict with another application"
        assert reason.label(reason.BUSY) == "a GPU operation is already running"
        assert reason.label(reason.UNCONFIRMED) == "the operation result is unconfirmed"
        assert reason.label(reason.UNKNOWN) == "the GPU did not respond"
    finally:
        i18n.set_language(previous)


def test_known_overclocking_utility_is_detected(monkeypatch):
    import psutil

    class Proc:
        def __init__(self, name):
            self.info = {"name": name}

    def processes(attrs=None):
        return [Proc("explorer.exe"), Proc("GPU Tweak II.exe")]

    monkeypatch.setattr(psutil, "process_iter", processes)
    assert dash_gpu_detect_conflict() == "ASUS GPU Tweak"


def dash_gpu_detect_conflict():
    import gd_gpu_ui

    return gd_gpu_ui.GpuWidget._detect_conflict(SimpleNamespace())


class FakeSignal:
    def __init__(self):
        self.slots = []

    def connect(self, slot):
        self.slots.append(slot)

    def emit(self, name, ok):
        for slot in list(self.slots):
            slot(name, ok)


class FailurePage:
    def __init__(self, result=True):
        self.applied = []
        self.result = result
        self.failure = None
        self.profile_result = FakeSignal()

    def apply_profile(self, profile, *, source=None):
        self.applied.append(profile)
        return self.result

    def profile_failure(self):
        return self.failure


class FakeBoard(QWidget):
    host = None

    def __init__(self, page):
        super().__init__()
        self.page = page

    def ensure_page(self, key):
        return self.page


def _tile(page):
    return dash.GpuLimitTile("w.gpu_limit", FakeBoard(page))


def test_tile_shows_real_failure_reason_and_keeps_it_visible():
    page = FailurePage()
    tile = _tile(page)
    tile._pick("game")
    assert page.applied == ["game"]

    page.failure = {
        "category": reason.RIGHTS,
        "reason": i18n.t("нужны права администратора"),
        "detail": "хелпер не запустился (нужны права администратора)",
    }
    page.profile_result.emit("game", False)

    assert tile.line.text() == i18n.t("Профиль не применён: {v0}", v0="нужны права администратора")
    assert tile.line.toolTip() == page.failure["detail"]

    # Тик метрик не должен затирать причину отказа температурой/подсказкой.
    tile.update_metrics({"gpu": {"temp": 55, "pl": 300}})
    assert tile.line.text() == i18n.t("Профиль не применён: {v0}", v0="нужны права администратора")

    page.failure = None
    page.profile_result.emit("game", True)
    tile.update_metrics({"gpu": {"temp": 55, "pl": 340}})
    assert "55" in tile.line.text()


def test_tile_shows_reason_when_click_rejected_immediately():
    class RejectingPage(FailurePage):
        def apply_profile(self, profile, *, source=None):
            self.failure = {
                "category": reason.BUSY,
                "reason": i18n.t("операция с GPU уже выполняется"),
                "detail": "занято: операция уже выполняется",
            }
            return False

    page = RejectingPage()
    tile = _tile(page)
    tile._pick("quiet")

    assert tile.line.text() == i18n.t("Профиль не применён: {v0}", v0="операция с GPU уже выполняется")
    assert tile.line.toolTip() == "занято: операция уже выполняется"


def test_apply_done_records_failure_before_emitting_result():
    import gd_gpu_ui

    class Label:
        def __init__(self):
            self.text = ""

        def setText(self, text):  # noqa: N802 — имя из Qt
            self.text = text

    class Button:
        def setEnabled(self, on):  # noqa: N802 — имя из Qt
            pass

    page = SimpleNamespace(
        btn_apply=Button(), profile_result=FakeSignal(), profile_desc=Label(),
        conflict=None,
        _set_status=lambda *a, **k: None,
        _tick_later=lambda *a, **k: None,
        _journal=lambda *a, **k: None,
    )
    page.profile_failure = lambda: gd_gpu_ui.GpuWidget.profile_failure(page)
    page._apply_done = lambda resp, payload, name, autostart=False: gd_gpu_ui.GpuWidget._apply_done(
        page, resp, payload, name, autostart=autostart)

    events = []
    page.profile_result.connect(lambda name, ok: events.append((name, page.profile_failure())))
    page._apply_done({"ok": False, "error": "нужны права администратора"}, {"pl": 150}, "quiet")

    name, failure = events[0]
    assert name == "quiet"
    assert failure["category"] == reason.RIGHTS
    assert failure["reason"] == i18n.t("нужны права администратора")

    page.conflict = "MSI Afterburner"
    page._apply_done({"ok": None, "error": "Не удалось связать снимок GPU с конкретной картой"}, {"pl": 150}, "game")
    assert events[-1][1]["category"] == reason.SNAPSHOT
