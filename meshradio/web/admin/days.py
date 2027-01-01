"""Days and songs: retitle a day, pin one to Now Playing (public site), add
songs to another day, correct or remove a song, retry one that failed, and put
removed songs back."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from datetime import date as Date
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from ... import backup as backup_mod
from ...bus import TRACK_DISCOVERED
from ...ingest.parse import untitled_theme
from ...media.cacher import drop_cache_file
from ..admin_auth import ADMIN_PATH, AdminSettings
from ..context import client_host, ctx_of
from ..routes_api import unplayable_checks
from ..sessions import Pin, SessionManager
from .backups import snapshot_rows
from .common import (
    ACTION_LABELS,
    ISO_DATE,
    ISO_MONTH,
    checked_form,
    field,
    go,
    is_embed,
    render,
    require_admin,
    settings_of,
)

log = logging.getLogger(__name__)


router = APIRouter(prefix=ADMIN_PATH)

# One "before removing a song" snapshot covers a burst of removals: a clean-up
# of ten songs must not rotate every scheduled snapshot out of the keep count.
PREREMOVE_SNAPSHOT_EVERY_S = 10 * 60

# The furthest ahead a pin may run. Long enough for any season; short enough
# that a typo in the year can't leave a day on Now Playing indefinitely.
PIN_MAX_DAYS = 60


@router.get("/days", response_class=HTMLResponse)
async def days_list(request: Request, month: str = "", untitled: str = ""):
    token = await require_admin(request)
    ctx = ctx_of(request)
    if untitled:
        rows = [
            {"date": d["date"], "titles": d["title"], "tracks": d["tracks"], "themes": 1}
            for d in await ctx.db.untitled_days()
        ]
        return render(request, "days.html", token, section="days", days=rows,
                      untitled=True, months=[], month="")
    all_days = await ctx.archive_days()
    months = sorted({d["date"][:7] for d in all_days}, reverse=True)
    if not ISO_MONTH.match(month) or month not in months:
        month = months[0] if months else ""
    rows = [d for d in all_days if d["date"].startswith(month)]
    pin = await _current_pin(request)
    return render(request, "days.html", token, section="days", days=rows,
                  untitled=False, months=months, month=month, pin=pin)


async def _day_or_404(request: Request, date: str) -> dict[str, Any]:
    if not ISO_DATE.match(date):
        raise HTTPException(404, "no such day")
    theme = await ctx_of(request).db.latest_theme_for_date(date)
    if theme is None:
        raise HTTPException(404, "no such day")
    return theme


@router.get("/days/{date}", response_class=HTMLResponse)
async def day_page(request: Request, date: str, done: int | None = None, error: str = ""):
    token = await require_admin(request)
    ctx = ctx_of(request)
    theme = await _day_or_404(request, date)
    known = [d["date"] for d in reversed(await ctx.archive_days())]
    index = known.index(date) if date in known else -1
    prev_day = known[index - 1] if index > 0 else None
    next_day = known[index + 1] if 0 <= index < len(known) - 1 else None
    banner = await ctx.db.admin_log_entry(done) if done else None
    today = ctx.today()
    pin = await _current_pin(request)
    return render(
        request, "day.html", token, section="days",
        date=date, theme=theme, tracks=await ctx.db.tracks_for_day(date),
        untitled=theme["title"] == untitled_theme(date),
        prev_day=prev_day, next_day=next_day,
        banner=banner, labels=ACTION_LABELS, error=error,
        pin=pin,
        today=today, pin_default=_pin_default(date, today),
        copy_default=pin.date if pin and pin.date != date else "",
        pin_max=(Date.fromisoformat(today) + timedelta(days=PIN_MAX_DAYS)).isoformat(),
    )


@router.post("/days/{date}/theme")
async def rename_day(request: Request, date: str):
    _token, form = await checked_form(request)
    ctx = ctx_of(request)
    theme = await _day_or_404(request, date)
    title = field(form, "title")
    if not title:
        return go(f"{ADMIN_PATH}/days/{date}", error="A theme needs a title.")
    if title == theme["title"]:
        return go(f"{ADMIN_PATH}/days/{date}")
    try:
        renamed = await ctx.db.rename_theme(theme["id"], title)
    except sqlite3.IntegrityError:
        return go(f"{ADMIN_PATH}/days/{date}",
                  error="That day already has another theme with that title.")
    except ValueError:
        return go(f"{ADMIN_PATH}/days/{date}", error="A theme needs a title.")
    entry = await ctx.db.log_admin(
        "rename_theme", ip=client_host(request), target=date,
        before=theme["title"], after=renamed["title"],
        undo={"theme_id": theme["id"], "title": theme["title"]},
    )
    ctx.invalidate()
    return go(f"{ADMIN_PATH}/days/{date}", done=entry)


@router.post("/days/{date}/copy")
async def copy_to_day(request: Request, date: str):
    """Add the checked songs to another day's playlist as well, say a few
    late Christmas songs onto a pinned Christmas day. The originals stay."""
    _token, form = await checked_form(request)
    ctx = ctx_of(request)
    await _day_or_404(request, date)
    page = f"{ADMIN_PATH}/days/{date}"
    to = field(form, "to")
    ids = {int(v) for v in form.get("track", []) if v.isdigit()}
    if not ids:
        return go(page, error="Tick the songs to add first.")
    if to == date:
        return go(page, error="Pick a different day to add them to.")
    target = await ctx.db.latest_theme_for_date(to) if ISO_DATE.match(to) else None
    if target is None:
        return go(page, error="That day has no playlist to add to.")
    copies, skipped = await _copy_tracks(request, date, ids, target["id"])
    if not copies:
        return go(page, error=f"{to} already has {'that song' if skipped == 1 else 'those songs'}.")
    entry = await ctx.db.log_admin(
        "copy_tracks", ip=client_host(request), target=to,
        before=f"from {date}",
        after=", ".join(_song_label(c) for c in copies),
        undo={"track_ids": [c["id"] for c in copies]},
    )
    ctx.invalidate()
    if ctx.sessions is not None:
        await ctx.sessions.recue_day(to)
    return go(f"{ADMIN_PATH}/days/{to}", done=entry)


async def _copy_tracks(
    request: Request, date: str, ids: set[int], theme_id: int
) -> tuple[list[dict[str, Any]], int]:
    """Copy the songs of ``date`` among ``ids`` onto ``theme_id``, in id order.
    Returns the copies and how many the target day already had; ids that
    aren't on ``date`` are ignored."""
    db = ctx_of(request).db
    on_day = {t["id"] for t in await db.tracks_for_day(date)}
    copies, skipped = [], 0
    for track_id in sorted(ids & on_day):
        copy = await db.copy_track_to_theme(track_id, theme_id)
        if copy is None:
            skipped += 1
        else:
            copies.append(copy)
    return copies, skipped


