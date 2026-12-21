# -*- coding: utf-8 -*-
"""Регрессии аудита gd_net/gd_update/gd_autoupdate.

Сеть — только локальный HTTPServer или заглушки; helper не запускается.
"""
from __future__ import annotations

import http.client
import http.server
import json
import sys
import threading
import urllib.error
import urllib.request
from io import BytesIO
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import gd_autoupdate as au  # noqa: E402
import gd_net  # noqa: E402
import gd_update  # noqa: E402


class _Response:
    """Минимальный ответ open_url для проверки gd_update без сети."""

    def __init__(self, body: bytes = b"", error: Exception | None = None):
        self._body = body
        self._error = error

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self) -> bytes:
        if self._error is not None:
            raise self._error
        return self._body


def _http_server(status: int = 200):
    requests: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 — имя задаёт http.server
            requests.append(self.path)
            body = b"status"
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):  # noqa: D102 — не засорять вывод
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, requests


# --- gd_net -----------------------------------------------------------------

@pytest.mark.parametrize("status", [403, 404, 429])
def test_open_url_propagates_http_error_without_route_fallback(status):
    gd_net.reset()
    srv, requests = _http_server(status)
    try:
        url = f"http://127.0.0.1:{srv.server_port}/missing"
        with pytest.raises(urllib.error.HTTPError) as excinfo:
            gd_net.open_url(urllib.request.Request(url), timeout=5)
        assert excinfo.value.code == status
        assert requests == ["/missing"], "HTTP-ответ не должен перебирать маршруты"
    finally:
        gd_net.reset()
        srv.shutdown()
        srv.server_close()


def test_open_url_timeout_is_shared_deadline_across_routes(monkeypatch):
    gd_net.reset()
    monkeypatch.setattr(gd_net, "ROUTES", ("", "system", "http://a", "http://b"))
    clock = [0.0]
    calls: list[tuple[str, float]] = []

    class Opener:
        def __init__(self, route: str):
            self.route = route

        def open(self, request, timeout=None):
            calls.append((self.route, timeout))
            clock[0] += min(timeout or 0.0, 0.4)
            raise urllib.error.URLError("route failed")

    monkeypatch.setattr(gd_net, "_build", lambda route: Opener(route))
    monkeypatch.setattr(gd_net.time, "monotonic", lambda: clock[0])

    with pytest.raises(urllib.error.URLError):
        gd_net.open_url(urllib.request.Request("https://example.invalid/x"), timeout=1.0)

    assert [route for route, _timeout in calls] == ["", "system", "http://a"]
    assert calls[0][1] == pytest.approx(1.0)
    assert calls[1][1] == pytest.approx(0.6)
    assert calls[2][1] == pytest.approx(0.2)
    assert clock[0] == pytest.approx(1.0)
    gd_net.reset()


def test_open_url_with_zero_timeout_makes_no_attempt(monkeypatch):
    gd_net.reset()
    calls = []
    monkeypatch.setattr(gd_net, "_build", lambda route: calls.append(route))
    with pytest.raises(TimeoutError):
        gd_net.open_url(urllib.request.Request("https://example.invalid/x"), timeout=0)
    assert calls == []
    gd_net.reset()


# --- gd_update --------------------------------------------------------------

@pytest.mark.parametrize("body", [b"[]", b"null", b'"text"', b"42"])
def test_fetch_latest_non_object_json_returns_error(monkeypatch, body):
    monkeypatch.setattr(gd_update.gd_net, "open_url", lambda *a, **kw: _Response(body))
    res = gd_update.fetch_latest(timeout=0.01)
    assert res["ok"] is False
    assert "ответ" in res["error"] or "JSON" in res["error"]


@pytest.mark.parametrize("error", [
    http.client.IncompleteRead(b"partial", 10),
    http.client.BadStatusLine("broken"),
])
def test_fetch_latest_catches_http_exception(monkeypatch, error):
    bad = _Response(error=error)
    monkeypatch.setattr(gd_update.gd_net, "open_url", lambda *a, **kw: bad)
    res = gd_update.fetch_latest(timeout=0.01)
    assert res["ok"] is False
    assert type(error).__name__ in res["error"]


def test_fetch_latest_catches_http_exception_from_open(monkeypatch):
    def boom(*a, **kw):
        raise http.client.BadStatusLine("bad status")

    monkeypatch.setattr(gd_update.gd_net, "open_url", boom)
    res = gd_update.fetch_latest(timeout=0.01)
    assert res["ok"] is False
    assert "BadStatusLine" in res["error"]


