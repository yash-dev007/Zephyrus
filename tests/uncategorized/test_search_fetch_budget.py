"""Offline fetch completion, ranking and deadline checks."""
from threading import Event
import time

import pytest

from services.search import core


@pytest.fixture
def run(monkeypatch):
    monkeypatch.setattr(core, "_get_search_settings", lambda: {})
    monkeypatch.setattr(core, "_get_result_count", lambda: 5)
    monkeypatch.setattr(core, "rank_search_results", lambda query, rows: rows)

    def search(hosts, fetch, *, expire=False):
        rows = [
            {"title": host, "snippet": host, "url": f"https://{host}/{i}"}
            for i, host in enumerate(hosts, 1)
        ]

        def results(*args, deadline, **kwargs):
            if expire:
                monkeypatch.setattr(core, "time", type("Expired", (), {"monotonic": lambda: deadline + 1}))
            return rows, {}

        monkeypatch.setattr(core, "_search_cached_with_attempts", results)
        monkeypatch.setattr(core, "fetch_webpage_content", fetch)
        return core.comprehensive_web_search("example", max_pages=len(hosts), return_sources=True)

    return search


def page(url, text=None):
    return {"success": True, "url": url, "title": url, "content": text or (url + " ") * 30}


def test_skip_slow_tail_without_losing_citations(run):
    release = Event()

    def fetch(url, timeout, retry_attempt):
        if url.endswith("/3"):
            release.wait(3)
        return page(url)

    try:
        started = time.monotonic()
        output, sources = run(["one.example", "two.example", "three.example"], fetch)
        assert time.monotonic() - started < 2
        assert "fetched 2 pages" in output
        assert len(sources) == 3 and "[3] three.example" in output
    finally:
        release.set()


@pytest.mark.parametrize("case", ["top", "thin", "same-host"])
def test_preserve_important_delayed_page(run, case):
    hosts = ["a.example", "a.example" if case == "same-host" else "b.example", "c.example"]
    delayed = 1 if case == "top" else 3

    def fetch(url, timeout, retry_attempt):
        if url.endswith(f"/{delayed}"):
            time.sleep(.5)
        if case == "thin" and url.endswith("/2"):
            return page(url, "Loading")
        return page(url)

    output, _ = run(hosts, fetch)
    assert f"[CONTENT {delayed}]" in output


def test_no_downloads_started_after_deadline(run):
    attempted = Event()

    def fetch(*args, **kwargs):
        attempted.set()

    output, sources = run(["a.example"], fetch, expire=True)
    assert not attempted.is_set()
    assert len(sources) == 1 and "fetched 0 pages" in output