# -- pinning a day to Now Playing (public site) --------------------------------


async def _current_pin(request: Request) -> Pin | None:
    """The pin in force, or None (always None on the Pi, which has no pins)."""
    sessions = ctx_of(request).sessions
    return await sessions.pin() if sessions is not None else None



def _sessions_or_404(request: Request) -> SessionManager:
    """Pinning picks where visitors land, so it exists only where each visitor
    has a player of their own: the public site. The Pi's one radio plays what
    the room asks for."""
    sessions = ctx_of(request).sessions
    if sessions is None:
        raise HTTPException(404, "pinning is for the public site")
    return sessions


def _pin_default(date: str, today: str) -> str:
    """A week from the day itself, or today if that's already passed."""
    return max((Date.fromisoformat(date) + timedelta(days=7)).isoformat(), today)


def pin_error(date: str, until: str, today: str) -> str:
    """Why ``until`` can't end a pin of ``date``, or '' when it can."""
    if not ISO_DATE.match(until):
        return "Give the last day as a date."
    try:
        last = Date.fromisoformat(until)
    except ValueError:
        return "Give the last day as a date."
    if until < today:
        return "The last day can't be in the past."
    if until < date:
        return "The last day can't be before the day itself."
    if last > Date.fromisoformat(today) + timedelta(days=PIN_MAX_DAYS):
        return f"A pin can run at most {PIN_MAX_DAYS} days from today."
    return ""


def pin_label(pin: Pin | None) -> str:
    return f"{pin.date} through {pin.until}" if pin else "nothing pinned"


