"""Close or drop workouts nobody finished (HUD-295).

A session started in the logger stays `in_progress` until someone taps Finish.
One of them sat open for 3,405 hours, which skewed durations and left the
logger showing a workout from the spring. A workout is stale when its last
activity (its latest completed set, its last update, its start, whichever is
latest) is more than STALE_AFTER ago.

  * stale with a completed set -> finished, ended at that set, `auto_closed`
  * stale with no sets, notes or heart-rate samples -> deleted
  * stale with none completed but something else typed or imported -> finished
    at its last activity instead, so nothing is lost
Duration runs from the start, so a session opened long before its first set
carries that gap; the "Auto-finished" note says the figure wasn't confirmed.

One function, `prune_stale_workouts`, called by the migration that backfills
(m220) and by every read of the open workout, so nobody sees a stale one. It
does not commit: the caller owns the transaction.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone
from typing import Optional

logger = logging.getLogger(__name__)

STALE_AFTER = timedelta(hours=6)

# Once `manual_workouts.plan_json` (m231) is observed on a Postgres database,
# it is never dropped; cache True per (host/port/dbname) so GET /api/workouts/home
# does not query information_schema.columns on every dashboard load (HUD-536).
_PLAN_COL_LOCK = threading.Lock()
_PLAN_COL_SEEN: set[str] = set()


def _pg_db_key(conn) -> Optional[str]:
    for candidate in (conn, getattr(conn, "_conn", None)):
        if candidate is None:
            continue
        if any(cls.__module__.startswith("psycopg2") for cls in type(candidate).__mro__):
            dsn = getattr(candidate, "dsn", "") or ""
            parts = sorted(tok for tok in dsn.split() if tok.startswith(("host=", "port=", "dbname=")))
            return " ".join(parts) or "pg:default"
    return None


def _aware(value) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value


def _holds_data(conn, workout_id, user_id) -> bool:
    """Anything a person typed or imported, so deleting would lose it."""
    for sql, params in (
        ("SELECT 1 FROM manual_sets WHERE workout_id = %s", (workout_id,)),
        ("SELECT 1 FROM manual_workouts WHERE id = %s AND user_id = %s AND COALESCE(notes, '') <> ''",
         (workout_id, user_id)),
        ("SELECT 1 FROM manual_exercise_notes WHERE workout_id = %s AND notes <> ''", (workout_id,)),
        ("SELECT 1 FROM workout_hr_samples WHERE workout_id = %s", (workout_id,)),
    ):
        if conn.execute(sql + " LIMIT 1", params).fetchone():
            return True
    return False


def _has_plan_columns(conn) -> bool:
    """m220 runs this before m231 adds plan_json; ask rather than assume.
    Once True is observed on a Postgres DB, cache it for the process lifetime."""
    db_key = _pg_db_key(conn)
    if db_key is not None:
        with _PLAN_COL_LOCK:
            if db_key in _PLAN_COL_SEEN:
                return True
    try:
        present = conn.execute(
            "SELECT 1 FROM information_schema.columns WHERE table_name = 'manual_workouts' "
            "AND column_name = 'plan_json' LIMIT 1").fetchone() is not None
    except Exception:       # no information_schema: the development SQLite file
        return False
    if present and db_key is not None:
        with _PLAN_COL_LOCK:
            _PLAN_COL_SEEN.add(db_key)
    return present


def _revert_unworked_plan(conn, w) -> bool:
    """A started plan with nothing checked after six idle hours goes back to
    planned instead of being deleted (the plan is data Claude wrote for him).
    False when the workout is not from a plan."""
    from .workout_log import safe_zone
    from .planned_workouts import local_midnight_utc
    uid = w["user_id"]
    row = conn.execute(
        "SELECT plan_date, timezone FROM manual_workouts "
        "WHERE id = %s AND user_id = %s AND plan_json IS NOT NULL AND plan_date IS NOT NULL",
        (w["id"], uid)).fetchone()
    if row is None:
        return False
    midnight = local_midnight_utc(row["plan_date"], safe_zone(row["timezone"]))
    conn.execute(
        "UPDATE manual_workouts SET status = 'planned', start_time = %s, "
        "updated_at = CURRENT_TIMESTAMP WHERE id = %s AND user_id = %s",
        (midnight, w["id"], uid))
    logger.info("workout prune: unworked plan %s (user %s) returned to planned", w["id"], uid)
    return True


def prune_stale_workouts(conn, user_id=None, now: Optional[datetime] = None) -> tuple[int, int]:
    """Returns (closed, deleted). `user_id=None` sweeps every person."""
    from ..utils.calories import estimate_strength_calories

    planned_cols = _has_plan_columns(conn)

    now = _aware(now) or datetime.now(timezone.utc)
    cutoff = now - STALE_AFTER
    sql = ("SELECT id, user_id, start_time, end_time, updated_at FROM manual_workouts "
           "WHERE status = 'in_progress'")
    params: tuple = ()
    if user_id is not None:
        sql += " AND user_id = %s"
        params = (user_id,)
    closed = deleted = 0
    for w in conn.execute(sql, params).fetchall():
        uid = w["user_id"]
        start = _aware(w["start_time"])
        last_set = conn.execute(
            "SELECT MAX(completed_at) AS t FROM manual_sets "
            "WHERE workout_id = %s AND completed_at IS NOT NULL", (w["id"],)
        ).fetchone()["t"]
        last_set = _aware(last_set)
        last = max(t for t in (start, _aware(w["updated_at"]), last_set) if t is not None)
        if last >= cutoff:
            continue
        if last_set is None and planned_cols and _revert_unworked_plan(conn, w):
            continue
        if last_set is None and not _holds_data(conn, w["id"], uid):
            conn.execute("DELETE FROM manual_workouts WHERE id = %s AND user_id = %s", (w["id"], uid))
            logger.info("workout prune: deleted empty stale workout %s (user %s, started %s)",
                        w["id"], w["user_id"], start)
            deleted += 1
            continue
        if planned_cols:
            # Closed at its last checked set: what was never checked goes, as
            # at Finish. A no-op for a workout that did not come from a plan.
            from .planned_workouts import prune_unchecked
            prune_unchecked(conn, w["user_id"], w["id"])
        # The person's own end time (set by backdating) wins over the last set.
        end = _aware(w["end_time"]) or last_set or last
        end = max(end, start)
        duration = int((end - start).total_seconds())
        volume = conn.execute(
            "SELECT COALESCE(SUM(CASE WHEN set_type = 'working' "
            "THEN COALESCE(weight_kg, 0) * COALESCE(reps, 0) ELSE 0 END), 0) AS v "
            "FROM manual_sets WHERE workout_id = %s", (w["id"],)
        ).fetchone()["v"]
        conn.execute(
            "UPDATE manual_workouts SET status = 'completed', auto_closed = TRUE, "
            "end_time = %s, duration_seconds = %s, calories = %s, "
            "updated_at = CURRENT_TIMESTAMP WHERE id = %s AND user_id = %s",
            (end, duration, estimate_strength_calories(duration, volume), w["id"], uid),
        )
        logger.info("workout prune: auto-closed workout %s (user %s) at its last set",
                    w["id"], w["user_id"])
        closed += 1
    return closed, deleted
