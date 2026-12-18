"""Timezone handling for manually logged workouts.

A manual workout stores an absolute instant (TIMESTAMPTZ) plus the IANA zone
the session actually happened in. The instant alone is enough to place it on
a timeline, but not to answer "what time did I train?" once you travel —
07:00 in New York and 12:00 in London are the same instant, and only one of
them is the answer. So wall-clock questions (which day, which hour) get asked
in the workout's own zone rather than the server's.

Everything on the wire is ISO-8601 UTC, with `timezone` alongside it, so no
consumer has to guess. Guessing is what put every workout an hour late in
Apple Health for the half of the year the UK is on BST.
"""

from datetime import datetime, timezone as dt_timezone
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# The zone every pre-migration naive timestamp was actually written in.
#
# Deliberately NOT migrated to the location-derived zone. This is not a
# day-boundary question — it is a fact about rows that already exist. A
# workout row carries its own `timezone`; DEFAULT_TZ is only ever the
# COALESCE fallback for legacy rows that predate that column, and those
# really were logged in London (see m061_workout_timezones). Resolving them
# against wherever he happens to be today would re-date old sessions every
# time he flies.
#
# The one genuinely open question — what zone to stamp on a NEW session whose
# client didn't name one — is answered in routers/workouts.py:start_workout
# from his current location, not here.
DEFAULT_TZ = "Europe/London"


def local_expr(col: str) -> str:
    """SQL for a manual-workout timestamp as wall-clock time in the zone that
    session was recorded in. `col` must be table-qualified ("mw.start_time")
    unless the query selects from `manual_workouts` unaliased."""
    table = col.rsplit(".", 1)[0] if "." in col else "manual_workouts"
    return f"({col} AT TIME ZONE COALESCE({table}.timezone, '{DEFAULT_TZ}'))"


def local_date_expr(col: str) -> str:
    """The calendar date a manual workout falls on where it was performed."""
    return f"{local_expr(col)}::date"


def utc_iso_expr(col: str) -> str:
    """SQL rendering a TIMESTAMPTZ as an unambiguous ISO-8601 UTC string.
    Kept as text (not a datetime) because these rows get merged and sorted
    alongside string timestamps from the Strong/Oura sources."""
    return f"""to_char({col} AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"')"""


def resolve_tz(name: Optional[str]) -> ZoneInfo:
    """Validate an IANA zone name from a client, falling back to DEFAULT_TZ."""
    if not name:
        return ZoneInfo(DEFAULT_TZ)
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        from fastapi import HTTPException
        raise HTTPException(status_code=400, detail=f"unknown timezone: {name}")


def as_aware(value):
    """Pin a DB timestamp to an instant. Post-migration these arrive aware;
    the naive branch only covers a database that hasn't migrated yet, where
    the legacy reading is the right one."""
    if isinstance(value, datetime) and value.tzinfo is None:
        return value.replace(tzinfo=ZoneInfo(DEFAULT_TZ))
    return value


def iso_utc(value) -> Optional[str]:
    """Render a DB timestamptz as an ISO-8601 UTC string for the wire."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return as_aware(value).astimezone(dt_timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return str(value)


def workout_local_date(value, tz_name: Optional[str]) -> Optional[str]:
    """The calendar date a workout falls on where it was performed."""
    value = as_aware(value)
    if not isinstance(value, datetime):
        return str(value).split(" ")[0].split("T")[0] if value else None
    return value.astimezone(resolve_tz(tz_name)).date().isoformat()


def parse_instant(value: str, tz: ZoneInfo) -> datetime:
    """Turn a client datetime into an absolute instant.

    An offset-bearing string ("...+01:00", "...Z") is already absolute and is
    taken at face value. A naive one — what <input type="datetime-local">
    produces — is wall-clock time and gets read in `tz`."""
    from fastapi import HTTPException
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(status_code=400, detail=f"invalid datetime: {value}")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=tz)
    return parsed
