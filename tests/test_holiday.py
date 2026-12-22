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


def html_tag(body: str) -> str:
    return body[body.index("<html"):body.index(">", body.index("<html")) + 1]


@pytest.fixture
def season_on(monkeypatch):
    today = datetime.now(CHICAGO).date()
    on = Season("christmas", "🎄 Christmas", today - timedelta(days=1), today + timedelta(days=1))
    monkeypatch.setattr(holiday, "SEASONS", (on,))
    return on


@pytest.fixture
def season_over(monkeypatch):
    today = datetime.now(CHICAGO).date()
    first, last = today - timedelta(days=20), today - timedelta(days=1)
    over = Season("christmas", "🎄 Christmas", first, last)
    monkeypatch.setattr(holiday, "SEASONS", (over,))
    return over


def test_christmas_runs_through_january_3rd_station_time():
    """On through the end of 3 Jan 2027 in Austin, off the moment that day ends
    there, even though it's already the 4th in UTC a few hours earlier."""
    last_minute = datetime(2027, 1, 3, 23, 59, tzinfo=CHICAGO)
    assert current_season(CHICAGO, last_minute).name == "christmas"
    assert current_season(CHICAGO, datetime(2027, 1, 4, 0, 0, tzinfo=CHICAGO)) is None
    # 03:00 UTC on the 4th is still the evening of the 3rd in Austin.
    utc_4th = datetime(2027, 1, 4, 3, 0, tzinfo=ZoneInfo("UTC"))
    assert current_season(CHICAGO, utc_4th).name == "christmas"
    assert current_season(CHICAGO, datetime(2026, 12, 25, 12, tzinfo=CHICAGO)).name == "christmas"
    assert current_season(CHICAGO, datetime(2026, 12, 21, 12, tzinfo=CHICAGO)) is None
    assert holiday.SEASONS[0].last == date(2027, 1, 3)


@pytest.mark.parametrize("make_app", [page_app, embed_app])
async def test_new_visitors_get_the_christmas_skin(db, bus, season_on, make_app):
    async with client_for(make_app(db, bus)) as client:
        page = (await client.get("/", headers=HTML)).text
    tag = html_tag(page)
    assert 'data-skin="christmas"' in tag and 'data-season="christmas"' in tag
    assert '<option value="christmas" selected>🎄 Christmas</option>' in page


async def test_a_chosen_skin_is_kept_with_the_decorations(db, bus, season_on):
    async with client_for(embed_app(db, bus)) as client:
        client.cookies.set("skin", "itunes")
        page = (await client.get("/", headers=HTML)).text
    tag = html_tag(page)
    assert 'data-skin="itunes"' in tag and 'data-season="christmas"' in tag
    # Still offered, just not picked.
    assert '<option value="christmas" >🎄 Christmas</option>' in page


async def test_everything_goes_back_once_the_season_is_over(db, bus, season_over):
    async with client_for(embed_app(db, bus)) as client:
        fresh = (await client.get("/", headers=HTML)).text
        client.cookies.set("skin", "christmas")
        leftover = (await client.get("/", headers=HTML)).text
    for page in (fresh, leftover):
        assert 'data-skin="winamp"' in html_tag(page)
        assert "data-season" not in page
        assert 'value="christmas"' not in page


def test_the_stylesheet_has_the_skin_and_the_decorations():
    from pathlib import Path

    import meshradio.web as web

    css = (Path(web.__file__).parent / "static" / "style.css").read_text()
    assert 'html[data-skin="christmas"] {' in css
    assert 'html[data-season="christmas"] body::after' in css
    # Snow and twinkling hold still for visitors who ask for less motion.
    reduced = css[css.index('html[data-season="christmas"] body::after'):]
    assert "prefers-reduced-motion: reduce" in reduced
