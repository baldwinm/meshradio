"""The seasonal look (holiday.py): on for its dated window, off by itself after.

The pages' tests pin SEASONS to a window around today (or away from it), so
they mean the same thing whatever day the suite runs."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from meshradio.web import holiday
from meshradio.web.holiday import Season, current_season

from .helpers import client_for, embed_app, page_app

CHICAGO = ZoneInfo("America/Chicago")
HTML = {"accept": "text/html"}
# As shipped; conftest empties SEASONS for every other test.
SHIPPED = holiday.SEASONS


def html_tag(body: str) -> str:
    return body[body.index("<html"):body.index(">", body.index("<html")) + 1]


@pytest.fixture
def season_on(monkeypatch):
    today = datetime.now(CHICAGO).date()
    on = Season("christmas", today - timedelta(days=1), today + timedelta(days=1))
    monkeypatch.setattr(holiday, "SEASONS", (on,))
    return on


@pytest.fixture
def season_over(monkeypatch):
    today = datetime.now(CHICAGO).date()
    first, last = today - timedelta(days=20), today - timedelta(days=1)
    over = Season("christmas", first, last)
    monkeypatch.setattr(holiday, "SEASONS", (over,))
    return over


def test_christmas_runs_through_january_7th_station_time(monkeypatch):
    """On through the end of 7 Jan 2027 in Austin, off the moment that day ends
    there, even though it's already the 8th in UTC a few hours earlier."""
    monkeypatch.setattr(holiday, "SEASONS", SHIPPED)
    last_minute = datetime(2027, 1, 7, 23, 59, tzinfo=CHICAGO)
    assert current_season(CHICAGO, last_minute).name == "christmas"
    assert current_season(CHICAGO, datetime(2027, 1, 8, 0, 0, tzinfo=CHICAGO)) is None
    # 03:00 UTC on the 8th is still the evening of the 7th in Austin.
    utc_8th = datetime(2027, 1, 8, 3, 0, tzinfo=ZoneInfo("UTC"))
    assert current_season(CHICAGO, utc_8th).name == "christmas"
    assert current_season(CHICAGO, datetime(2026, 12, 25, 12, tzinfo=CHICAGO)).name == "christmas"
    assert current_season(CHICAGO, datetime(2026, 12, 21, 12, tzinfo=CHICAGO)) is None
    assert SHIPPED[0].last == date(2027, 1, 7)


@pytest.mark.parametrize("make_app", [page_app, embed_app])
@pytest.mark.parametrize("cookie", [None, "itunes", "winamp", "aurora"])
async def test_everyone_gets_christmas_and_no_picker(db, bus, season_on, make_app, cookie):
    async with client_for(make_app(db, bus)) as client:
        if cookie:
            client.cookies.set("skin", cookie)
        page = (await client.get("/", headers=HTML)).text
    tag = html_tag(page)
    assert 'data-skin="christmas"' in tag and 'data-season="christmas"' in tag
    assert 'id="skin-select"' not in page


async def test_everything_goes_back_once_the_season_is_over(db, bus, season_over):
    async with client_for(embed_app(db, bus)) as client:
        fresh = (await client.get("/", headers=HTML)).text
        client.cookies.set("skin", "itunes")
        chosen = (await client.get("/", headers=HTML)).text
        client.cookies.set("skin", "christmas")
        leftover = (await client.get("/", headers=HTML)).text
    assert 'data-skin="winamp"' in html_tag(fresh)
    # The visitor's own choice, kept through the season, is back.
    assert 'data-skin="itunes"' in html_tag(chosen)
    assert 'data-skin="winamp"' in html_tag(leftover)
    for page in (fresh, chosen, leftover):
        assert "data-season" not in page
        assert 'id="skin-select"' in page and 'value="christmas"' not in page


def test_the_stylesheet_has_the_skin_and_the_decorations():
    from pathlib import Path

    import meshradio.web as web

    css = (Path(web.__file__).parent / "static" / "style.css").read_text()
    assert 'html[data-skin="christmas"] {' in css
    assert 'html[data-season="christmas"] body::after' in css
    # Snow and twinkling hold still for visitors who ask for less motion.
    reduced = css[css.index('html[data-season="christmas"] body::after'):]
    assert "prefers-reduced-motion: reduce" in reduced
