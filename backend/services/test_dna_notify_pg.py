#!/usr/bin/env python3
"""The DNA-finished email on a real Postgres (HUD-302).

test_dna_notify.py proves the rules against a fake that matches SQL by shape.
This runs dna_notify's actual statements against the real schema (every
migration, m221 included): the TIMESTAMP vs TIMESTAMPTZ comparison of a run's
start with the upload's mark, RETURNING claims, savepoints through the
connection wrapper, and two finishers racing for one send.

`DNA_NOTIFY_TEST_DATABASE_URL` names a superuser login on a local throwaway
cluster (scripts/pg-suite.sh provides one). It creates and drops one
database, `hh_dna_notify_test`. Unset under ./scripts/test.sh
(FULLDNA_TEST_SUITE=1) it reports and exits 0; unset anywhere else it fails.
"""

from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

URL = os.environ.get("DNA_NOTIFY_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs DNA_NOTIFY_TEST_DATABASE_URL; run in CI or scripts/pg-suite.sh")
        sys.exit(0)
    print("FAIL: DNA_NOTIFY_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres.")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_dna_notify_test"
_dsn = parse_dsn(URL)
if _dsn.get("host", "") not in ("localhost", "127.0.0.1", "::1") or \
        _dsn.get("hostaddr") not in (None, "127.0.0.1", "::1"):
    sys.exit("FAIL: DNA_NOTIFY_TEST_DATABASE_URL must be a local throwaway cluster.")
for _var in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
    if os.environ.get(_var):
        sys.exit(f"FAIL: {_var} is set; unset it so the URL alone decides where this connects.")
DB_URL = (f"postgresql://{_dsn.get('user', 'postgres')}"
          + (f":{_dsn['password']}" if _dsn.get("password") else "")
          + f"@{_dsn.get('host')}:{_dsn.get('port', '5432')}/{TEST_DB}")

TMP = Path(tempfile.mkdtemp(prefix="dna_notify_pg_test_"))
os.environ["DATABASE_URL"] = DB_URL
os.environ.setdefault("JWT_SECRET_KEY", "dna-notify-test")
os.environ["UPLOAD_DIR"] = str(TMP / "uploads")
os.environ["WIKI_IMAGES_DIR"] = str(TMP / "uploads" / "wiki-images")
os.environ["EMAIL_KICK"] = "0"
os.environ.pop("FRONTEND_URL", None)
os.environ.pop("EMAIL_SITE_URL", None)
os.environ.pop("POSTHOG_ENABLED", None)

UID, OTHER = 2001, 2002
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
    cur = c.cursor()
    cur.execute(q, params)
    out = cur.fetchall() if fetch and cur.description else None
    c.close()
    return out


def add_job(job_id, uid=UID, status="processing"):
    # Each job's raw file lives in this run's own temp directory. The restart
    # sweep deletes it, and a shared path like /tmp/x is whatever else on the
    # machine made it last; when that was a directory the sweep raised and
    # sent no email (HUD-381).
    raw = TMP / f"{job_id}.txt"
    raw.write_text("x")
    sql("INSERT INTO upload_jobs (id, user_id, job_type, status, filename, file_path, created_at) "
        "VALUES (%s, %s, 'array', %s, 'x.txt', %s, now()::text)", (job_id, uid, status, str(raw)), fetch=False)


def set_run(uid, status, error=None):
    """A run that starts now: after any mark already made."""
    sql("INSERT INTO dna_insights_runs (user_id, status, error_message, started_at, updated_at) "
        "VALUES (%s, %s, %s, clock_timestamp(), now()) ON CONFLICT (user_id) DO UPDATE SET "
        "status = EXCLUDED.status, error_message = EXCLUDED.error_message, "
        "started_at = clock_timestamp()", (uid, status, error), fetch=False)


def end_run(uid, status, error=None):
    sql("UPDATE dna_insights_runs SET status = %s, error_message = %s WHERE user_id = %s",
        (status, error, uid), fetch=False)


def complete(job_id):
    sql("UPDATE upload_jobs SET status = 'completed' WHERE id = %s", (job_id,), fetch=False)


def outbox(kind=None):
    rows = sql("SELECT kind, dedupe_key, to_address FROM email_outbox WHERE user_id = %s ORDER BY id", (UID,))
    return [r for r in rows if kind is None or r[0] == kind]


