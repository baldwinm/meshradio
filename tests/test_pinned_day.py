"""Pinning a day to Now Playing (public site): visitors land on a chosen
past day instead of the newest one until the pin's last day, without
moving anyone who is listening to a day they picked."""

from datetime import date, timedelta

from meshradio.web.sessions import PIN_KEY, Pin

from .helpers import (
    admin_post,
    admin_settings,
    client_for,
    embed_app,
    make_ready_on,
    page_app,
    sign_in,
)

OLD, NEW = "2026-07-06", "2026-07-07"
OLD_VID, NEW_VID = "aaaaaaaaaaa", "bbbbbbbbbbb"


def _days_from_now(n: int) -> str:
    return (date.today() + timedelta(days=n)).isoformat()


async def _two_days(db):
    await make_ready_on(db, OLD_VID, OLD)
    await make_ready_on(db, NEW_VID, NEW)


async def _day_of(client) -> str:
    return (await client.get("/api/state")).json()["day"]


async def test_visitors_land_on_the_pinned_day_until_it_ends(db, bus):
    await _two_days(db)
    app = embed_app(db, bus)
    await app.state.sessions.set_pin(Pin(OLD, _days_from_now(5)))
    async with client_for(app) as client:
        assert await _day_of(client) == OLD
    await app.state.sessions.set_pin(Pin(OLD, _days_from_now(-1)))   # over
    async with client_for(app) as client:
        assert await _day_of(client) == NEW


async def test_pinning_moves_idle_tabs_but_never_a_listener(db, bus):
    await _two_days(db)
    app = embed_app(db, bus)
    async with client_for(app) as idle, client_for(app) as listener:
        await listener.post(f"/api/play-day/{NEW}")
        assert await _day_of(idle) == NEW
        await app.state.sessions.set_pin(Pin(OLD, _days_from_now(3)))
        assert await _day_of(idle) == OLD
        state = (await listener.get("/api/state")).json()
        assert (state["day"], state["status"]) == (NEW, "playing")
        await app.state.sessions.set_pin(None)
        assert await _day_of(idle) == NEW


async def test_a_new_day_does_not_pull_idle_tabs_off_the_pin(db, bus):
    await make_ready_on(db, OLD_VID, OLD)
    app = embed_app(db, bus)
    sessions = app.state.sessions
    await sessions.set_pin(Pin(OLD, _days_from_now(3)))
    async with client_for(app) as client:
        assert await _day_of(client) == OLD
        track = await make_ready_on(db, NEW_VID, NEW)
        await sessions._advance_idle_to_newest(track)
        assert await _day_of(client) == OLD


async def test_the_pin_survives_a_restart_and_a_bad_row_is_ignored(db, bus):
    await _two_days(db)
    await embed_app(db, bus).state.sessions.set_pin(Pin(OLD, _days_from_now(2)))
    async with client_for(embed_app(db, bus)) as client:
        assert await _day_of(client) == OLD
    await db.set_setting(PIN_KEY, "{not json")
    async with client_for(embed_app(db, bus)) as client:
        assert await _day_of(client) == NEW


async def test_a_pinned_day_with_no_songs_left_falls_back_to_newest(db, bus):
    await make_ready_on(db, NEW_VID, NEW)
    app = embed_app(db, bus)
    await app.state.sessions.set_pin(Pin(OLD, _days_from_now(2)))   # OLD has no songs
    async with client_for(app) as client:
        assert await _day_of(client) == NEW


async def test_now_playing_marks_the_pin_and_links_the_newest_day(db, bus):
    await _two_days(db)
    app = embed_app(db, bus)
    async with client_for(app) as client:
        assert "Featured" not in (await client.get("/")).text
        await app.state.sessions.set_pin(Pin(OLD, _days_from_now(2)))
        page = (await client.get("/")).text
        assert "Featured ·" in page
        assert f'hx-post="/api/play-day/{NEW}"' in page and "theme 2026-07-07" in page
        # Once they pick the newest day, the pin's marks go away for them.
        await client.post(f"/api/play-day/{NEW}")
        page = (await client.get("/partials/live")).text
        assert "Featured" not in page and "day-latest" not in page


# -- the admin page -----------------------------------------------------------


def _admin_app(db, bus, tmp_path):
    return embed_app(db, bus, admin=admin_settings(tmp_path))


async def test_admin_pins_a_day_logs_it_and_undo_unpins(db, bus, tmp_path):
    await _two_days(db)
    app = _admin_app(db, bus, tmp_path)
    until = _days_from_now(4)
    async with client_for(app, visited=False) as client:
        await sign_in(client)
        day_page = (await client.get(f"/admin/days/{OLD}")).text
        assert "Pin to Now Playing" in day_page
        resp = await admin_post(client, f"/admin/days/{OLD}/pin", until=until)
        assert resp.status_code == 303 and "done=" in resp.headers["location"]
        assert await app.state.sessions.pin() == Pin(OLD, until)
        assert "pinned" in (await client.get("/admin/days?month=2026-07")).text
        [entry] = await db.admin_log_entries("changes")
        assert entry["action"] == "pin_day"
        assert entry["after"] == f"{OLD} through {until}"

        await admin_post(client, f"/admin/log/{entry['id']}/undo")
        assert await app.state.sessions.pin() is None


async def test_admin_unpin_is_undoable(db, bus, tmp_path):
    await _two_days(db)
    app = _admin_app(db, bus, tmp_path)
    pin = Pin(OLD, _days_from_now(4))
    await app.state.sessions.set_pin(pin)
    async with client_for(app, visited=False) as client:
        await sign_in(client)
        assert "Unpin" in (await client.get(f"/admin/days/{OLD}")).text
        await admin_post(client, f"/admin/days/{OLD}/unpin")
        assert await app.state.sessions.pin() is None
        [entry] = await db.admin_log_entries("changes")
        await admin_post(client, f"/admin/log/{entry['id']}/undo")
        assert await app.state.sessions.pin() == pin


async def test_admin_refuses_a_bad_last_day(db, bus, tmp_path):
    await _two_days(db)
    app = _admin_app(db, bus, tmp_path)
    async with client_for(app, visited=False) as client:
        await sign_in(client)
        for until, words in [
            ("next week", "as a date"),
            (_days_from_now(-1), "in the past"),
            (_days_from_now(61), "at most 60 days"),
        ]:
            resp = await admin_post(client, f"/admin/days/{OLD}/pin", until=until)
            assert words in (await client.get(resp.headers["location"])).text
        assert await app.state.sessions.pin() is None
        assert await db.admin_log_entries("changes") == []


async def test_the_pi_has_no_pinning(db, bus, tmp_path):
    await _two_days(db)
    app = page_app(db, bus, admin=admin_settings(tmp_path))
    async with client_for(app, visited=False) as client:
        await sign_in(client)
        assert "Pin to Now Playing" not in (await client.get(f"/admin/days/{OLD}")).text
        resp = await admin_post(client, f"/admin/days/{OLD}/pin", until=_days_from_now(3))
        assert resp.status_code == 404