@router.post("/days/{date}/pin")
async def pin_day(request: Request, date: str):
    _token, form = await checked_form(request)
    sessions = _sessions_or_404(request)
    ctx = ctx_of(request)
    await _day_or_404(request, date)
    page = f"{ADMIN_PATH}/days/{date}"
    until = field(form, "until")
    error = pin_error(date, until, ctx.today())
    if error:
        return go(page, error=error)
    if date > ctx.today():
        return go(page, error="Only a day that has happened can be pinned.")
    if not await ctx.db.tracks_for_day(date):
        return go(page, error="That day has no songs to play.")
    before = await sessions.pin()
    pin = Pin(date, until)
    if pin == before:
        return go(page)
    await sessions.set_pin(pin)
    entry = await ctx.db.log_admin(
        "pin_day", ip=client_host(request), target=date,
        before=pin_label(before), after=pin_label(pin),
        undo={"pin": before.dump() if before else None},
    )
    return go(page, done=entry)


@router.post("/days/{date}/unpin")
async def unpin_day(request: Request, date: str):
    _token, form = await checked_form(request)
    sessions = _sessions_or_404(request)
    ctx = ctx_of(request)
    page = f"{ADMIN_PATH}/days/{date}" if ISO_DATE.match(date) else f"{ADMIN_PATH}/days"
    before = await sessions.pin()
    if before is None or before.date != date:
        return go(page)
    await sessions.set_pin(None)
    entry = await ctx.db.log_admin(
        "unpin_day", ip=client_host(request), target=date,
        before=pin_label(before), after=pin_label(None),
        undo={"pin": before.dump()},
    )
    return go(page, done=entry)


# -- one song -----------------------------------------------------------------


async def _track_or_404(request: Request, track_id: int) -> tuple[dict[str, Any], str | None]:
    db = ctx_of(request).db
    track = await db.track_by_id(track_id)
    if track is None:
        raise HTTPException(404, "no such song")
    theme = await db.theme_by_id(track["theme_id"]) if track["theme_id"] else None
    return track, theme["date"] if theme else None


@router.get("/tracks/{track_id}/edit", response_class=HTMLResponse)
async def edit_track_page(request: Request, track_id: int):
    token = await require_admin(request)
    track, date = await _track_or_404(request, track_id)
    return render(request, "track_edit.html", token, section="days", track=track, date=date)


@router.post("/tracks/{track_id}/edit")
async def edit_track(request: Request, track_id: int):
    token, form = await checked_form(request)
    ctx = ctx_of(request)
    track, date = await _track_or_404(request, track_id)
    try:
        before, after = await ctx.db.edit_track(
            track_id, field(form, "title"), field(form, "artist") or None
        )
    except ValueError as exc:
        return render(request, "track_edit.html", token, section="days", track=track,
                      date=date, error=f"{str(exc).capitalize()}.", status_code=400)
    entry = await ctx.db.log_admin(
        "edit_track", ip=client_host(request), target=date,
        before=_song_label(before), after=_song_label(after),
        undo={"track_id": track_id, "title": before["title"], "artist": before["artist"],
              "edited_at": before.get("meta_edited_at")},
    )
    ctx.invalidate()
    return go(f"{ADMIN_PATH}/days/{date}" if date else f"{ADMIN_PATH}/log", done=entry)


def _song_label(track: dict[str, Any]) -> str:
    title = track.get("title") or track.get("video_id") or "?"
    return f"{title} · {track['artist']}" if track.get("artist") else title


@router.get("/tracks/{track_id}/remove", response_class=HTMLResponse)
async def remove_track_page(request: Request, track_id: int):
    token = await require_admin(request)
    track, date = await _track_or_404(request, track_id)
    if date is None:
        raise HTTPException(404, "that song isn't on a day")
    return render(request, "track_remove.html", token, section="days", track=track,
                  date=date, plays=await ctx_of(request).db.play_count(track_id))


