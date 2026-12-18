"""What day it is for the user, not for the server.

Every "today" in this app used to be one of two wrong answers: `date.today()`,
which is UTC because the server runs in UTC, or a hardcoded Europe/London.
Both are right at home and wrong the moment he travels — a 7pm dinner in New
York is already past midnight UTC, so it landed on tomorrow's food log and
counted against tomorrow's calorie goal.

These wrap `services.location` so a call site only has to change
`date.today()` into `today_for(conn, user.email)`.

Nothing here raises, and nothing returns None. A day boundary has to be
decidable even when the location tables are empty, the rollup has never run,
or the query fails — so every path falls back to the last zone actually
observed and finally to Europe/London. That last fallback is the behavior
this module replaces, which is what makes the migration safe: the worst case
is the old answer.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, time, timezone
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..services.location import (
    BOOTSTRAP_TZ,
    resolve_day_tz,
    tz_at,
    tz_for,
)
from .request_tz import request_zone

logger = logging.getLogger(__name__)


def _recover(conn) -> None:
    """Put the caller's transaction back in a usable state.

    Every failure path here runs on the REQUEST's own connection. psycopg2
    leaves a transaction ABORTED after a failed statement, so swallowing the
    exception and returning a sensible zone still leaves the endpoint to die
    on its next query with "current transaction is aborted". Falling back has
    to include rolling back, or the fallback is a lie.
    """
    try:
        conn.rollback()
    except Exception:
        logger.exception("day: rollback failed")


def _utc_now() -> datetime:
    """Naive UTC, because `location_fixes.ts_utc` is a naive TIMESTAMP and
    comparing an aware value against it is a type error, not a conversion."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _zone(name: Optional[str]) -> ZoneInfo:
    """An IANA name as a ZoneInfo, never raising.

    The shapefile can name a zone this machine's tzdata doesn't carry (it
    ships its own boundary data and is updated on a different cadence). That
    is a stale-package problem, not a reason to fail a request."""
    try:
        return ZoneInfo(name or BOOTSTRAP_TZ)
    except (ZoneInfoNotFoundError, ValueError):
        logger.warning("day: unknown zone %r; using %s", name, BOOTSTRAP_TZ)
        return ZoneInfo(BOOTSTRAP_TZ)


def zone_now(conn, user_id: str) -> ZoneInfo:
    """The zone he is in right now.

    The browser gets asked first. If this request came from a device, that
    device knows its own zone exactly, and the whole question is what day it
    is on the screen in front of him. The location tables are the phone's
    account of where he is, which is the right answer for a cron job and a
    second-best one for a laptop: it can be hours stale, and on the evening he
    lands it has not been written at all. That was the reported bug — 19:24 on
    the East Coast, and the Wiki opening tomorrow's note because London had
    already ticked over.

    Failing that, the latest fix (`tz_at`) rather than the day rollup, because
    a flight that landed this morning is in `location_fixes` the moment the
    phone reports and in `location_days` only after the rollup runs. Asking
    the rollup would keep saying London for the rest of the day he arrived.
    """
    from_browser = request_zone()
    if from_browser is not None:
        return from_browser
    try:
        return _zone(tz_at(conn, user_id, _utc_now()))
    except Exception:
        # tz_at hits the fixes table; tz_for is the one that swallows its own
        # failures, so it is the right thing to fall back to — but only after
        # the connection is usable again, or tz_for fails too and the caller's
        # next query dies regardless of what we return.
        logger.exception("day: zone_now failed; falling back to the day rollup")
        _recover(conn)
        return _zone(tz_for(conn, user_id))


def today_for(conn, user_id: str) -> date:
    """The calendar date it is where he is."""
    return datetime.now(zone_now(conn, user_id)).date()


def today_iso(conn, user_id: str) -> str:
    """`today_for` as YYYY-MM-DD, which is what most callers actually want."""
    return today_for(conn, user_id).isoformat()


def zone_for_day(conn, user_id: str, day: str) -> ZoneInfo:
    """The zone one calendar day's boundaries are drawn in.

    That is the zone the day *ended* in — destination wins after arrival — so
    a day he flew into New York is bounded by New York's midnight at its far
    end. See services/location.py for why."""
    return _zone(tz_for(conn, user_id, day))


def wall_time_to_utc(conn, user_id: str, day: str, t: time) -> datetime:
    """A wall-clock time typed on `day`, as the naive UTC instant to store.

    Two passes, because a wall-clock time doesn't name an instant until you
    know the zone, and on a travel day the zone depends on the instant. Pass
    one reads it in the zone he woke in; pass two re-reads it in the zone he
    was actually in by then.

    That second pass is the whole point: "19:00" on a London->New York day
    stores as 23:00 UTC rather than 18:00, because by 7pm he had landed. One
    pass files the dinner five hours early, and five hours is enough to move
    it onto the wrong calendar day.
    """
    on = date.fromisoformat(day)
    try:
        start_tz, _, _ = resolve_day_tz(conn, user_id, day)
    except Exception:
        logger.exception("day: resolve_day_tz failed for %s; using %s", day, BOOTSTRAP_TZ)
        _recover(conn)
        start_tz = BOOTSTRAP_TZ

    guess = datetime.combine(on, t, tzinfo=_zone(start_tz))
    try:
        zone = _zone(tz_at(conn, user_id,
                           guess.astimezone(timezone.utc).replace(tzinfo=None)))
    except Exception:
        logger.exception("day: tz_at failed for %s %s; keeping %s", day, t, start_tz)
        _recover(conn)
        zone = _zone(start_tz)

    local = datetime.combine(on, t, tzinfo=zone)
    return local.astimezone(timezone.utc).replace(tzinfo=None)
