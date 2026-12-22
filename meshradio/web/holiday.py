"""Seasonal dress-up: a dated window during which the site wears a holiday look.

While a season is on, every page gets ``<html data-season="...">`` (snow and
string lights over whatever skin is showing) and the season's own skin joins
the picker. Visitors who never picked a skin get the season's skin; anyone who
chose one keeps it. Once the window closes it all goes away by itself, with no
deploy: a leftover ``skin=christmas`` cookie falls back to the default skin.

The dates are the station's calendar days (``[player] timezone``), first and
last both included.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, tzinfo


@dataclass(frozen=True)
class Season:
    name: str  # the data-season value, and the skin's name
    label: str  # how the skin reads in the footer picker
    first: date
    last: date  # inclusive

    def covers(self, day: date) -> bool:
        return self.first <= day <= self.last


SEASONS: tuple[Season, ...] = (
    Season("christmas", "🎄 Christmas", date(2026, 12, 22), date(2027, 1, 3)),
)


def current_season(tz: tzinfo, now: datetime | None = None) -> Season | None:
    """The season on at ``now`` (default: this moment) in ``tz``, if any."""
    today = (now or datetime.now(tz)).astimezone(tz).date()
    return next((s for s in SEASONS if s.covers(today)), None)