def test_fetch_latest_tolerates_non_list_assets(monkeypatch):
    body = json.dumps({"tag_name": "v9.9", "assets": "not-a-list"}).encode("utf-8")
    monkeypatch.setattr(gd_update.gd_net, "open_url", lambda *a, **kw: _Response(body))
    res = gd_update.fetch_latest(timeout=0.01)
    assert res["ok"] is True
    assert res["assets"] == []


@pytest.mark.parametrize("raw_url", [
    "javascript:alert(1)",
    "data:text/html,<script>alert(1)</script>",
    "file:///C:/Windows/win.ini",
    "https://github.com/x\" onclick=\"evil",
])
def test_fetch_latest_sanitizes_html_url(monkeypatch, raw_url):
    body = json.dumps({"tag_name": "v9.9", "html_url": raw_url}).encode("utf-8")
    monkeypatch.setattr(gd_update.gd_net, "open_url", lambda *a, **kw: _Response(body))
    res = gd_update.fetch_latest(timeout=0.01)
    assert res["ok"] is True
    assert res["url"].startswith(("http://", "https://"))
    assert "javascript:" not in res["url"]
    assert "data:" not in res["url"]
    assert "file:" not in res["url"]
    assert '"' not in res["url"]


def test_safe_release_url_escapes_html_and_keeps_http():
    assert gd_update._safe_release_url("javascript:alert(1)") == gd_update.PAGE_URL
    assert gd_update._safe_release_url("https://github.com/a?x=1&y=2") == (
        "https://github.com/a?x=1&amp;y=2")


def test_is_newer_ignores_trailing_zeroes():
    assert not gd_update.is_newer("v3.1.0", "v3.1")
    assert not gd_update.is_newer("v3.1", "v3.1.0")
    assert not gd_update.is_newer("v3.1.0.0", "v3.1")
    assert not gd_update.is_newer("v3.1.0", "v3.1.1")
    assert gd_update.is_newer("v3.1.1", "v3.1")
    assert gd_update.is_newer("v3.2.0", "v3.1.9")


def test_release_notes_strips_inline_markdown_links_and_lists():
    body = (
        "## Fixed\n"
        "- **Fixed** crash on startup\n"
        "* [страница релиза](https://example.invalid/r) и `код`\n"
        "1. **Bold** text\n"
    )
    text = gd_update.release_notes({"body": body})

    assert "Fixed** crash" not in text
    assert "Fixed crash on startup" in text
    assert "страница релиза и код" in text
    assert "Bold text" in text
    assert "**" not in text
    assert "](" not in text
    assert "`" not in text
    assert "https://" not in text


# --- gd_autoupdate ----------------------------------------------------------

def _release_asset(name: str, digest: str = "a" * 64, size: int = 0) -> dict:
    return {
        "name": name,
        "url": f"https://github.com/x/y/releases/download/v9.9/{name}",
        "size": size,
        "digest": f"sha256:{digest}" if digest else "",
    }


@pytest.mark.parametrize("bad_name", [
    "..\\..\\evil.zip",
    "../../evil.zip",
    "Gammadrilon/../../evil.zip",
    "C:\\Windows\\evil.zip",
    "/etc/evil.zip",
    "",
    "   ",
    ".",
    "..",
])
def test_safe_asset_name_rejects_paths_and_empty_names(bad_name):
    with pytest.raises(au.UpdateError):
        au.safe_asset_name(bad_name)


def test_safe_asset_name_returns_clean_basename():
    assert au.safe_asset_name(" Gammadrilon-portable.zip ") == "Gammadrilon-portable.zip"


@pytest.mark.parametrize("bad_name", [
    "..\\..\\evil.zip",
    "../../evil.zip",
    "C:\\Windows\\evil.zip",
    "/etc/evil.zip",
    "",
])
def test_prepare_update_rejects_unsafe_asset_name_before_download(tmp_path, bad_name):
    target = tmp_path / "app"
    target.mkdir()
    work = tmp_path / "work"
    downloads = []
    info = {"ok": True, "tag": "v9.9", "assets": [_release_asset(bad_name)]}

    res = au.prepare_update(
        info, "onedir", root=target, work_root=work,
        download=lambda asset, dest: downloads.append((asset, dest)))

    assert res["ok"] is False
    assert "файл" in res["error"].lower() or "имя" in res["error"].lower()
    assert downloads == []
    assert not work.exists()


