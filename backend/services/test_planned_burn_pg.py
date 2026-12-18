#!/usr/bin/env python3
"""Deficit mode's goal and end of day estimates on a real Postgres (HUD-458).

test_planned_burn.py uses a fake connection and SQLite, so neither has run the
REST or MCP sleep and MET queries against the real schema. This does, bootstrapped from
the code (backend/database.py and every migration): /energy-balance through the
real connection pool, and `_mcp_day_goal` through the MCP server's own wrapper.

`PLANNED_BURN_TEST_DATABASE_URL` names a superuser login on a local throwaway
cluster. It creates and drops one database, `hh_planned_burn_test`, and nothing
cluster-wide. Unset under ./scripts/test.sh (FULLDNA_TEST_SUITE=1) it reports
and exits 0; unset anywhere else it fails. scripts/pg-suite.sh runs it.

  docker run -d --rm -e POSTGRES_PASSWORD=pw -p 127.0.0.1:55491:5432 postgres:16
  PLANNED_BURN_TEST_DATABASE_URL=postgresql://postgres:pw@127.0.0.1:55491/postgres \\
      .venv/bin/python backend/services/test_planned_burn_pg.py
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "mcp_server"))

URL = os.environ.get("PLANNED_BURN_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs PLANNED_BURN_TEST_DATABASE_URL; run scripts/pg-suite.sh")
        sys.exit(0)
    print("FAIL: PLANNED_BURN_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres; "
          "see the top of this file. (Under ./scripts/test.sh it reports and exits 0.)")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_planned_burn_test"
_dsn = parse_dsn(URL)
if _dsn.get("host", "") not in ("localhost", "127.0.0.1", "::1") or \
        _dsn.get("hostaddr") not in (None, "127.0.0.1", "::1"):
    sys.exit("FAIL: PLANNED_BURN_TEST_DATABASE_URL must be a local throwaway cluster.")
for _var in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
    if os.environ.get(_var):
        sys.exit(f"FAIL: {_var} is set; unset it so the URL alone decides where this connects.")
DB_URL = (f"postgresql://{_dsn.get('user', 'postgres')}"
          + (f":{_dsn['password']}" if _dsn.get("password") else "")
          + f"@{_dsn.get('host')}:{_dsn.get('port', '5432')}/{TEST_DB}")

TMP = Path(tempfile.mkdtemp(prefix="planned_burn_pg_test_"))
os.environ["DATABASE_URL"] = DB_URL
os.environ.setdefault("JWT_SECRET_KEY", "planned-burn-test")
os.environ["UPLOAD_DIR"] = str(TMP / "uploads")
os.environ["WIKI_IMAGES_DIR"] = str(TMP / "uploads" / "wiki-images")
os.environ["EMAIL_KICK"] = "0"
os.environ.pop("POSTHOG_ENABLED", None)

A_ID, B_ID = 4001, 4002
TODAY = "2026-10-31"
YESTERDAY = "2026-10-30"
LONDON = ZoneInfo("Europe/London")  # GMT on this date
HALFWAY = datetime(2026, 10, 31, 15, 30, tzinfo=LONDON)  # halfway through 08:00 to 23:00
EVENING = datetime(2026, 10, 31, 18, 0, tzinfo=LONDON)  # S is 0.75 for TWO_BLOCKS
DEFICIT = 500
# Ten days, 2000 to 2900 kcal: the 25th percentile is 2225.
TEN = [2000 + 100 * i for i in range(10)]

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:600]}"))
    if not cond:
        failures.append(name)


def _admin(statement):
    c = psycopg2.connect(URL)
    c.autocommit = True
    c.cursor().execute(statement)
    c.close()


def sql(q, params=None):
    c = psycopg2.connect(DB_URL)
    c.autocommit = True
    c.cursor().execute(q, params)
    c.close()


def met_json(blocks):
    """A day's raw_json: its array from 04:00, active at MET 3 in each block."""
    items = [1.0] * 1440
    for a, b in blocks:
        items[a:b] = [3.0] * (b - a)
    return json.dumps({"met": {"interval": 60, "items": items}})


TWO_BLOCKS = ((240, 480), (720, 960))  # 08:00 to 12:00 and 16:00 to 20:00
LATE_BLOCK = ((960, 1200),)  # 20:00 to midnight


def _activity(uid, day, total, active):
    sql("INSERT INTO oura_daily_activity (id, user_id, day, active_calories, total_calories) "
        "VALUES (%s, %s, %s, %s, %s)", (f"a-{uid}-{day}", uid, day, active, total))


def _sleep(uid, day, kind, began, woke, n=""):
    sql("INSERT INTO oura_sleep_sessions (id, user_id, day, type, bedtime_start, bedtime_end) "
        "VALUES (%s, %s, %s, %s, %s, %s)", (f"s-{uid}-{day}-{kind}{n}", uid, day, kind, began, woke))


def _seed():
    for uid in (A_ID, B_ID):
        sql("INSERT INTO users (id, email) VALUES (%s, %s)", (uid, f"{uid}@planned-burn.test"))
        sql("INSERT INTO food_goals (user_id, calorie_goal, protein_goal, goal_mode, calorie_deficit) "
            "VALUES (%s, 2000, 150, 'deficit', %s)", (uid, DEFICIT))
    end = date.fromisoformat(YESTERDAY)
    for i, total in enumerate(TEN):
        day = end - timedelta(days=len(TEN) - i)
        before = day - timedelta(days=1)
        _activity(A_ID, day.isoformat(), total, max(0, total - 2025))
        _sleep(A_ID, day.isoformat(), "long_sleep", f"{before}T23:00:00+00:00", f"{day}T06:30:00+00:00")
        # Another person's days are huge and their nights end at 04:00.
        _activity(B_ID, day.isoformat(), 9000, 6975)
        _sleep(B_ID, day.isoformat(), "long_sleep", f"{day}T02:00:00+00:00", f"{day}T04:00:00+00:00")
    _activity(A_ID, TODAY, 1825, 125)
    _sleep(A_ID, TODAY, "long_sleep", f"{YESTERDAY}T23:00:00+00:00", f"{TODAY}T08:00:00+00:00")
    # Longer than the night, so only the type filter can leave it out.
    _sleep(A_ID, TODAY, "late_nap", f"{TODAY}T05:00:00+00:00", f"{TODAY}T15:00:00+00:00")
    _sleep(B_ID, TODAY, "long_sleep", f"{TODAY}T00:00:00+00:00", f"{TODAY}T14:00:00+00:00")


