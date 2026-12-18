"""The zone a person last reported, for jobs with no browser (HUD-320).

Every API call from the web app and the iOS app carries the device's IANA
zone in `X-Time-Zone` (utils/request_tz.py), and `today_for` trusts it first.
Cron has no request, so without a stored copy the gratitude prompt fell back
to location fixes and then to London: someone in California with no fixes
was asked at 21:00 London time, and "today" on the push and on the page were
different days.

`remember_request_zone(user_id)` stores the request's zone in
`user_time_zones` (m229). It is called where a person sets or reads their
reminder (saving gratitude preferences, GET /api/gratitude/today) and where a
device registers for push. It writes only when the zone changed, remembered
in memory per process, so it costs a dictionary lookup on most calls. It uses
its own connection and never raises: a failure here must not fail the
request that called it.

`prompt_zone(conn, user_id, now_utc)` is the zone a scheduled job uses, in
today_for's order with the header's stored copy standing in for the header:

  1. the zone the browser or app last reported (user_time_zones);
  2. the zone of the latest trusted location fix (location.tz_at), which
     itself falls back to the day rollup's last zone;
  3. Europe/London, only when there is nothing else.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone
from typing import Optional

logger = logging.getLogger(__name__)

FALLBACK_TZ = "Europe/London"
_seen: dict[int, str] = {}
_seen_lock = threading.Lock()


def stored_zone(conn, user_id: int) -> Optional[str]:
    from ..utils.request_tz import normalize
    row = conn.execute("SELECT tz FROM user_time_zones WHERE user_id = %s", (user_id,)).fetchone()
    return normalize(row["tz"]) if row else None


def remember(conn, user_id: int, tz: str) -> None:
    """Upsert; `updated_at` is when this zone was last reported, which
    location.py compares with the newest fix (HUD-432). Write volume stays
    one per person per process via `_seen`. The caller commits."""
    conn.execute(
        "INSERT INTO user_time_zones (user_id, tz, updated_at) VALUES (%s, %s, now()) "
        "ON CONFLICT (user_id) DO UPDATE SET tz = EXCLUDED.tz, updated_at = now()",
        (user_id, tz))


def remember_request_zone(user_id: int, get_conn=None) -> bool:
    """Store the current request's X-Time-Zone for this person. True when a
    write was attempted and succeeded. Never raises."""
    try:
        from ..utils.request_tz import request_tz
        tz = request_tz()
        if not tz or not user_id:
            return False
        with _seen_lock:
            if _seen.get(user_id) == tz:
                return False
        if get_conn is None:
            from ..database import get_db_context as get_conn
        with get_conn() as conn:
            remember(conn, user_id, tz)
            conn.commit()
        with _seen_lock:
            _seen[user_id] = tz
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning("time zones: could not store the zone for user %s: %s", user_id, type(e).__name__)
        return False


def prompt_zone(conn, user_id: int, now_utc: datetime) -> str:
    """The zone for a job with no request. Never raises."""
    try:
        z = stored_zone(conn, user_id)
        if z:
            return z
    except Exception:  # noqa: BLE001
        _rollback(conn)
    from .location import tz_at, tz_for
    try:
        return tz_at(conn, user_id, now_utc.astimezone(timezone.utc).replace(tzinfo=None)) or FALLBACK_TZ
    except Exception:  # noqa: BLE001
        _rollback(conn)
        try:
            return tz_for(conn, user_id) or FALLBACK_TZ
        except Exception:  # noqa: BLE001
            return FALLBACK_TZ


def _rollback(conn) -> None:
    try:
        conn.rollback()
    except Exception:  # noqa: BLE001
        pass
