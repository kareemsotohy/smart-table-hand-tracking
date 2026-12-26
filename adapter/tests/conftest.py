"""Fixtures for the browser tests: one Chromium for the whole session, a sender per test.

Skipped (each test module calls importorskip) when Playwright is not installed.
"""

import pytest

try:
    from playwright import sync_api
except ImportError:                     # the test modules skip themselves
    sync_api = None

from adapter.dev_server import ScriptedSender
from browser_helpers import Page


@pytest.fixture(scope="session")
def browser():
    with sync_api.sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def sender():
    s = ScriptedSender("127.0.0.1", 0).start()
    yield s
    s.stop()


@pytest.fixture
def open_page(browser, sender):
    pages = []

    def opener(**kwargs):
        p = Page(browser, sender, **kwargs)
        pages.append(p)
        return p

    yield opener
    for p in pages:
        errors = list(p.errors)
        p.close()
        assert errors == [], f"console or page errors: {errors}"
