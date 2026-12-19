"""Concurrent journal updates must not discard newly recorded events."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import gd_journal


def test_non_object_json_lines_are_reported_broken(monkeypatch, tmp_path):
    path = tmp_path / "journal.jsonl"
    monkeypatch.setattr(gd_journal, "journal_path", lambda: path)
    path.write_text('null\n42\n[]\n{"target":"valid"}\n', encoding="utf-8")

    report = gd_journal.read_report()

    assert report["broken"] == 3
    assert report["total"] == 4
    assert report["items"] == [{"target": "valid"}]


def test_corrupt_utf8_line_is_reported_without_losing_valid_records(monkeypatch, tmp_path):
    path = tmp_path / "journal.jsonl"
    monkeypatch.setattr(gd_journal, "journal_path", lambda: path)
    path.write_bytes(b'{"target":"first"}\n{"target":"\xff"}\n{"target":"last"}\n')

    report = gd_journal.read_report()

    assert report["broken"] == 1
    assert report["total"] == 3
    assert [item["target"] for item in report["items"]] == ["last", "first"]


def test_trim_does_not_overwrite_concurrent_record(monkeypatch, tmp_path):
    path = tmp_path / "journal.jsonl"
    monkeypatch.setattr(gd_journal, "journal_path", lambda: path)
    monkeypatch.setattr(gd_journal, "MAX_LINES", 2)
    gd_journal.record("test", "first")
    gd_journal.record("test", "second")
    trimming = Event()
    resume = Event()
    append_started = Event()
    real_write = gd_journal.gd_state.write_text_atomic

    def delayed_write(destination, text):
        if not trimming.is_set():
            trimming.set()
            assert resume.wait(5)
        return real_write(destination, text)

    monkeypatch.setattr(gd_journal.gd_state, "write_text_atomic", delayed_write)

    def append():
        append_started.set()
        gd_journal.record("test", "fourth")

    with ThreadPoolExecutor(2) as pool:
        third = pool.submit(gd_journal.record, "test", "third")
        try:
            assert trimming.wait(5)
            fourth = pool.submit(append)
            assert append_started.wait(5)
            # Give an unprotected writer a chance to finish before the stale replace.
            try:
                fourth.result(timeout=0.3)
            except TimeoutError:
                pass
        finally:
            resume.set()
        third.result(timeout=5)
        fourth.result(timeout=5)

    assert [item["target"] for item in gd_journal.recent()] == ["fourth", "third"]
