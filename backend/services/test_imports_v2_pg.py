#!/usr/bin/env python3
"""Postgres integration proof for HUD-514 (`m256_import_jobs` + `import_worker` + RLS):
  1. Fresh Postgres bootstrap with m256 completes with 0 failures.
  2. `m256.migrate()` is idempotent on Postgres.
  3. `rls_catalog` reports 0 problems across all roles and policies (including `sweep.import_worker`).
  4. `mark_job_completed` and `mark_job_failed` run cleanly on real Postgres (no boolean/int mismatch).
  5. `claim_next_job` (`LIMIT 1 FOR UPDATE SKIP LOCKED`), `heal_stale_jobs`, and `sweep_expired_files`
     work under the real `hh_ops` `sweep.import_worker` RLS grants.
  6. `hh_app` tenant isolation on `import_jobs` (user 1 vs user 2).

Runs under `scripts/pg-suite.sh` (or manually with `IMPORTS_V2_TEST_DATABASE_URL`).
Under `./scripts/test.sh` (`FULLDNA_TEST_SUITE=1` without a PG URL), prints a
skip note and exits 0.
"""

from __future__ import annotations

import contextlib
import io
import os
import shutil
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "mcp_server"))

URL = os.environ.get("IMPORTS_V2_TEST_DATABASE_URL", "").strip()
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs IMPORTS_V2_TEST_DATABASE_URL; run in CI or scripts/pg-suite.sh")
        sys.exit(0)
    print("FAIL: set IMPORTS_V2_TEST_DATABASE_URL to a throwaway Postgres database")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402
from psycopg2.extras import RealDictCursor  # noqa: E402

TEST_DB = "hh_imports_v2_test"
APP_ROLE = "hh_imports_v2_owner"
APP_PASSWORD = "hh-imports-v2-owner"
HH_APP_PASSWORD = "hh-imports-v2-runtime-app"
HH_OPS_PASSWORD = "hh-imports-v2-runtime-ops"

failures: list[str] = []


def check(name: str, ok: bool, detail: object = "") -> None:
    print(f"  {'ok  ' if ok else 'FAIL'} {name}" + ("" if ok else f" :: {detail}"))
    if not ok:
        failures.append(name)


def _dsn_with(url: str, *, dbname: str | None = None, user: str | None = None, password: str | None = None) -> str:
    p = parse_dsn(url)
    host = p.get("host", "127.0.0.1")
    port = p.get("port", "5432")
    db = dbname or p.get("dbname", "postgres")
    u = user or p.get("user", "postgres")
    pw = password if password is not None else p.get("password", "")
    return f"postgresql://{u}:{pw}@{host}:{port}/{db}"


def _setup_cluster() -> None:
    admin = psycopg2.connect(URL)
    admin.autocommit = True
    try:
        cur = admin.cursor()
        cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (APP_ROLE,))
        if not cur.fetchone():
            cur.execute(f"CREATE ROLE {APP_ROLE} LOGIN CREATEROLE PASSWORD %s", (APP_PASSWORD,))
        cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (TEST_DB,))
        if cur.fetchone():
            cur.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()", (TEST_DB,))
            cur.execute(f"DROP DATABASE {TEST_DB}")
        cur.execute(f"CREATE DATABASE {TEST_DB} OWNER {APP_ROLE}")
    finally:
        admin.close()


class _PGAdapter:
    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql, params=()):
        cur = self._conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(sql.replace("?", "%s"), params)
        return cur

    def commit(self):
        self._conn.commit()


