#!/usr/bin/env python3
"""HUD-295: stale open workouts are finished or dropped, and nothing else is.

    .venv/bin/python backend/services/test_workout_prune.py
"""

from __future__ import annotations

import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("JWT_SECRET_KEY", "test")

from backend.services.workout_prune import prune_stale_workouts  # noqa: E402

_fails: list[str] = []
NOW = datetime(2026, 10, 19, 12, 0, tzinfo=timezone.utc)


def check(name, ok, detail=None):
    print(f"  {'ok  ' if ok else 'FAIL'} {name}" + ("" if ok or detail is None else f": {detail!r}"))
    if not ok:
        _fails.append(name)


class Conn:
    """SQLite behind the %s-style placeholders and CURRENT_TIMESTAMP the app uses."""

    def __init__(self):
        self.c = sqlite3.connect(":memory:")
        self.c.row_factory = sqlite3.Row
        self.c.executescript("""
            CREATE TABLE manual_workouts (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER,
                name TEXT, start_time TEXT, end_time TEXT, duration_seconds INTEGER, status TEXT,
                calories INTEGER, updated_at TEXT, auto_closed BOOLEAN NOT NULL DEFAULT 0, notes TEXT);
            CREATE TABLE manual_sets (id INTEGER PRIMARY KEY AUTOINCREMENT, workout_id INTEGER,
                set_type TEXT, weight_kg REAL, reps INTEGER, completed_at TEXT);
            CREATE TABLE manual_exercise_notes (workout_id INTEGER, notes TEXT);
            CREATE TABLE workout_hr_samples (workout_id INTEGER);
        """)

    def execute(self, sql, params=()):
        return self.c.execute(sql.replace("%s", "?").replace("TRUE", "1")
                              .replace("CURRENT_TIMESTAMP", f"'{NOW.isoformat()}'"), params)


def ago(h):
    return (NOW - timedelta(hours=h)).isoformat()


def workout(conn, user, start_h, status="in_progress", sets=(), updated_h=None):
    wid = conn.execute(
        "INSERT INTO manual_workouts (user_id, name, start_time, status, updated_at) VALUES (%s,'W',%s,%s,%s)",
        (user, ago(start_h), status, ago(updated_h if updated_h is not None else start_h))).lastrowid
    for h in sets:
        conn.execute("INSERT INTO manual_sets (workout_id, set_type, weight_kg, reps, completed_at) "
                     "VALUES (%s,'working',100,5,%s)", (wid, ago(h)))
    return wid


def row(conn, wid):
    return conn.execute("SELECT * FROM manual_workouts WHERE id = %s", (wid,)).fetchone()


def _run():
    conn = Conn()
    stale = workout(conn, 1, 9, sets=(8.5, 7), updated_h=7)
    empty = workout(conn, 1, 7)
    fresh_set = workout(conn, 2, 9, sets=(5,), updated_h=9)
    edge = workout(conn, 3, 6)
    just_over = workout(conn, 3, 6.001)
    noted = workout(conn, 3, 8)
    conn.execute("UPDATE manual_workouts SET notes = 'felt good' WHERE id = %s", (noted,))
    backdated = workout(conn, 3, 12, sets=(9,), updated_h=8)
    conn.execute("UPDATE manual_workouts SET end_time = %s WHERE id = %s", (ago(7), backdated))
    fresh_edit = workout(conn, 2, 9, updated_h=1)
    done = workout(conn, 2, 30, status="completed", sets=(29,))
    # Template-prefilled sets have no completed_at: not completed, so not counted.
    unticked = workout(conn, 2, 8)
    conn.execute("INSERT INTO manual_sets (workout_id, set_type, weight_kg, reps) VALUES (%s,'working',50,8)", (unticked,))

    closed, deleted = prune_stale_workouts(conn, user_id=1, now=NOW)
    check("scoped to one user: 1 closed, 1 deleted", (closed, deleted) == (1, 1), (closed, deleted))
    r = row(conn, stale)
    check("stale with sets: finished", r["status"] == "completed")
    check("auto_closed set", bool(r["auto_closed"]))
    check("ends at the last set, not now", datetime.fromisoformat(str(r["end_time"])) == NOW - timedelta(hours=7), r["end_time"])
    check("duration is start to last set", r["duration_seconds"] == 2 * 3600, r["duration_seconds"])
    check("stale with no sets: deleted", row(conn, empty) is None)
    check("other user untouched by a scoped run", row(conn, unticked)["status"] == "in_progress")

    closed, deleted = prune_stale_workouts(conn, now=NOW)
    check("sweep: unticked-sets, noted and backdated closed; empty one deleted",
          (closed, deleted) == (3, 1), (closed, deleted))
    check("unticked sets are kept, closed", row(conn, unticked)["status"] == "completed")
    check("just over 6h and empty: deleted", row(conn, just_over) is None)
    check("set 5h ago: untouched", row(conn, fresh_set)["status"] == "in_progress")
    check("edited 1h ago: untouched", row(conn, fresh_edit)["status"] == "in_progress")
    check("finished: untouched", row(conn, done)["status"] == "completed" and not row(conn, done)["auto_closed"])
    check("exactly 6h idle: untouched (more than 6h is stale)", row(conn, edge)["status"] == "in_progress")
    check("noted workout with no sets is closed, not deleted",
          row(conn, noted)["status"] == "completed" and bool(row(conn, noted)["auto_closed"]))
    check("backdated end_time is honored",
          datetime.fromisoformat(str(row(conn, backdated)["end_time"])) == NOW - timedelta(hours=7))
    check("second sweep does nothing", prune_stale_workouts(conn, now=NOW) == (0, 0))
    only = conn.execute("SELECT COUNT(*) AS n FROM manual_workouts WHERE user_id = 2 AND status = 'in_progress'").fetchone()
    check("fetching the open workout finds only live ones", only["n"] == 2, only["n"])


if __name__ == "__main__":
    _run()
    print("FAIL: " + ", ".join(_fails) if _fails else "ok")
    sys.exit(1 if _fails else 0)
