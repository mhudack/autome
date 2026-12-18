#!/usr/bin/env python3
"""The Daily Brief's focus and change queries on a real Postgres (HUD-548).

test_life_insights_narrative.py proves the rules against fakes that match SQL
by shape. This runs life_insights' actual statements against the real schema
(every migration, m266 included): the `::text` / `::date` casts, the
savepoints `_safe_query_rows` takes, the timestamp and date boundaries of
`build_changes_since`, the focus write and read-back, the fallback when the
column is missing, and m266 run twice.

`LIFE_FOCUS_TEST_DATABASE_URL` names a superuser login on a local throwaway
cluster (scripts/pg-suite.sh provides one). It creates and drops one
database, `hh_life_focus_test`. Unset under ./scripts/test.sh
(FULLDNA_TEST_SUITE=1) it reports and exits 0; unset anywhere else it fails.
All data is synthetic.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

URL = os.environ.get("LIFE_FOCUS_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs LIFE_FOCUS_TEST_DATABASE_URL; run in CI or scripts/pg-suite.sh")
        sys.exit(0)
    print("FAIL: LIFE_FOCUS_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres.")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_life_focus_test"
_dsn = parse_dsn(URL)
if _dsn.get("host", "") not in ("localhost", "127.0.0.1", "::1") or \
        _dsn.get("hostaddr") not in (None, "127.0.0.1", "::1"):
    sys.exit("FAIL: LIFE_FOCUS_TEST_DATABASE_URL must be a local throwaway cluster.")
for _var in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
    if os.environ.get(_var):
        sys.exit(f"FAIL: {_var} is set; unset it so the URL alone decides where this connects.")
DB_URL = (f"postgresql://{_dsn.get('user', 'postgres')}"
          + (f":{_dsn['password']}" if _dsn.get("password") else "")
          + f"@{_dsn.get('host')}:{_dsn.get('port', '5432')}/{TEST_DB}")

TMP = Path(tempfile.mkdtemp(prefix="life_focus_pg_test_"))
os.environ["DATABASE_URL"] = DB_URL
os.environ.setdefault("JWT_SECRET_KEY", "life-focus-test")
os.environ["UPLOAD_DIR"] = str(TMP / "uploads")
os.environ["WIKI_IMAGES_DIR"] = str(TMP / "uploads" / "wiki-images")
os.environ["EMAIL_KICK"] = "0"

UID, OTHER = 3001, 3002
PREV = "2026-12-05 04:00:00"   # the previous brief, written by the 04:00 cron
failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:300]}"))
    if not cond:
        failures.append(name)


def _admin():
    c = psycopg2.connect(URL)
    c.autocommit = True
    return c


def sql(q, params=None, fetch=True):
    c = psycopg2.connect(DB_URL)
    c.autocommit = True
    try:
        cur = c.cursor()
        cur.execute(q, params or ())
        return cur.fetchall() if fetch else None
    finally:
        c.close()


def _seed() -> None:
    for uid, email in ((UID, "pat@lifefocus.test"), (OTHER, "sam@lifefocus.test")):
        sql("INSERT INTO users (id, email) VALUES (%s, %s)", (uid, email), fetch=False)
    # Before the previous brief: must not be reported.
    sql("INSERT INTO blood_test_reports (user_id, test_date, created_at) "
        "VALUES (%s, '2026-11-20', '2026-11-21 09:00')", (UID,), fetch=False)
    # After it: reported, by created_at, with the report's test date.
    sql("INSERT INTO blood_test_reports (user_id, test_date, created_at) "
        "VALUES (%s, '2026-12-03', '2026-12-05 10:00')", (UID,), fetch=False)
    # Another person's report, after the cutoff: never reported for UID.
    sql("INSERT INTO blood_test_reports (user_id, test_date, created_at) "
        "VALUES (%s, '2026-12-04', '2026-12-05 11:00')", (OTHER,), fetch=False)
    # One of each other kind, after the previous brief.
    sql("INSERT INTO imaging_studies (user_id, study_type, study_date, created_at) "
        "VALUES (%s, 'ct', '2026-12-02', '2026-12-05 12:00')", (UID,), fetch=False)
    sql("INSERT INTO mood_phq9_responses (user_id, response_date, "
        "q1, q2, q3, q4, q5, q6, q7, q8, q9, total_score, created_at) "
        "VALUES (%s, '2026-12-05', 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, '2026-12-05 09:30')", (UID,), fetch=False)
    sql("INSERT INTO manual_workouts (user_id, name, start_time, status) "
        "VALUES (%s, 'Synthetic lift', '2026-12-06 07:00', 'completed')", (UID,), fetch=False)
    sql("INSERT INTO manual_workouts (user_id, name, start_time, status) "
        "VALUES (%s, 'Planned lift', '2026-12-07 07:00', 'planned')", (UID,), fetch=False)
    page = sql("INSERT INTO wiki_pages (user_id, title, is_daily) "
               "VALUES (%s, '2026-12-06', TRUE) RETURNING id", (UID,))[0][0]
    sql("INSERT INTO wiki_blocks (user_id, page_id, content, position) "
        "VALUES (%s, %s, 'Synthetic diary line.', 0)", (UID, page), fetch=False)
    # A weigh-in on the morning of the previous brief's day (the QA case).
    sql("INSERT INTO withings_measurements (user_id, grpid, date, timestamp) "
        "VALUES (%s, 990001, '2026-12-05', '2026-12-05T07:10:00')",
        (UID,), fetch=False)


def main() -> int:
    c = _admin()
    c.cursor().execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    c.cursor().execute(f"CREATE DATABASE {TEST_DB}")
    c.close()
    try:
        from backend import database
        log = io.StringIO()
        with contextlib.redirect_stdout(log):
            database._get_pool()
        bad = [l for l in log.getvalue().splitlines() if "failed" in l.lower()]
        check("schema and migrations bootstrap", not bad, bad)
        for table in ("life_narrative", "life_narrative_history"):
            cols = {r[0] for r in sql("SELECT column_name FROM information_schema.columns "
                                      "WHERE table_name = %s", (table,))}
            check(f"m266 added focus to {table}", "focus" in cols, cols)

        from backend.migrations import m266_narrative_focus as M
        conn = database.get_db_connection()
        try:
            M.migrate(conn)
            check("m266 runs a second time cleanly", True)
        except Exception as e:  # pragma: no cover - the failure is the report
            check("m266 runs a second time cleanly", False, repr(e))
        finally:
            conn.close()

        _seed()
        from backend.services import life_insights as LI

        conn = database.get_db_connection()
        try:
            changes = LI.build_changes_since(conn, UID, PREV)
            check("a lab report added after the brief is reported with its test date",
                  changes.get("lab_reports") == {"count": 1, "dates": ["2026-12-03"]}, changes)
            check("a morning weigh-in on the brief's day is reported",
                  changes.get("weigh_ins", {}).get("dates") == ["2026-12-05"], changes)
            check("imaging is reported by created_at with its study date",
                  changes.get("imaging_studies") == {"count": 1, "dates": ["2026-12-02"]}, changes)
            check("a same-day mood questionnaire after the brief is reported",
                  changes.get("mood_questionnaires") == {"count": 1, "dates": ["2026-12-05"]}, changes)
            check("a completed workout counts and a planned one does not",
                  changes.get("workouts") == {"count": 1, "dates": ["2026-12-06"]}, changes)
            check("a diary day with content is reported",
                  changes.get("diary_days") == {"count": 1, "dates": ["2026-12-06"]}, changes)
            later = LI.build_changes_since(conn, UID, "2026-12-08 04:00:00")
            check("nothing after the latest brief reads as nothing", later == {}, later)
            check("another person's report never counts",
                  LI.build_changes_since(conn, OTHER, "2026-12-06 04:00:00") == {})
            # A probe against a missing column must leave the transaction usable.
            rows = LI._safe_query_rows(conn, "SELECT no_such_column FROM life_narrative WHERE user_id = ?",
                                       [UID], "pg_bad_probe")
            ok = conn.execute("SELECT 1 AS one").fetchone()
            check("a failing optional probe leaves the transaction usable", rows == [] and ok is not None)
            conn.rollback()

            # The focus write through the real INSERT, and read back.
            sql("INSERT INTO life_narrative (user_id, content, generated_at, focus) "
                "VALUES (%s, 'Older brief about sleep.', %s, %s)",
                (UID, PREV, json.dumps({"domains": ["sleep-recovery"], "keys": []})), fetch=False)
            focus = [{"domain": "cardiometabolic", "title": "ApoB fell with fiber"}]
            LI._store_narrative(conn, UID, "New brief about ApoB.", LI.narrative_focus_record(focus))
            conn.commit()
            recent, since = LI._load_recent_focus(conn, UID)
            check("the new brief's focus reads back first",
                  recent and recent[0]["domains"] == ["cardiometabolic"]
                  and recent[0]["keys"] == [LI.life_insight_key("ApoB fell with fiber")], recent)
            check("the replaced brief moved to history with its focus",
                  len(recent) == 2 and recent[1]["domains"] == ["sleep-recovery"]
                  and recent[1]["written"] == PREV[:16]
                  and recent[1]["content"] == "Older brief about sleep.", recent)
            check("since is the new brief's ::text timestamp",
                  isinstance(since, str) and re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}", since)
                  and since[:16] > PREV[:16], since)

            # Without the column, the brief is still stored (the run keeps its findings).
            conn.rollback()  # release the read lock, or the ALTER waits on us
            sql("SET lock_timeout = '10s'; ALTER TABLE life_narrative DROP COLUMN focus", fetch=False)
            LI._store_narrative(conn, UID, "Brief without focus.", LI.narrative_focus_record(focus))
            conn.commit()
            got = sql("SELECT content FROM life_narrative WHERE user_id = %s", (UID,))
            check("a missing focus column falls back to storing the brief",
                  got == [("Brief without focus.",)], got)
            recent2, _ = LI._load_recent_focus(conn, UID)
            check("reading focus without the column degrades to history only",
                  all(isinstance(r["domains"], list) for r in recent2), recent2)
        finally:
            conn.close()
    finally:
        try:
            database.close_pool() if hasattr(database, "close_pool") else None
        except Exception:
            pass
        c = _admin()
        c.cursor().execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
        c.close()
    if failures:
        print(f"{len(failures)} failed")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
