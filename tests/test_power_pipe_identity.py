# -*- coding: utf-8 -*-
"""К1 ревью 3.6.3: клиент питания проверяет владельца сервера named pipe.

Заглушки kernel32/advapi32 подменяют системные вызовы: свой сервер (тот же
пользователь, сеанс и образ приложения) допускается, чужой — отклоняется до
отправки команд, ошибка любой проверки — безопасный отказ.
"""
from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import gd_power_ui  # noqa: E402


def _sid(*subs: int) -> bytes:
    return bytes([1, len(subs)]) + (5).to_bytes(6, "big") + b"".join(
        int(sub).to_bytes(4, "little") for sub in subs
    )


def _allowed_image() -> str:
    return sorted(gd_power_ui._expected_server_images())[0]


class FakeWinAPI:
    """Заглушка kernel32/advapi32: свой и серверный процессы с разными данными."""

    def __init__(self):
        self.own_pid = os.getpid()
        self.server_pid = self.own_pid + 4242
        image = _allowed_image()
        self.sessions = {self.own_pid: 1, self.server_pid: 1}
        self.sids = {
            self.own_pid: _sid(21, 100, 200, 300, 1000),
            self.server_pid: _sid(21, 100, 200, 300, 1000),
        }
        self.images = {self.own_pid: image, self.server_pid: image}
        self.fail = None
        self.closed = []
        self.open_handles = set()
        self._handles = {}
        self._tokens = {}
        self._next = 1000
        self.kernel32 = NS(
            GetNamedPipeServerProcessId=self.get_named_pipe_server_process_id,
            ProcessIdToSessionId=self.process_id_to_session_id,
            OpenProcess=self.open_process,
            CloseHandle=self.close_handle,
            QueryFullProcessImageNameW=self.query_full_process_image_name,
        )
        self.advapi32 = NS(
            OpenProcessToken=self.open_process_token,
            GetTokenInformation=self.get_token_information,
        )

    def _error(self, code: int = 5):
        ctypes.set_last_error(code)
        return False

    @staticmethod
    def _raw(handle) -> int:
        """ctypes передаёт HANDLE объектом, а словари заглушки хранят числа."""
        return int(getattr(handle, "value", handle))

    def _new_handle(self, pid: int) -> int:
        self._next += 1
        handle = self._next
        self._handles[handle] = pid
        self.open_handles.add(handle)
        return handle

    def get_named_pipe_server_process_id(self, handle, pid_ref):
        if self.fail == "GetNamedPipeServerProcessId":
            return self._error(6)
        pid_ref._obj.value = self.server_pid
        return True

    def process_id_to_session_id(self, pid, session_ref):
        if self.fail == "ProcessIdToSessionId":
            return self._error(6)
        session = self.sessions.get(pid)
        if session is None:
            return self._error(87)
        session_ref._obj.value = session
        return True

    def open_process(self, access, inherit, pid):
        if self.fail == "OpenProcess":
            self._error(5)
            return 0
        if pid not in self.sessions:
            self._error(87)
            return 0
        return self._new_handle(pid)

    def open_process_token(self, process, access, token_ref):
        if self.fail == "OpenProcessToken":
            return self._error(5)
        pid = self._handles.get(self._raw(process))
        if pid is None:
            return self._error(6)
        token = self._new_handle(pid)
        self._tokens[token] = pid
        token_ref._obj.value = token
        return True

    def get_token_information(self, token, info_class, buf, size, size_ref):
        if self.fail == "GetTokenInformation":
            return self._error(5)
        pid = self._tokens.get(self._raw(token))
        if pid is None or info_class != gd_power_ui._TOKEN_USER_CLASS:
            return self._error(87)
        sid = self.sids[pid]
        needed = ctypes.sizeof(gd_power_ui._TOKEN_USER) + len(sid)
        if buf is None:
            size_ref._obj.value = needed
            return False
        if size.value < needed:
            return self._error(122)
        sid_addr = ctypes.addressof(buf) + ctypes.sizeof(gd_power_ui._TOKEN_USER)
        ctypes.memmove(sid_addr, sid, len(sid))
        user = gd_power_ui._TOKEN_USER.from_buffer(buf)
        user.User.Sid = sid_addr
        size_ref._obj.value = needed
        return True

    def query_full_process_image_name(self, process, flags, buf, size_ref):
        if self.fail == "QueryFullProcessImageNameW":
            return self._error(5)
        pid = self._handles.get(self._raw(process))
        if pid is None:
            return self._error(6)
        path = self.images[pid]
        buf.value = path
        size_ref._obj.value = len(path)
        return True

    def close_handle(self, handle):
        value = self._raw(handle)
        self.closed.append(value)
        self.open_handles.discard(value)
        self._handles.pop(value, None)
        self._tokens.pop(value, None)
        return True


def install_winapi(monkeypatch, world: FakeWinAPI) -> None:
    monkeypatch.setattr(gd_power_ui, "_kernel32", world.kernel32)
    monkeypatch.setattr(gd_power_ui, "_advapi32", world.advapi32)