@router.post("/tracks/{track_id}/remove")
async def remove_track(request: Request, track_id: int):
    token, form = await checked_form(request)
    ctx = ctx_of(request)
    settings = settings_of(request)
    track, date = await _track_or_404(request, track_id)
    if date is None:
        raise HTTPException(404, "that song isn't on a day")
    if field(form, "confirm") != date:
        return render(request, "track_remove.html", token, section="days", track=track,
                      date=date, plays=await ctx.db.play_count(track_id), status_code=400,
                      error=f"Type {date} to confirm.")
    await _snapshot_before_removal(settings)
    deleted = await ctx.db.delete_track(track_id)
    if deleted is None:
        return go(f"{ADMIN_PATH}/days/{date}")
    config = settings.config
    if config is not None and not is_embed(request):
        await asyncio.to_thread(drop_cache_file, config.cache_dir, deleted)
    if deleted["theme_id"] is not None:
        await ctx.db.delete_empty_placeholder(deleted["theme_id"])
    entry = await ctx.db.log_admin(
        "remove_track", ip=client_host(request), target=date,
        before=_song_label(deleted), after="removed",
        undo={"date": date, "video_id": deleted["video_id"]},
    )
    ctx.invalidate()
    if await ctx.db.latest_theme_for_date(date) is None:
        return go(f"{ADMIN_PATH}/removed", done=entry)
    return go(f"{ADMIN_PATH}/days/{date}", done=entry)


async def _snapshot_before_removal(settings: AdminSettings) -> None:
    config = settings.config
    if config is None or not config.backup.enabled:
        return
    snaps = snapshot_rows(config.backup_dir)
    if snaps and snaps[0]["taken"] and (
        time.time() - snaps[0]["taken"] < PREREMOVE_SNAPSHOT_EVERY_S
    ):
        return
    try:
        await asyncio.to_thread(backup_mod.snapshot, config.db_path, config.backup_dir,
                                "preremove")
        await asyncio.to_thread(backup_mod.rotate, config.backup_dir, config.backup.keep)
    except Exception:
        log.exception("backup before removal failed (removing anyway)")


@router.post("/tracks/{track_id}/retry")
async def retry_track(request: Request, track_id: int):
    """Send a failed song back through the cacher: a failed download on the
    device, or (public site) a video the player reported YouTube won't play,
    with every share of it, so the next failure is checked afresh."""
    _token, _form = await checked_form(request)
    ctx = ctx_of(request)
    track, date = await _track_or_404(request, track_id)
    if is_embed(request):
        rows = await ctx.db.retry_video(track["video_id"])
        unplayable_checks(request).pop(track["video_id"], None)
    else:
        await ctx.db.set_cache_status(track_id, "pending")
        rows = [{**track, "cache_status": "pending", "cache_path": None}]
    for row in rows:
        ctx.bus.publish(TRACK_DISCOVERED, {"track": row})
    await ctx.db.log_admin("retry_track", ip=client_host(request), target=date,
                           before=_song_label(track))
    return go(f"{ADMIN_PATH}/removed" if is_embed(request) else f"{ADMIN_PATH}/device")


@router.get("/removed", response_class=HTMLResponse)
async def removed_page(request: Request, done: int | None = None):
    token = await require_admin(request)
    ctx = ctx_of(request)
    banner = await ctx.db.admin_log_entry(done) if done else None
    # On the public site a "failed" song is one YouTube won't play (the
    # device lists its failed downloads on its own page instead).
    unplayable = await ctx.db.failed_tracks() if is_embed(request) else []
    return render(request, "removed.html", token, section="removed",
                  removed=await ctx.db.removed_tracks(), unplayable=unplayable,
                  banner=banner, labels=ACTION_LABELS)


async def put_back(request: Request, date: str, video_id: str) -> tuple[str, str]:
    """Lift a removal; returns (what happened, the song's label)."""
    db = ctx_of(request).db
    tomb = await db.removed_track(date, video_id)
    if tomb is None:
        return "gone", video_id
    label = tomb["title"] or video_id
    restored = await db.restore_deleted_track(date, video_id)
    if restored is not None:
        ctx_of(request).bus.publish(TRACK_DISCOVERED, {"track": restored})
        ctx_of(request).invalidate()
        return "restored", label
    return "unblocked", label


@router.post("/removed/{date}/{video_id}/restore")
async def restore_removed(request: Request, date: str, video_id: str):
    _token, _form = await checked_form(request)
    if not ISO_DATE.match(date):
        raise HTTPException(404)
    outcome, label = await put_back(request, date, video_id)
    if outcome == "gone":
        return go(f"{ADMIN_PATH}/removed")
    entry = await ctx_of(request).db.log_admin(
        "restore_track", ip=client_host(request), target=date, before="removed",
        after=label if outcome == "restored" else f"{label} (allowed back)",
    )
    return go(f"{ADMIN_PATH}/removed", done=entry)
