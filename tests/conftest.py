import os

import pytest

from meshradio.bus import EventBus
from meshradio.db import Database
from meshradio.media import metadata
from meshradio.runtime import clear_errors
from meshradio.web import holiday

# The browser tests need Playwright and Chromium, which the dev install
# doesn't carry; CI runs them in a job of their own (see tests/browser).
collect_ignore = [] if os.environ.get("MESHRADIO_BROWSER_TESTS") else ["browser"]


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path / "test.db")
    await database.connect()
    yield database
    await database.close()


@pytest.fixture
def bus():
    return EventBus()


@pytest.fixture(autouse=True)
def _no_season(monkeypatch):
    """Pages look the same whatever day the suite runs: no holiday skin
    unless a test (test_holiday.py) puts one on."""
    monkeypatch.setattr(holiday, "SEASONS", ())


@pytest.fixture(autouse=True)
def _no_carried_errors():
    """/healthz counts failures process-wide; start each test from none, so
    one test's deliberate crash can't show up in another's count."""
    clear_errors()
    yield
    clear_errors()


@pytest.fixture(autouse=True)
def _no_youtube_block():
    """A YouTube block is process-wide; one test's refusal mustn't pause the
    watch-page lookups of the next."""
    metadata.clear_watch_block()
    yield
    metadata.clear_watch_block()


@pytest.fixture(autouse=True)
def _no_autoupdate_report(tmp_path, monkeypatch):
    """Point the Pi auto-updater's report at a file no test has written, so
    a machine that happens to run the timer can't leak its own into a test."""
    monkeypatch.setenv("MESHRADIO_AUTOUPDATE_STATUS", str(tmp_path / "autoupdate-status.json"))