def fake_conn(handle: int = 77) -> Mock:
    conn = Mock()
    conn.fileno.return_value = handle
    return conn


def test_own_server_is_accepted(monkeypatch):
    world = FakeWinAPI()
    install_winapi(monkeypatch, world)

    assert gd_power_ui.verify_pipe_server(fake_conn()) is None
    assert not world.open_handles


def test_client_exchanges_json_with_verified_server(monkeypatch):
    world = FakeWinAPI()
    install_winapi(monkeypatch, world)
    conn = fake_conn()
    conn.poll.return_value = True
    monkeypatch.setattr(gd_power_ui, "Client", Mock(return_value=conn))
    sent = []
    monkeypatch.setattr(gd_power_ui.gd_helper, "send_message",
                        lambda c, obj: sent.append(obj))
    monkeypatch.setattr(gd_power_ui.gd_helper, "recv_message",
                        lambda c: {"ok": True, "data": "pong"})

    client = gd_power_ui.PowerClient(pipe="test")
    assert client.call_existing({"cmd": "ping"}) == {"ok": True, "data": "pong"}
    assert sent == [{"cmd": "ping"}]
    conn.close.assert_not_called()


@pytest.mark.parametrize("case", ["same_pid", "session", "sid", "image"])
def test_alien_server_is_refused_without_sending(monkeypatch, case):
    world = FakeWinAPI()
    if case == "same_pid":
        world.server_pid = world.own_pid
    elif case == "session":
        world.sessions[world.server_pid] = 2
    elif case == "sid":
        world.sids[world.server_pid] = _sid(21, 100, 200, 300, 2000)
    else:
        world.images[world.server_pid] = r"C:\Windows\System32\notepad.exe"
    install_winapi(monkeypatch, world)
    conn = fake_conn()
    monkeypatch.setattr(gd_power_ui, "Client", Mock(return_value=conn))
    send = Mock()
    recv = Mock()
    monkeypatch.setattr(gd_power_ui.gd_helper, "send_message", send)
    monkeypatch.setattr(gd_power_ui.gd_helper, "recv_message", recv)

    client = gd_power_ui.PowerClient(pipe="test")
    resp = client.call_existing({"cmd": "apply", "profile": "boost"})

    assert resp["ok"] is False
    assert resp["error"]
    send.assert_not_called()
    recv.assert_not_called()
    conn.close.assert_called_once_with()
    assert client._conn is None
    assert not world.open_handles


def test_call_refuses_to_spawn_against_alien_pipe(monkeypatch):
    world = FakeWinAPI()
    world.images[world.server_pid] = r"C:\Windows\System32\cmd.exe"
    install_winapi(monkeypatch, world)
    conn = fake_conn()
    monkeypatch.setattr(gd_power_ui, "Client", Mock(return_value=conn))
    popen = Mock(side_effect=OSError("no spawn"))
    monkeypatch.setattr(gd_power_ui.gd_proc, "popen", popen)
    send = Mock()
    monkeypatch.setattr(gd_power_ui.gd_helper, "send_message", send)

    resp = gd_power_ui.PowerClient(pipe="test").call({"cmd": "apply", "profile": "boost"})

    assert resp["ok"] is False
    assert "посторонним" in resp["error"]
    send.assert_not_called()
    conn.close.assert_called_once_with()


@pytest.mark.parametrize("api", [
    "GetNamedPipeServerProcessId",
    "ProcessIdToSessionId",
    "OpenProcess",
    "OpenProcessToken",
    "GetTokenInformation",
    "QueryFullProcessImageNameW",
])
def test_api_error_refuses_safely(monkeypatch, api):
    world = FakeWinAPI()
    world.fail = api
    install_winapi(monkeypatch, world)
    conn = fake_conn()
    monkeypatch.setattr(gd_power_ui, "Client", Mock(return_value=conn))
    send = Mock()
    monkeypatch.setattr(gd_power_ui.gd_helper, "send_message", send)

    client = gd_power_ui.PowerClient(pipe="test")
    resp = client.call_existing({"cmd": "status"})

    assert resp["ok"] is False
    assert resp["error"]
    send.assert_not_called()
    assert client._conn is None
    assert not world.open_handles


def test_winapi_exception_refuses_safely(monkeypatch):
    world = FakeWinAPI()
    install_winapi(monkeypatch, world)

    def boom(*args):
        raise OSError("api failed")

    monkeypatch.setattr(world.kernel32, "GetNamedPipeServerProcessId", boom)
    problem = gd_power_ui.verify_pipe_server(fake_conn())
    assert problem


def test_missing_winapi_refuses_without_crash(monkeypatch):
    monkeypatch.setattr(gd_power_ui, "_kernel32", NS())
    monkeypatch.setattr(gd_power_ui, "_advapi32", NS())
    problem = gd_power_ui.verify_pipe_server(fake_conn())
    assert problem


def test_broken_handle_refuses_without_crash():
    conn = Mock()
    conn.fileno.side_effect = OSError("closed")
    assert gd_power_ui.verify_pipe_server(conn)