def _freeze(now):
    from backend.routers import food
    from backend.services import planned_burn
    import dna_server as D
    planned_burn.reset_curve_cache()
    food.today_iso = lambda conn, uid: TODAY  # noqa: E731
    food.zone_now = lambda conn, uid: LONDON  # noqa: E731
    food._now_in = lambda zone: now  # noqa: E731
    D._local_today = lambda: date.fromisoformat(TODAY)  # noqa: E731
    D.current_user_id = lambda: A_ID  # noqa: E731
    D._zone_now = lambda: "Europe/London"  # noqa: E731
    D._now_in = lambda zone: now  # noqa: E731
    return food, D, planned_burn


def _both(now):
    """/energy-balance's goal block and `_mcp_day_goal`, each with an empty cache."""
    food, D, planned_burn = _freeze(now)
    goal = food.get_energy_balance(user=SimpleNamespace(user_id=A_ID))["goal"]
    planned_burn.reset_curve_cache()
    conn = D.get_db()
    try:
        mcp = D._mcp_day_goal(conn, {"base_goal": 2000, "goal_mode": "deficit", "calorie_deficit": DEFICIT}, TODAY)
    finally:
        conn.close()
    return goal, mcp


KEYS = ("adjusted_calorie_goal", "burn_basis", "planning_burn", "typical_burn", "typical_days",
        "end_of_day_burn_estimate", "end_of_day_goal_estimate")


def test_sleep_fallback():
    """No MET stored yet, so waking hours decide: the sleep queries run."""
    goal, mcp = _both(HALFWAY)
    check("REST: the sleep query runs on the real schema and gives the estimates",
          (goal["adjusted_calorie_goal"], goal["burn_basis"], goal["end_of_day_burn_estimate"],
           goal["end_of_day_goal_estimate"]) == (1325, "so_far", 2250, 1750), goal)
    check("REST: only this person's days are typical",
          (goal["typical_burn"], goal["typical_days"]) == (2225, 10), goal)
    check("MCP: the sleep query runs on the real schema and gives the same figures",
          all(mcp[k] == goal[k] for k in KEYS), (mcp, goal))


def test_met_shape():
    """MET stored: the raw_json queries run, per person, and only over the window."""
    for uid, blocks in ((A_ID, TWO_BLOCKS), (B_ID, LATE_BLOCK)):
        sql("UPDATE oura_daily_activity SET raw_json = %s WHERE user_id = %s AND day <> %s",
            (met_json(blocks), uid, TODAY))
    # Today's own array is late-shaped; it must not count.
    sql("UPDATE oura_daily_activity SET raw_json = %s WHERE user_id = %s AND day = %s",
        (met_json(LATE_BLOCK), A_ID, TODAY))
    goal, mcp = _both(EVENING)
    check("REST: the MET query runs on the real schema, this person's window only",
          (goal["end_of_day_burn_estimate"], goal["end_of_day_goal_estimate"]) == (2200, 1700), goal)
    check("MCP: the MET query runs on the real schema and gives the same figures",
          all(mcp[k] == goal[k] for k in KEYS), (mcp, goal))

    # Another person's row for today, stored ahead of this person's, so a read
    # that drops the user filter finds theirs first.
    sql("DELETE FROM oura_daily_activity WHERE user_id = %s AND day = %s", (A_ID, TODAY))
    _activity(B_ID, TODAY, 9000, 6975)
    sql("UPDATE oura_daily_activity SET raw_json = %s WHERE user_id = %s AND day = %s",
        (json.dumps({"class_5_min": "1" * 280}), B_ID, TODAY))
    _activity(A_ID, TODAY, 1825, 125)
    # Today's row says it was last synced at 10:00: S is 0.25, not 0.75.
    sql("UPDATE oura_daily_activity SET raw_json = %s WHERE user_id = %s AND day = %s",
        (json.dumps({"class_5_min": "1" * 72}), A_ID, TODAY))
    goal, mcp = _both(EVENING)
    check("REST: today's row sets the horizon on the real schema",
          (goal["end_of_day_burn_estimate"], goal["end_of_day_goal_estimate"]) == (2300, 1800), goal)
    check("MCP: today's row sets the horizon on the real schema",
          all(mcp[k] == goal[k] for k in KEYS), (mcp, goal))


def _run():
    _admin(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    _admin(f"CREATE DATABASE {TEST_DB}")
    try:
        from backend import database
        log = io.StringIO()
        with contextlib.redirect_stdout(log):
            database._get_pool()
        bad = [line for line in log.getvalue().splitlines() if "failed" in line.lower()]
        check("schema and every migration bootstrap", not bad, bad)
        _seed()
        test_sleep_fallback()
        test_met_shape()
    finally:
        try:
            _admin(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
        except Exception as e:  # noqa: BLE001 - cleanup must not hide the result
            print(f"  (cleanup: {e})")
    print(f"\n{'FAIL' if failures else 'ok'}: {len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
