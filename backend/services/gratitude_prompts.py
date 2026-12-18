"""The daily gratitude prompt (HUD-320).

Every minute, cron asks the app (POST /api/internal/gratitude/prompts,
scripts/gratitude-prompts.sh) to run `run` once. For each person with
`gratitude.enabled` true:

* their local time comes from services/time_zones.prompt_zone: the zone
  their browser or app last reported, else their latest location fix, else
  the day rollup, else Europe/London; the order today_for uses, so the push
  and the page agree on "today";
* they are due for 60 minutes from the first instant their local clock
  reads gratitude.time or later on their local date, and they have no entry
  for that date yet. On a spring-forward day a time inside the gap (02:30
  in New York on Mar 14 2027) starts the window at the first instant after
  it (03:00); on a fall-back day a time that happens twice starts at the
  first, and the ledger keeps it to one send;
* the run claims the ledger row first (`notification_sends`, m229: INSERT …
  ON CONFLICT DO NOTHING) and only the run whose INSERT took sends, so two
  overlapping runs or a retry send once;
* then `notify` pushes to their phone and browsers, and emails only if
  nothing took the push (services/notify.py).

At most once, never twice: the claim commits before the send. If the
process dies between the two (a deploy, an OOM, a restart), that person gets
no prompt that day; nothing retries a claimed row. A missed reminder is
better than a doubled one, and the journal itself still works.

The window never crosses midnight: a time of 23:30 is a 30-minute window,
because the prompt asks about "today", and after midnight that is the next
day. Someone who turns the journal on after their window has passed (on at
22:30 with a 21:00 time) is first asked tomorrow; someone who turns it on
inside the window (21:30) is asked within the minute. `due` is the whole
decision and is pure, so the tests drive it directly.

No item text is read here: only whether an entry exists.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .gratitude import DEFAULT_TIME, PREF_KEY, TIME_KEY, valid_time

logger = logging.getLogger(__name__)

# The push's title, body and tap URL are fixed in services/notify.py KINDS.
KIND = "gratitude_prompt"
WINDOW = timedelta(minutes=60)
FALLBACK_TZ = "Europe/London"


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name or FALLBACK_TZ)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo(FALLBACK_TZ)


def window_start(day: date, tz: str, time_hhmm: str) -> datetime:
    """The first instant (UTC) on `day` at which the local clock reads
    `time_hhmm` or later. A wall time in a spring-forward gap has no instant
    of its own; the first instant after the gap is it. A wall time that
    happens twice (fall-back) is its first occurrence."""
    if not valid_time(time_hhmm):
        time_hhmm = DEFAULT_TIME
    z = _zone(tz)
    h, m = (int(x) for x in time_hhmm.split(":"))
    wall = datetime(day.year, day.month, day.day, h, m)
    first = wall.replace(tzinfo=z, fold=0).astimezone(timezone.utc)
    if first.astimezone(z).replace(tzinfo=None) == wall:
        return first
    # In a gap: fold=1 reads it with the offset after the change, which lands
    # before the gap; step forward to the first minute whose local clock has
    # passed the wall time. A gap is at most a few hours.
    t = wall.replace(tzinfo=z, fold=1).astimezone(timezone.utc).replace(second=0, microsecond=0)
    for _ in range(24 * 60):
        if t.astimezone(z).replace(tzinfo=None) >= wall:
            return t
        t += timedelta(minutes=1)
    return first


def prompt_window(now_utc: datetime, tz: str, time_hhmm: str) -> Optional[date]:
    """The local date whose prompt window `now_utc` falls in, or None. The
    window is 60 real minutes and never runs past local midnight: the prompt
    asks about "today"."""
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    local = now_utc.astimezone(_zone(tz))
    day = local.date()
    start = window_start(day, tz, time_hhmm)
    if start <= now_utc < start + WINDOW and start.astimezone(_zone(tz)).date() == day:
        return day
    return None


def due(now_utc: datetime, tz: str, time_hhmm: str, has_entry: bool, already_sent: bool) -> Optional[date]:
    """The local date to prompt for, or None. Pure."""
    day = prompt_window(now_utc, tz, time_hhmm)
    if day is None or has_entry or already_sent:
        return None
    return day


# ─── The run ─────────────────────────────────────────────────────────

def candidates(conn) -> list[tuple[int, str]]:
    """(user id, time) for every person (not agent) with the journal on."""
    rows = conn.execute(
        "SELECT p.user_id, t.value AS time FROM user_preferences p "
        "JOIN users u ON u.id = p.user_id "
        "LEFT JOIN user_preferences t ON t.user_id = p.user_id AND t.key = %s "
        "WHERE p.key = %s AND p.value = 'true'::jsonb AND COALESCE(u.kind, 'person') = 'person' "
        "ORDER BY p.user_id",
        (TIME_KEY, PREF_KEY)).fetchall()
    out = []
    for r in rows:
        t = r["time"]
        out.append((r["user_id"], t if valid_time(t) else DEFAULT_TIME))
    return out


def zone_of(conn, user_id: int, now_utc: datetime) -> str:
    """The person's zone for a job with no request (services/time_zones.py)."""
    from .time_zones import prompt_zone
    return prompt_zone(conn, user_id, now_utc)