def test_prepare_update_cleans_work_dir_after_download_failure(tmp_path):
    target = tmp_path / "app"
    target.mkdir()
    work = tmp_path / "work"
    info = {"ok": True, "tag": "v9.9",
            "assets": [_release_asset("Gammadrilon-portable.zip")]}

    def fail_download(_asset, dest):
        dest.write_bytes(b"broken")
        raise OSError("network down")

    res = au.prepare_update(
        info, "onedir", root=target, work_root=work, download=fail_download)

    assert res["ok"] is False
    assert "network down" in res["error"]
    assert not work.exists()


def test_check_host_requires_https():
    au._check_host("https://github.com/x/y")
    with pytest.raises(au.UpdateError):
        au._check_host("http://github.com/x/y")
    with pytest.raises(au.UpdateError):
        au._check_host("ftp://github.com/x/y")
    with pytest.raises(au.UpdateError):
        au._check_host("https://evil.invalid/x")


class _DownloadResponse(BytesIO):
    def __init__(self, url: str, body: bytes = b"payload"):
        super().__init__(body)
        self._url = url
        self.headers = {"Content-Length": str(len(body))}

    def geturl(self):
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *args):
        super().__exit__(*args)
        return False


def test_download_asset_rejects_http_final_redirect(tmp_path, monkeypatch):
    monkeypatch.setattr(
        au.gd_net, "open_url",
        lambda *a, **kw: _DownloadResponse("http://github.com/x/redirected"))
    dest = tmp_path / "out.zip"

    with pytest.raises(au.UpdateError, match="Неожиданный адрес"):
        au.download_asset({"url": "https://github.com/start", "size": 7}, dest)

    assert not dest.exists()
    assert list(tmp_path.iterdir()) == []


def _helper_plan(tmp_path: Path):
    work = tmp_path / "work"
    work.mkdir()
    script = work / "apply_update.ps1"
    script.write_text("", encoding="utf-8")
    config = work / "update.json"
    config.write_text("{}", encoding="utf-8")
    return work, {
        "work_dir": str(work),
        "script_path": str(script),
        "config_path": str(config),
    }


@pytest.mark.parametrize("code", [0, 1, 3])
def test_launch_helper_reports_early_exit_and_cleans_work_dir(tmp_path, monkeypatch, code):
    work, plan = _helper_plan(tmp_path)

    class Proc:
        returncode = code

        def poll(self):
            return code

    monkeypatch.setattr(au.subprocess, "Popen", lambda *a, **kw: Proc())
    with pytest.raises(au.UpdateError, match=rf"код {code}"):
        au.launch_helper(plan)
    assert not work.exists()


def test_launch_helper_detects_delayed_early_exit(tmp_path, monkeypatch):
    work, plan = _helper_plan(tmp_path)
    polls = [None, 3]

    class Proc:
        returncode = None

        def poll(self):
            code = polls.pop(0) if len(polls) > 1 else polls[0]
            if code is not None:
                self.returncode = code
            return code

    monkeypatch.setattr(au.subprocess, "Popen", lambda *a, **kw: Proc())
    monkeypatch.setattr(au, "HELPER_START_GRACE", 0.05)
    monkeypatch.setattr(au, "HELPER_POLL_INTERVAL", 0.001)

    with pytest.raises(au.UpdateError, match="код 3"):
        au.launch_helper(plan)
    assert not work.exists()


def test_launch_helper_accepts_running_helper(tmp_path, monkeypatch):
    work, plan = _helper_plan(tmp_path)

    class Proc:
        returncode = None

        def poll(self):
            return None

    monkeypatch.setattr(au.subprocess, "Popen", lambda *a, **kw: Proc())
    monkeypatch.setattr(au, "HELPER_START_GRACE", 0.0)

    au.launch_helper(plan)
    assert work.exists()


def test_launch_helper_cleans_work_dir_on_popen_error(tmp_path, monkeypatch):
    work, plan = _helper_plan(tmp_path)

    def fail(*a, **kw):
        raise OSError("powershell missing")

    monkeypatch.setattr(au.subprocess, "Popen", fail)
    with pytest.raises(au.UpdateError, match="Не удалось запустить"):
        au.launch_helper(plan)
    assert not work.exists()


def test_launch_helper_cleans_work_dir_when_files_missing(tmp_path):
    work, plan = _helper_plan(tmp_path)
    (work / "apply_update.ps1").unlink()
    with pytest.raises(au.UpdateError, match="не найдены"):
        au.launch_helper(plan)
    assert not work.exists()


def test_update_script_cleans_work_dir_before_exit_3():
    script = au.UPDATE_SCRIPT
    abort = script.index("app did not exit; abort")
    exit_3 = script.index("exit 3", abort)
    assert "Remove-Any $workDir" in script[abort:exit_3]