def finish(uid=UID, **kw):
    from backend.database import get_db_context
    from backend.services import dna_notify as N
    with get_db_context() as conn:
        ev = N.evaluate(conn, uid, **kw)
        conn.commit()
    N.after_commit(ev)
    return ev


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
        cols = {r[0] for r in sql("SELECT column_name FROM information_schema.columns "
                                  "WHERE table_name = 'upload_jobs'")}
        check("m221 added the mark columns", {"notify_from", "notify_ready_at", "notify_failed_at",
                                              "notify_closed_at", "notify_failed_stage"} <= cols)
        for uid, email in ((UID, "pat@dnanotify.test"), (OTHER, "sam@dnanotify.test")):
            sql("INSERT INTO users (id, email) VALUES (%s, %s)", (uid, email), fetch=False)

        from backend.services import dna_notify as N
        import backend.services.account_data as A
        alerts: list = []
        A.alert_operators = lambda message, title="x": alerts.append(message)

        # A finished run from the previous genome is not this upload's.
        set_run(UID, "complete")
        add_job("old", status="completed")
        add_job("j1")
        N.watch("j1")
        complete("j1")
        check("an older complete run does not count", finish() == [] and outbox() == [])
        # This upload's insights run: starts after the mark.
        set_run(UID, "generating")
        check("waits while generating", finish() == [] and outbox() == [])
        check("the page line shows while it runs", _pending())
        end_run(UID, "complete")
        ev = finish()
        check("one dna_ready, keyed by upload", len(ev) == 1 and outbox("dna_ready") == [
            ("dna_ready", "dna_ready:j1", "pat@dnanotify.test")], outbox())
        check("asking again sends nothing", finish() == [] and len(outbox()) == 1)
        check("an unmarked old upload was never emailed", sql(
            "SELECT notify_from FROM upload_jobs WHERE id = 'old'")[0][0] is None)

        # Reanalysis after success is silent.
        set_run(UID, "generating")
        end_run(UID, "complete")
        check("a reanalysis sends nothing", finish() == [] and len(outbox()) == 1)

        # Failure, then the re-run to success.
        add_job("j2")
        N.watch("j2")
        complete("j2")
        set_run(UID, "generating")
        end_run(UID, "failed", "no insights survived generation")
        ev = finish()
        check("a failed run sends dna_failed and alerts", len(ev) == 1 and len(outbox("dna_failed")) == 1
              and len(alerts) == 1 and "user 2001" in alerts[0] and "j2" in alerts[0], (outbox(), alerts))
        check("the failed upload has no dna_ready of its own", len(outbox("dna_ready")) == 1)
        check("asking again sends nothing", finish() == [] and len(outbox("dna_failed")) == 1)
        set_run(UID, "generating")
        end_run(UID, "complete")
        check("the re-run to success sends dna_ready", len(finish()) == 1 and len(outbox("dna_ready")) == 2)

        # A cancel sends nothing.
        add_job("j3")
        N.watch("j3")
        complete("j3")
        set_run(UID, "generating")
        end_run(UID, "failed", "Cancelled. The previous insights were kept.")
        check("a cancel sends nothing", finish() == [] and len(outbox()) == 3)

        # Two finishers, one send.
        add_job("j4")
        N.watch("j4")
        complete("j4")
        set_run(UID, "generating")
        end_run(UID, "complete")
        results: list = []
        barrier = threading.Barrier(2)

        def go():
            barrier.wait()
            results.append(len(finish()))
        ts = [threading.Thread(target=go) for _ in range(2)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        check("two racing finishers send one email", len(outbox("dna_ready")) == 3 and sum(results) == 1,
              (results, outbox()))

        # The grace window on a failed upload.
        add_job("j5")
        N.watch("j5")
        complete("j5")
        set_run(UID, "generating")
        end_run(UID, "failed", "boom")
        finish()
        sql("UPDATE upload_jobs SET notify_failed_at = now() - interval '30 days' WHERE id = 'j5'", fetch=False)
        set_run(UID, "generating")
        end_run(UID, "complete")
        check("a re-run a month after the failure sends no success email",
              finish() == [] and len(outbox("dna_ready")) == 3)

        # evaluate inside the caller's transaction leaves the caller's work intact.
        from backend.database import get_db_context
        add_job("j6")
        N.watch("j6")
        complete("j6")
        set_run(UID, "generating")
        with get_db_context() as conn:
            conn.execute("UPDATE dna_insights_runs SET status = 'complete' WHERE user_id = ?", [UID])
            sql_before = conn.execute("SELECT 1").fetchone()
            conn.execute("ALTER TABLE upload_jobs RENAME COLUMN notify_closed_at TO notify_closed_at_x")
            ev = N.evaluate(conn, UID)
            conn.execute("ALTER TABLE upload_jobs RENAME COLUMN notify_closed_at_x TO notify_closed_at")
            conn.commit()
        check("a broken evaluate neither raises nor aborts the caller's transaction",
              ev == [] and sql_before and sql("SELECT status FROM dna_insights_runs WHERE user_id = %s",
                                              (UID,))[0][0] == "complete")
        # A restart mid-import: the sweep fails the job and the failure email follows.
        add_job("j7")
        N.watch("j7")
        before = len(outbox("dna_failed"))
        from backend.routers import upload as U
        U._fail_orphaned_jobs()
        check("a restart that kills an import sends one dna_failed",
              len(outbox("dna_failed")) == before + 1 and outbox("dna_failed")[-1][1] == "dna_failed:j7"
              and "j7" in alerts[-1], outbox("dna_failed"))
        check("and deletes the killed import's raw file", not (TMP / "j7.txt").exists())
        # A raw file that can't be deleted (here, a directory in its place)
        # is an operator alert, and the person still gets their email.
        add_job("j8")
        N.watch("j8")
        (TMP / "j8.txt").unlink()
        (TMP / "j8.txt").mkdir()
        before = len(outbox("dna_failed"))
        n_alerts = len(alerts)
        U._fail_orphaned_jobs()
        check("a raw file that won't delete still sends the dna_failed",
              len(outbox("dna_failed")) == before + 1 and outbox("dna_failed")[-1][1] == "dna_failed:j8",
              outbox("dna_failed"))
        check("and alerts the operators about the file, by job and user id",
              any("j8" in a and "not deleted" in a and "user 2001" in a for a in alerts[n_alerts:]),
              alerts[n_alerts:])
        # The startup sweep after a restart (HUD-305), on the real SQL: a
        # dead run is failed, a live one and a finished one are left alone.
        THIRD = 2003
        sql("INSERT INTO users (id, email) VALUES (%s, %s)", (THIRD, "third@dna-notify-test.example"), fetch=False)
        set_run(UID, "generating")
        set_run(OTHER, "generating")
        set_run(THIRD, "complete")
        sql("UPDATE dna_insights_runs SET heartbeat_at = now() - interval '2 hours', "
            "updated_at = now() - interval '2 hours' WHERE user_id IN (%s, %s)", (UID, THIRD), fetch=False)
        sql("UPDATE dna_insights_runs SET heartbeat_at = clock_timestamp() WHERE user_id = %s", (OTHER,),
            fetch=False)
        from backend.services import dna_insights as DI
        with get_db_context() as conn:
            healed = DI.heal_stale_runs(conn)
        runs = dict((r[0], (r[1], r[2])) for r in sql(
            "SELECT user_id, status, error_message FROM dna_insights_runs WHERE user_id IN (%s, %s, %s)",
            (UID, OTHER, THIRD)))
        check("heal_stale_runs fails only the dead run, with the restart message",
              healed == 1 and runs[UID][0] == "failed" and "stopped without finishing" in (runs[UID][1] or ""),
              (healed, runs))
        check("and leaves a live run and a finished one alone",
              runs[OTHER] == ("generating", None) and runs[THIRD][0] == "complete", runs)
        end_run(OTHER, "complete")
        # People are kept apart.
        check("another person is untouched", finish(OTHER) == [])
    finally:
        c = _admin()
        c.cursor().execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
        c.close()
    print(f"\n{len(failures)} failure(s)" if failures else "\nall ok")
    return 1 if failures else 0


def _pending() -> bool:
    from backend.database import get_db_context
    from backend.services import dna_notify as N
    with get_db_context() as conn:
        return N.email_pending(conn, UID)


if __name__ == "__main__":
    sys.exit(main())
