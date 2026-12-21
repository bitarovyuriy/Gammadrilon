# -*- coding: utf-8 -*-
"""З2: разные экземпляры HelperClient делят один запуск и одну сессию.

Датчики, GPU и восстановление буста создают собственные HelperClient.
Общий замок запуска должен не дать им одновременно поднять двух помощников
на одном порту и перезаписать общий файл сессии разными токенами.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import gd_helper  # noqa: E402


def test_two_clients_launch_one_helper_and_share_session(tmp_path, monkeypatch):
    session = tmp_path / "gpu_session.json"
    first = gd_helper.HelperClient(session_file=session)
    second = gd_helper.HelperClient(session_file=session)

    launches = []
    saves = []
    launched = {}
    helpers = {}
    launch_started = threading.Event()
    release_launch = threading.Event()
    both_ready = threading.Barrier(2)
    real_sleep = time.sleep

    class FakeConnection:
        def __init__(self, token: str) -> None:
            self.token = token
            self.closed = False
            self.request = None

        def send_bytes(self, payload: bytes) -> None:
            self.request = json.loads(payload.decode("utf-8"))

        def poll(self, _timeout=None) -> bool:
            return True

        def recv_bytes(self, _maxlength) -> bytes:
            reply = {"ok": True, "token": self.token, "echo": self.request}
            return json.dumps(reply).encode("utf-8")

        def close(self) -> None:
            self.closed = True

    def fake_launch(client, port: int, token: str) -> None:
        launches.append((port, token))
        launch_started.set()
        assert release_launch.wait(5)
        launched[port] = token

    def fake_client(address, family=None, authkey=None):
        port = address[1]
        token = launched.get(port)
        if token is None or authkey != bytes.fromhex(token):
            raise OSError("помощник на этом порту не запущен")
        helper = helpers.setdefault(port, {"token": token, "connections": 0})
        helper["connections"] += 1
        return FakeConnection(token)

    original_save = gd_helper.HelperClient._save_session

    def spy_save(client, port: int, token: str) -> None:
        saves.append((port, token))
        original_save(client, port, token)

    # Цикл ожидания помощника не должен растягивать тест на секунды.
    class FastTime:
        sleep = staticmethod(lambda _seconds: None)
        monotonic = staticmethod(time.monotonic)

    monkeypatch.setattr(gd_helper.HelperClient, "_launch", fake_launch)
    monkeypatch.setattr(gd_helper.HelperClient, "_save_session", spy_save)
    monkeypatch.setattr(gd_helper, "Client", fake_client)
    monkeypatch.setattr(gd_helper, "time", FastTime)

    replies = {}

    def call_helper(name: str, client: gd_helper.HelperClient) -> None:
        both_ready.wait(5)
        replies[name] = client.call({"cmd": "ping"}, timeout=5.0)

    with ThreadPoolExecutor(max_workers=2) as workers:
        first_job = workers.submit(call_helper, "first", first)
        second_job = workers.submit(call_helper, "second", second)
        try:
            assert launch_started.wait(5)
            # Даём второму потоку дойти до общего замка запуска.
            real_sleep(0.2)
            assert len(launches) == 1, "два клиента не должны запускать двух помощников"
            assert not session.exists(), "сессия не пишется до подключения"
        finally:
            release_launch.set()
        first_job.result(timeout=5)
        second_job.result(timeout=5)

    assert len(launches) == 1
    port, token = launches[0]
    assert port == gd_helper.TCP_PORT
    assert len(helpers) == 1
    assert helpers[port]["connections"] == 2, "оба клиента подключились к одному помощнику"

    assert replies["first"]["ok"] is True
    assert replies["second"]["ok"] is True
    assert replies["first"]["token"] == token
    assert replies["second"]["token"] == token
    assert first.token == second.token == token
    assert first.port == second.port == port

    assert saves == [(port, token)], "файл сессии не должен перезаписываться вторым токеном"
    assert json.loads(session.read_text(encoding="utf-8")) == {
        "port": port,
        "token": token,
        "ui_pid": os.getpid(),
    }

    # Третий клиент (например, восстановление буста) переиспользует сессию.
    third = gd_helper.HelperClient(session_file=session)
    third_reply = third.call({"cmd": "ping"}, timeout=5.0)
    assert third_reply["ok"] is True
    assert third.token == token
    assert len(launches) == 1
    assert saves == [(port, token)]
