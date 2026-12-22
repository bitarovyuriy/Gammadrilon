"""Переключатель и правила: ожидание подтверждения, а не только запуска воркера."""
from __future__ import annotations

from typing import TYPE_CHECKING

import gd_i18n as i18n
import gd_journal
import gd_perf
import gd_toast

if TYPE_CHECKING:
    from main import MainWindow


def run_rule(host, rule):
    action = rule["action"]
    kind = action["kind"]
    name = rule.get("name") or i18n.t("правило")
    page = host._power_page if kind.startswith("cpu") else host._gpu_page
    profile = "restore" if kind.endswith("restore") else action.get("profile")

    def failed(reason):
        detail = i18n.t("«{v0}»: ошибка — {v1}", v0=name, v1=reason)
        host._report_failure(i18n.t("Правило «{v0}»: действие не выполнено.", v0=name), detail)
        return detail

    def finished(response):
        if response.get("ok") is not True:
            message = failed(response.get("error") or i18n.t("Не подтверждено"))
        elif kind == "cpu_profile":
            message = i18n.t("«{v0}»: профиль CPU применён", v0=name)
        elif kind == "gpu_profile":
            message = i18n.t("«{v0}»: профиль GPU применён", v0=name)
        elif kind == "cpu_restore":
            message = i18n.t("«{v0}»: схема CPU возвращена", v0=name)
        else:
            message = i18n.t("«{v0}»: лимит GPU возвращён", v0=name)
        host._log_rule_result(rule, message)

    source = i18n.t("Правило: {v0}", v0=name)
    if page.apply_profile(profile, source=source, on_done=finished, background=True) is not True:
        return failed(i18n.t("Операция не начата: занято или нет данных."))
    return None


class PerformanceControls:
    def _on_perf_toggle(self: MainWindow, *, source=None):
        if (getattr(self, "_perf_busy", False) or getattr(self, "_reset_running", False)
                or getattr(self, "is_quitting", False) or getattr(self, "_change_locked", False)):
            self.set_status(i18n.t("занято: операция уже выполняется"), ok=False)
            return
        self._perf_busy = True
        self.set_status(i18n.t("Переключаю профили…"))
        gd_perf.toggle(self.config, getattr(self, "_power_page", None), getattr(self, "_gpu_page", None),
                       on_done=self._perf_finished, source=source)

    def _perf_finished(self: MainWindow, report):
        self._perf_busy = False
        if getattr(self, "is_quitting", False):
            return
        tray = getattr(self, "tray", None)
        if tray is not None:
            tray.set_perf_limited(bool(self.config["settings"].get("perf_limited", False)))
        if not report["ok"]:
            text = (i18n.t("Переключатель производительности: {v0}", v0="; ".join(report["errors"]))
                    if report["errors"] else i18n.t("Переключатель производительности: профили не заданы"))
            applied = [kind.upper() for kind in ("cpu", "gpu") if report[kind]]
            if applied:
                text += " · " + i18n.t("Применено только: {v0}", v0=", ".join(applied))
            self.set_status(text, ok=False)
            gd_toast.show_toast(text, "warn")
            return
        self._save_config()
        limited = report["limited"]
        state = i18n.t("ограничение включено") if limited else i18n.t("ограничение снято")
        self._play_perf_sound(limited)
        text = i18n.t("Переключатель производительности: {v0}", v0=state)
        self.set_status(text, ok=True)
        gd_toast.show_toast(text, "ok")
        gd_journal.record("perf_toggle", state,
                          i18n.t("Производительность") if limited else i18n.t("Ограничение"),
                          i18n.t("Ограничение") if limited else i18n.t("Производительность"),
                          source=report.get("source") or i18n.t("горячая клавиша"), reversible=False)

    def _play_perf_sound(self: MainWindow, limited: bool) -> None:
        """Характерный звук переключателя (выключается настройкой perf_sound)."""
        try:
            if bool(self.config.get("settings", {}).get("perf_sound", True)):
                gd_perf.play_sound(limited)
        except Exception:  # noqa: BLE001
            pass
