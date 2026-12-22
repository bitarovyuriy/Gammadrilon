"""Одна фоновая проверка памяти на приложение, независимо от видимости вкладки."""
from __future__ import annotations

import time

import gd_bg
import gd_boost
import gd_i18n as i18n
import gd_journal
import gd_profiles


def settings(raw: dict) -> dict:
    def threshold(key):
        value = raw.get(key, 1024)
        return max(64, min(32768, value)) if type(value) is int else 1024

    return {"enabled": raw.get("enabled") is True, "standby_mb": threshold("standby_mb"),
            "free_mb": threshold("free_mb")}


def sample():
    import gd_memory

    sensors = gd_memory.MemorySensors()
    try:
        return sensors.sample()
    finally:
        sensors.close()


class AutoClean:
    def __init__(self, host):
        self.host = host
        self.timer = gd_bg.periodic(host, 5000, self.poll, self.done)
        self.generation = 0
        self.next_try = 0.0
        self.busy = False
        self.status = ""
        self.reload()

    def reload(self):
        self.generation += 1
        self.config = settings(gd_profiles._read_autoclean())
        self.status = ""
        if self.config["enabled"]:
            self.timer.start()
        else:
            self.timer.stop()

    def poll(self):
        return self.generation, sample()

    def done(self, result):
        if (not isinstance(result, tuple) or result[0] != self.generation or not self.config["enabled"]
                or self.host.is_quitting or getattr(self.host, "_reset_running", False) or self.busy
                or time.monotonic() < self.next_try):
            return
        page = getattr(self.host, "_utils_page", None)
        if any(gd_bg.is_running(w) for w in (getattr(page, "_worker", None),
                                            getattr(self.host, "_rule_purge_worker", None))):
            return
        snap = result[1]
        free, standby = snap.get("Free"), snap.get("Standby")
        if free is None or standby is None:
            self.status = i18n.t("Нет данных о свободной памяти или Standby.")
            return
        if not gd_boost.should_purge(free / 2**20, standby / 2**20,
                                     self.config["free_mb"], self.config["standby_mb"]):
            self.status = ""
            return
        self.next_try = time.monotonic() + 60
        self.busy = True
        self.status = i18n.t("Идёт очистка…")
        client = self.host._rule_client()
        # Только уже разрешённый помощник. Фоновый таймер не запрашивает UAC.
        gd_bg.submit(lambda: client.call_existing({"cmd": "purge_standby"}), self._done, parent=self.host)

    def _done(self, resp):
        self.busy = False
        resp = resp if isinstance(resp, dict) else {"error": str(resp)}
        ok = resp.get("ok") is True
        data = resp.get("data")
        if not isinstance(data, dict):
            data = {}
        self.status = (i18n.t("Standby очищен.") if ok else
                       i18n.t("Очистка не выполнена: {v0}", v0=resp.get("error") or "?"))
        gd_journal.record("memory_purge", "standby list", data.get("before"), data.get("after"),
                          why=self.status, source=i18n.t("правило автоочистки"), reversible=False)