def _exists(conn, sql: str, params) -> bool:
    return conn.execute(sql, params).fetchone() is not None


def claim(conn, user_id: int, day: date) -> bool:
    """True only for the one caller whose INSERT made the ledger row."""
    row = conn.execute(
        "INSERT INTO notification_sends (user_id, kind, local_date) VALUES (%s, %s, %s) "
        "ON CONFLICT (user_id, kind, local_date) DO NOTHING RETURNING user_id",
        (user_id, KIND, day)).fetchone()
    return row is not None


def run(get_conn=None, now_utc: Optional[datetime] = None, notify_fn: Optional[Callable] = None,
        zone_fn: Callable = zone_of) -> dict:
    """One pass. Returns counts, never names or text."""
    if get_conn is None:
        from ..database import get_db_context as get_conn
    if notify_fn is None:
        from .notify import notify as notify_fn
    from .notify import channels
    now_utc = now_utc or datetime.now(timezone.utc)
    counts = {"enabled": 0, "due": 0, "sent": 0, "errors": 0}
    claimed: list[tuple[int, date]] = []
    from . import db_context
    with db_context.cross_user("sweep.gratitude"), get_conn() as conn:
        people = candidates(conn)
    counts["enabled"] = len(people)
    for user_id, t in people:
        # as_user outside the try: a conflict is a programming error, not one
        # person's bad night. The connection inside it: a pool that is full
        # for this person must not end the pass for everyone after them, or
        # lose the prompts already claimed.
        with db_context.as_user(user_id):
            try:
                with get_conn() as conn:
                    try:
                        tz = zone_fn(conn, user_id, now_utc)
                        day = prompt_window(now_utc, tz, t)
                        if day is None:
                            continue
                        has_entry = _exists(conn, "SELECT 1 FROM gratitude_entries WHERE user_id = %s AND entry_date = %s",
                                            (user_id, day))
                        sent = _exists(conn, "SELECT 1 FROM notification_sends WHERE user_id = %s AND kind = %s "
                                       "AND local_date = %s", (user_id, KIND, day))
                        if due(now_utc, tz, t, has_entry, sent) is None:
                            continue
                        counts["due"] += 1
                        if claim(conn, user_id, day):
                            conn.commit()
                            claimed.append((user_id, day))
                        else:
                            conn.rollback()
                    except Exception:
                        try:
                            conn.rollback()
                        except Exception:  # noqa: BLE001
                            pass
                        raise
            except Exception as e:  # noqa: BLE001
                counts["errors"] += 1
                logger.error("gratitude prompts: user %s failed: %s", user_id, type(e).__name__)
    for user_id, day in claimed:
        with db_context.as_user(user_id):
            try:
                result = notify_fn(user_id, KIND, email_dedupe_key=f"{KIND}:{user_id}:{day.isoformat()}")
            except Exception as e:  # noqa: BLE001
                counts["errors"] += 1
                logger.error("gratitude prompts: notify failed for user %s: %s", user_id, type(e).__name__)
                continue
            try:
                with get_conn() as conn:
                    conn.execute("UPDATE notification_sends SET channels = %s WHERE user_id = %s AND kind = %s "
                                 "AND local_date = %s", (channels(result), user_id, KIND, day))
                    conn.commit()
            except Exception as e:  # noqa: BLE001
                logger.error("gratitude prompts: ledger update failed for user %s: %s", user_id, type(e).__name__)
        counts["sent"] += 1
    if counts["due"] or counts["errors"]:
        logger.info("gratitude prompts: %s", counts)
    return counts