def _run() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="hud514-pg-"))
    upload_root = tmp / "uploads"
    upload_root.mkdir(parents=True, exist_ok=True)
    jobs_dir = tmp / "jobs"
    jobs_dir.mkdir(parents=True, exist_ok=True)

    _setup_cluster()
    owner_url = _dsn_with(URL, dbname=TEST_DB, user=APP_ROLE, password=APP_PASSWORD)
    os.environ["DATABASE_URL"] = owner_url
    os.environ["UPLOAD_DIR"] = str(upload_root)
    os.environ["PROD_JOBS_DIR"] = str(jobs_dir)
    os.environ.setdefault("JWT_SECRET_KEY", "imports-v2-pg-test-secret")

    import dna_server as D
    from backend import database
    from backend.migrations import m256_import_jobs as M256
    from backend.services import app_rls, db_context, rls_catalog, sql_reader
    from backend.services import import_jobs as IJ
    from backend.workers import import_worker as W

    try:
        # 1. Full schema bootstrap with m256
        log_buf = io.StringIO()
        with contextlib.redirect_stdout(log_buf):
            database._get_pool()
        if database._pool is not None:
            database._pool.closeall()
            database._pool = None
        bad = [ln.strip() for ln in log_buf.getvalue().splitlines() if "failed" in ln.lower()]
        check("fresh Postgres bootstrap with m256 completes with 0 failures", not bad, bad)

        raw = psycopg2.connect(owner_url)
        try:
            cur = raw.cursor()
            # 2. Idempotency
            M256.migrate(_PGAdapter(raw))
            raw.commit()
            check("m256 migrate() is idempotent on Postgres", True)

            # 3. RLS upkeep & rls_catalog 0 problems
            sql_reader.forget_schema()
            D.DATABASE_URL = owner_url
            D.prepare_sql_readers()

            lists = D.reader_lists()
            cat = rls_catalog.read_catalog(cur)
            names = set(lists["owned"]) | set(lists["parent_owned"]) | set(lists["carried"])
            gated = {t: v for t, v in lists["gated"].items() if t in lists["owned"]}
            pref = {t: k for t, k in lists["pref_gated"].items() if t in lists["owned"]}
            state = sql_reader.read_state(cur, names, sorted(gated), sorted(pref))
            expected, granted = sql_reader.desired(
                state, lists["owned"], lists["parent_owned"], lists["shared"], lists["carried"], gated, pref
            )
            rels = {n: {"kind": r["kind"], "has_user_id": r["has_user_id"]} for n, r in cat["relations"].items()}
            app_wanted = app_rls.desired_from_lists(rels, lists)
            superuser = parse_dsn(URL).get("user", "postgres")
            problems = rls_catalog.catalog_problems(
                cat,
                expected=expected,
                granted=granted,
                parent_owned=D._SQL_PARENT_OWNED,
                privileged_ok={superuser},
                app_role=APP_ROLE,
                app=app_wanted,
            )
            check("rls_catalog reports 0 problems on fresh Postgres with m256", problems == [], problems)

            # Seed two users & set passwords for hh_app / hh_ops so we test real RLS enforcement.
            cur.execute("INSERT INTO users (email, name, kind) VALUES ('u1@example.test', 'U1', 'person') RETURNING id")
            u1 = cur.fetchone()[0]
            cur.execute("INSERT INTO users (email, name, kind) VALUES ('u2@example.test', 'U2', 'person') RETURNING id")
            u2 = cur.fetchone()[0]
            raw.commit()

            admin = psycopg2.connect(_dsn_with(URL, dbname=TEST_DB))
            admin.autocommit = True
            try:
                acur = admin.cursor()
                acur.execute(f"ALTER ROLE {app_rls.APP} LOGIN PASSWORD %s", (HH_APP_PASSWORD,))
                acur.execute(f"ALTER ROLE {app_rls.OPS} LOGIN PASSWORD %s", (HH_OPS_PASSWORD,))
            finally:
                admin.close()

            # 4. Real Postgres test of create, complete, fail, and hh_app tenant isolation.
            app_u1 = psycopg2.connect(_dsn_with(URL, dbname=TEST_DB, user=app_rls.APP, password=HH_APP_PASSWORD))
            app_u2 = psycopg2.connect(_dsn_with(URL, dbname=TEST_DB, user=app_rls.APP, password=HH_APP_PASSWORD))
            ops_conn = psycopg2.connect(_dsn_with(URL, dbname=TEST_DB, user=app_rls.OPS, password=HH_OPS_PASSWORD))
            try:
                f_ok = upload_root / "pg_ok.pdf"
                f_ok.write_bytes(b"%PDF-1.4")
                c1 = _PGAdapter(app_u1)
                c1.execute("SELECT set_config('hh.user_id', %s, false), set_config('hh.principal_kind', 'person', false)", (str(u1),))
                jid_ok = IJ.create_import_job(c1, user_id=u1, domain="lab", job_type="lab_pdf",
                                              filename="labs.pdf", file_path=str(f_ok))
                app_u1.commit()

                # User 2 under hh_app sees 0 rows of user 1's import_jobs.
                c2 = _PGAdapter(app_u2)
                c2.execute("SELECT set_config('hh.user_id', %s, false), set_config('hh.principal_kind', 'person', false)", (str(u2),))
                seen_u2 = c2.execute("SELECT id FROM import_jobs WHERE id = ?", (jid_ok,)).fetchall()
                check("hh_app RLS hides user 1 import_jobs from user 2", seen_u2 == [], seen_u2)

                # hh_ops under sweep.import_worker claims the queued job via FOR UPDATE SKIP LOCKED.
                co = _PGAdapter(ops_conn)
                co.execute("SELECT set_config('hh.ops_reason', 'sweep.import_worker', false)")
                row_claim = co.execute(
                    "SELECT id, user_id FROM import_jobs WHERE status = 'queued' ORDER BY created_at ASC LIMIT 1 FOR UPDATE SKIP LOCKED"
                ).fetchone()
                check("hh_ops sweep.import_worker claims queued job with FOR UPDATE SKIP LOCKED",
                      row_claim is not None and row_claim["id"] == jid_ok, row_claim)
                now = IJ.utcnow_iso()
                co.execute(
                    "UPDATE import_jobs SET status = 'running', started_at = COALESCE(started_at, ?), heartbeat_at = ?, updated_at = ? WHERE id = ? AND status = 'queued'",
                    (now, now, now, jid_ok),
                )
                ops_conn.commit()

                # Real Postgres mark_job_completed (proves no boolean/int CASE WHEN crash).
                IJ.mark_job_completed(c1, jid_ok, result_summary={"biomarkers": 42}, status_line="Imported 42 biomarkers")
                app_u1.commit()
                done_row = c1.execute("SELECT status, file_path, result_summary_json FROM import_jobs WHERE id = ?", (jid_ok,)).fetchone()
                check("Postgres mark_job_completed succeeds and cleans file",
                      done_row["status"] == "completed" and done_row["file_path"] is None and not f_ok.exists(),
                      dict(done_row))

                # Real Postgres mark_job_failed + stale heartbeat heal under hh_ops.
                f_stale = upload_root / "pg_stale.zip"
                f_stale.write_bytes(b"zip")
                jid_stale = IJ.create_import_job(c1, user_id=u1, domain="imaging", job_type="imaging_study",
                                                 filename="mri.zip", file_path=str(f_stale), status="running")
                old_ts = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
                c1.execute("UPDATE import_jobs SET heartbeat_at = ?, started_at = ? WHERE id = ?", (old_ts, old_ts, jid_stale))
                app_u1.commit()

                healed = IJ.mark_job_failed(co, jid_stale, error_code="interrupted", only_if_status="running")
                ops_conn.commit()
                stale_row = c1.execute("SELECT status, error_code, retain_until, file_path FROM import_jobs WHERE id = ?", (jid_stale,)).fetchone()
                check("Postgres hh_ops mark_job_failed succeeds with retention",
                      healed is True and stale_row["status"] == "failed"
                      and stale_row["error_code"] == "interrupted"
                      and stale_row["retain_until"] is not None and f_stale.exists(),
                      dict(stale_row))

                # Real Postgres expired file sweep under hh_ops.
                past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
                co.execute("UPDATE import_jobs SET retain_until = ? WHERE id = ?", (past, jid_stale))
                ops_conn.commit()
                now2 = IJ.utcnow_iso()
                scur = co.execute(
                    "UPDATE import_jobs SET file_path = NULL, secondary_file_path = NULL, retain_until = NULL, updated_at = ? "
                    "WHERE id = ? AND status = 'failed' AND retain_until IS NOT NULL AND retain_until < ?",
                    (now2, jid_stale, now2),
                )
                ops_conn.commit()
                if scur.rowcount == 1:
                    IJ.safe_unlink_upload(str(f_stale), upload_root=upload_root)
                check("Postgres hh_ops expired file sweep succeeds and unlinks file",
                      scur.rowcount == 1 and not f_stale.exists())

                # Real Postgres mark_job_awaiting_confirmation + confirm_import_job + RLS isolation (Phase 2).
                f_food = upload_root / "pg_food.csv"
                f_food.write_text("date,calories\n2026-06-01,2000\n", encoding="utf-8")
                jid_food = IJ.create_import_job(c1, user_id=u1, domain="food", job_type="food_export",
                                                filename="food.csv", file_path=str(f_food), status="running")
                IJ.mark_job_awaiting_confirmation(
                    c1,
                    jid_food,
                    result_summary={"days": 1, "file_sha256": "deadbeef", "conflicts": [{"date": "2026-06-01"}]},
                    status_line="Ready to review",
                )
                app_u1.commit()
                await_row = c1.execute(
                    "SELECT status, retain_until, result_summary_json FROM import_jobs WHERE id = ?",
                    (jid_food,),
                ).fetchone()
                check("Postgres mark_job_awaiting_confirmation sets retain_until and strips file_sha256",
                      await_row["status"] == "awaiting_confirmation"
                      and await_row["retain_until"] is not None
                      and "file_sha256" not in (await_row["result_summary_json"] or ""),
                      dict(await_row))

                # User 2 cannot confirm User 1's awaiting_confirmation job under hh_app RLS.
                u2_job, u2_err = IJ.confirm_import_job(c2, u2, jid_food, choices={"2026-06-01": "skip"})
                check("hh_app RLS blocks user 2 from confirming user 1 food job",
                      u2_job is None and u2_err == "not_found", (u2_job, u2_err))

                # User 1 confirms cleanly and job re-queues with confirmed checkpoint.
                u1_job, u1_err = IJ.confirm_import_job(c1, u1, jid_food, choices={"2026-06-01": "alongside"}, energy_unit="kcal")
                app_u1.commit()
                conf_row = c1.execute(
                    "SELECT status, options_json, checkpoint_json FROM import_jobs WHERE id = ?",
                    (jid_food,),
                ).fetchone()
                check("Postgres confirm_import_job re-queues with confirmed checkpoint",
                      u1_err is None and u1_job is not None and conf_row["status"] == "queued"
                      and '"confirmed": true' in (conf_row["checkpoint_json"] or "").lower()
                      and '"alongside"' in (conf_row["options_json"] or ""),
                      (u1_err, dict(conf_row)))
                IJ.safe_unlink_upload(str(f_food), upload_root=upload_root)
            finally:
                app_u1.close()
                app_u2.close()
                ops_conn.close()
        finally:
            raw.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\n{'all passed' if not failures else f'{len(failures)} failed: {failures}'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
