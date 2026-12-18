#!/usr/bin/env python3
"""HUD-514 (Imports v2 Phase 1): unified import_jobs schema, /api/imports API,
shared chunked upload, standalone worker, cancellation, checkpointed retry,
D1 raw-array deletion, account erasure planning, and per-user isolation.

Run directly: `python backend/routers/test_imports_v2.py` (no pytest).
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("JWT_SECRET_KEY", "test")

TMP = Path(tempfile.mkdtemp(prefix="hud514-imports-v2-"))
UPLOAD_ROOT = TMP / "uploads"
UPLOAD_ROOT.mkdir(parents=True, exist_ok=True)
JOBS_DIR = TMP / "run_jobs"
JOBS_DIR.mkdir(parents=True, exist_ok=True)
os.environ["UPLOAD_DIR"] = str(UPLOAD_ROOT)
os.environ["PROD_JOBS_DIR"] = str(JOBS_DIR)

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend.auth.dependencies import User, require_auth  # noqa: E402
from backend.errors import CodedHTTPException, coded_error_response  # noqa: E402
from backend.migrations import m256_import_jobs as M256  # noqa: E402
from backend.routers import imports as R  # noqa: E402
from backend.services import account_data, app_rls, background_work, db_context  # noqa: E402
from backend.services import import_jobs as IJ  # noqa: E402
from backend.workers import import_worker as W  # noqa: E402

failures: list[str] = []


def check(name: str, cond: bool, detail: object = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" :: {detail}"))
    if not cond:
        failures.append(name)


def _make_sqlite_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT)")
    conn.execute("INSERT INTO users (id, email) VALUES (1, 'u1@example.com'), (2, 'u2@example.com')")
    conn.execute("""
        CREATE TABLE upload_jobs (
            id TEXT PRIMARY KEY, user_id INTEGER, job_type TEXT, status TEXT,
            filename TEXT, progress_current INTEGER, progress_total INTEGER,
            error_message TEXT, created_at TEXT, started_at TEXT, completed_at TEXT,
            error_code TEXT, status_line TEXT
        )
    """)
    M256.migrate(conn)
    return conn


@contextlib.contextmanager
def _patched_db(conn: sqlite3.Connection):
    @contextlib.contextmanager
    def fake_ctx():
        yield conn

    orig_r = R.get_db_context
    orig_w = W.get_db_context
    R.get_db_context = fake_ctx
    W.get_db_context = fake_ctx
    try:
        yield
    finally:
        R.get_db_context = orig_r
        W.get_db_context = orig_w


def _client_for(user_id: int) -> TestClient:
    app = FastAPI()
    app.add_exception_handler(CodedHTTPException, coded_error_response)
    app.include_router(R.router)
    app.dependency_overrides[require_auth] = lambda: User(
        user_id=str(user_id), email=f"u{user_id}@example.com", name=f"User {user_id}", picture=""
    )
    return TestClient(app)


def test_migration_and_registries():
    check("m256 version == 256", M256.MIGRATION_VERSION == 256)
    conn = _make_sqlite_db()
    M256.migrate(conn)  # idempotent second run
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(import_jobs)").fetchall()}
    check("import_jobs has required columns",
          {"id", "user_id", "domain", "job_type", "status", "stages_json", "checkpoint_json",
           "cancel_requested", "heartbeat_at", "retain_until", "data_ready_at"} <= cols,
          cols)
    check("import_jobs registered in account_data.BY_USER_ID", "import_jobs" in account_data.BY_USER_ID)
    check("import_jobs file columns registered in account_data.FILE_COLUMNS for erasure",
          account_data.FILE_COLUMNS.get("import_jobs") == ("file_path", "secondary_file_path"))
    check("import_jobs in app_rls.OPS_SPEC", "import_jobs" in app_rls.OPS_SPEC)
    check("sweep.import_worker registered in db_context.CROSS_USER_REASONS",
          "sweep.import_worker" in db_context.CROSS_USER_REASONS)
    check("import_worker marker registered in background_work",
          b"backend.workers.import_worker" in background_work._JOB_MARKERS)


def test_privacy_d1_hud78_and_safe_unlink():
    conn = _make_sqlite_db()
    arr_file = UPLOAD_ROOT / "array_raw.txt"
    arr_file.write_text("rs1\t1\t100\tAA\n")
    arr_id = IJ.create_import_job(conn, user_id=1, domain="array", job_type="array",
                                  filename="23andme.txt", file_path=str(arr_file))
    IJ.mark_job_failed(conn, arr_id, error_code="malformed_input")
    conn.commit()
    arr_row = conn.execute("SELECT * FROM import_jobs WHERE id = ?", (arr_id,)).fetchone()
    check("D1: array failure deletes raw file immediately", not arr_file.exists())
    check("D1: array failure clears file_path & retain_until",
          arr_row["file_path"] is None and arr_row["retain_until"] is None)
    ser = IJ.serialize_import_job(arr_row)
    check("serialize hides sensitive columns",
          all(k not in ser for k in ("file_path", "secondary_file_path", "file_sha256", "checkpoint_json", "options_json")),
          ser.keys())
    check("D1: array failure without post-load checkpoint is not retryable", ser["can_retry"] is False)

    # D1 on completion even if caller passes cleanup_files=False.
    arr2 = UPLOAD_ROOT / "array_raw_2.txt"
    arr2.write_text("rs2\t1\t200\tCC\n")
    arr2_id = IJ.create_import_job(conn, user_id=1, domain="array", job_type="array",
                                   filename="23andme2.txt", file_path=str(arr2), status="running")
    IJ.mark_job_completed(conn, arr2_id, cleanup_files=False)
    conn.commit()
    check("D1: array completion always deletes raw file", not arr2.exists())

    # D1 array WITH post-load checkpoint IS retryable (no raw file needed).
    arr3_id = IJ.create_import_job(conn, user_id=1, domain="array", job_type="array",
                                   filename="23andme3.txt", file_path=None, status="running")
    IJ.update_stage(conn, arr3_id, "load_variants", status="completed")
    IJ.mark_job_failed(conn, arr3_id, error_code="interrupted")
    conn.commit()
    arr3_row = conn.execute("SELECT * FROM import_jobs WHERE id = ?", (arr3_id,)).fetchone()
    check("D1: array failed after load_variants checkpoint IS retryable", IJ.can_retry_row(arr3_row) is True)

    # Strict HUD-78 failure copy: arbitrary status_line on failed row is replaced by closed copy.
    conn.execute("UPDATE import_jobs SET status_line = 'Traceback: /data/secret', error_code = NULL WHERE id = ?", (arr_id,))
    conn.commit()
    scrubbed = IJ.serialize_import_job(conn.execute("SELECT * FROM import_jobs WHERE id = ?", (arr_id,)).fetchone())
    check("HUD-78: failed serialize always uses closed copy",
          scrubbed["error_code"] == "error" and scrubbed["status_line"] == IJ.IMPORT_ERRORS["error"]
          and "secret" not in scrubbed["status_line"], scrubbed)

    # Dual-file can_retry_row requires BOTH recorded files to exist.
    f1 = UPLOAD_ROOT / "dual_1.zip"
    f2 = UPLOAD_ROOT / "dual_2.pdf"
    f1.write_bytes(b"zip")
    f2.write_bytes(b"pdf")
    dual_id = IJ.create_import_job(conn, user_id=1, domain="imaging", job_type="imaging_study",
                                   filename="ct.zip", file_path=str(f1),
                                   secondary_filename="rep.pdf", secondary_file_path=str(f2), status="running")
    IJ.mark_job_failed(conn, dual_id, error_code="error")
    conn.commit()
    check("dual-file job retryable when both files exist",
          IJ.can_retry_row(conn.execute("SELECT * FROM import_jobs WHERE id = ?", (dual_id,)).fetchone()) is True)
    f1.unlink()
    check("dual-file job NOT retryable when primary file is missing",
          IJ.can_retry_row(conn.execute("SELECT * FROM import_jobs WHERE id = ?", (dual_id,)).fetchone()) is False)
    f2.unlink()

    # Path confinement & symlink protection.
    outside = TMP / "outside.txt"
    outside.write_text("do not delete")
    sym = UPLOAD_ROOT / "escape_link"
    sym.symlink_to(outside)
    check("safe_unlink refuses path outside UPLOAD_DIR", IJ.safe_unlink_upload(str(outside)) is False and outside.exists())
    check("safe_unlink refuses symlink inside UPLOAD_DIR", IJ.safe_unlink_upload(str(sym)) is False and outside.exists())
    sym.unlink()

    # Account deletion file plan includes UPLOAD_DIR/imports/<uid-hash>.
    user_imp_dir = UPLOAD_ROOT / "imports" / IJ.user_import_folder_name(1)
    user_imp_dir.mkdir(parents=True, exist_ok=True)
    person = account_data.Person(user_id=1, addresses=["u1@example.com"], other_addresses=set())
    plan = account_data.plan_files(conn, person, cat=account_data.Catalog(tables={}, views=set(), fks=[]))
    check("account_data.plan_files includes user's imports/<uid-hash> staging dir",
          str(user_imp_dir) in plan.dirs, plan.dirs)


def test_chunked_upload_validation_tenancy_and_abort():
    conn = _make_sqlite_db()
    payload = b"hello-genome-chunk-1" + b"hello-genome-chunk-2"
    with _patched_db(conn):
        c1 = _client_for(1)
        c2 = _client_for(2)

        # Validation checks on chunked_start.
        check("bad domain -> 400",
              c1.post("/api/imports/chunked", json={"domain": "bogus", "filename": "a.bin", "size": 10}).status_code == 400)
        check("empty size -> 400",
              c1.post("/api/imports/chunked", json={"domain": "lab", "filename": "a.pdf", "size": 0}).status_code == 400)
        check("domain/job_type mismatch (D1 bypass attempt) -> 400",
              c1.post("/api/imports/chunked", json={
                  "domain": "genome", "job_type": "array", "filename": "23andme.txt", "size": 100,
              }).status_code == 400)
        check("size over domain max -> 413",
              c1.post("/api/imports/chunked", json={
                  "domain": "array", "filename": "23andme.txt", "size": R.MAX_DOMAIN_UPLOAD_BYTES["array"] + 1,
              }).status_code == 413)
        check("oversized options JSON -> 413",
              c1.post("/api/imports/chunked", json={
                  "domain": "lab", "filename": "a.pdf", "size": 100, "options": {"big": "x" * 9000},
              }).status_code == 413)
        check("invalid session_id -> 404",
              c1.put("/api/imports/chunked/not-a-hex-id?offset=0", content=b"abc").status_code == 404)

        # 507 no_room check.
        orig_du = R.shutil.disk_usage
        R.shutil.disk_usage = lambda _p: shutil._ntuple_diskusage(100, 100, 0)
        try:
            r_no_room = c1.post("/api/imports/chunked", json={"domain": "lab", "filename": "a.pdf", "size": 100})
            check("no_room -> 507", r_no_room.status_code == 507 and r_no_room.json().get("code") == "no_room", r_no_room.text)
        finally:
            R.shutil.disk_usage = orig_du

        # Abort (DELETE) cleans up part + meta.
        r_ab = c1.post("/api/imports/chunked", json={"domain": "lab", "filename": "..", "size": 10})
        ab_sid = r_ab.json()["session_id"]
        ab_part, ab_meta = R._session_paths(User(user_id="1", email="u1@example.com", name="U1", picture=""), ab_sid)
        check("dot filename sanitized", json.loads(ab_meta.read_text())["filename"].startswith("upload"))
        r_del = c1.delete(f"/api/imports/chunked/{ab_sid}")
        check("DELETE chunked session removes part + meta",
              r_del.status_code == 200 and not ab_part.exists() and not ab_meta.exists(), r_del.text)

        # Open session for imaging study.
        r = c1.post("/api/imports/chunked", json={
            "domain": "imaging", "filename": "mri-brain.zip", "size": len(payload),
            "options": {"study_type": "mri"},
        })
        check("chunked start 200", r.status_code == 200, r.text)
        sid = r.json()["session_id"]

        # Cross-user PUT refused 404.
        check("cross-user chunk PUT refused 404",
              c2.put(f"/api/imports/chunked/{sid}?offset=0", content=payload[:5]).status_code == 404)

        # Concurrent session lock -> 409 busy.
        R._INFLIGHT_SESSIONS.add(sid)
        try:
            check("concurrent PUT -> 409", c1.put(f"/api/imports/chunked/{sid}?offset=0", content=payload[:5]).status_code == 409)
            check("concurrent finish -> 409", c1.post(f"/api/imports/chunked/{sid}/finish").status_code == 409)
            check("concurrent abort -> 409", c1.delete(f"/api/imports/chunked/{sid}").status_code == 409)
        finally:
            R._INFLIGHT_SESSIONS.discard(sid)

        # Wrong offset returns 409 with server's received offset.
        r_bad_off = c1.put(f"/api/imports/chunked/{sid}?offset=10", content=payload[10:20])
        check("offset mismatch 409 with received=0",
              r_bad_off.status_code == 409 and r_bad_off.json()["detail"]["received"] == 0, r_bad_off.text)

        # Over-declared size in piece -> 400 upload_interrupted & part truncated back to 0.
        r_over = c1.put(f"/api/imports/chunked/{sid}?offset=0", content=payload + b"extra")
        check("over-declared size -> 400", r_over.status_code == 400 and r_over.json().get("code") == "upload_interrupted", r_over.text)

        # Upload piece 1, try premature finish -> 400.
        mid = 20
        r_p1 = c1.put(f"/api/imports/chunked/{sid}?offset=0", content=payload[:mid])
        check("piece 1 ok", r_p1.status_code == 200 and r_p1.json()["received"] == mid, r_p1.text)
        check("incomplete finish -> 400", c1.post(f"/api/imports/chunked/{sid}/finish").status_code == 400)

        # Piece 2 + finish -> 202 queued.
        r_p2 = c1.put(f"/api/imports/chunked/{sid}?offset={mid}", content=payload[mid:])
        check("piece 2 ok", r_p2.status_code == 200 and r_p2.json()["received"] == len(payload), r_p2.text)
        r_fin = c1.post(f"/api/imports/chunked/{sid}/finish")
        check("chunked finish 202 queued",
              r_fin.status_code == 202 and r_fin.json()["status"] == "queued"
              and r_fin.json()["domain"] == "imaging" and len(r_fin.json()["stages"]) == 3,
              r_fin.text)
        job_id = r_fin.json()["id"]

        # Stored file is mode 0600 with exact bytes.
        row = conn.execute("SELECT file_path FROM import_jobs WHERE id = ?", (job_id,)).fetchone()
        fp = Path(row["file_path"])
        check("uploaded file intact & mode 0600",
              fp.read_bytes() == payload and (fp.stat().st_mode & 0o777) == 0o600,
              oct(fp.stat().st_mode))

        # Per-user isolation & non-failed retry refusal.
        check("user 2 GET job 404", c2.get(f"/api/imports/{job_id}").status_code == 404)
        check("user 2 cancel job 404", c2.post(f"/api/imports/{job_id}/cancel").status_code == 404)
        check("user 2 retry job 404", c2.post(f"/api/imports/{job_id}/retry").status_code == 404)
        check("retry queued (non-failed) job -> 409", c1.post(f"/api/imports/{job_id}/retry").status_code == 409)

        # Unified list merges legacy upload_jobs with active import_jobs first (even with small limit).
        conn.execute("""
            INSERT INTO upload_jobs (id, user_id, job_type, status, filename, progress_current, progress_total,
                                     error_message, created_at, completed_at)
            VALUES ('old-1', 1, 'genome', 'completed', 'old.genome.tar.gz', NULL, NULL,
                    'Complete', '2026-09-25T21:00:00', '2026-09-25T21:12:00')
        """)
        conn.commit()
        r_list = c1.get("/api/imports")
        body = r_list.json()
        check("GET /api/imports merges new + legacy, active first",
              r_list.status_code == 200 and body["active_count"] == 1
              and len(body["imports"]) == 2
              and body["imports"][0]["id"] == job_id
              and body["imports"][1]["id"] == "legacy-upload:old-1"
              and body["imports"][1]["progress_current"] == 0,
              body)

        # Cancel a queued job cleans up its file immediately.
        r_can = c1.post(f"/api/imports/{job_id}/cancel")
        check("cancel queued job marks canceled & deletes file",
              r_can.status_code == 200 and r_can.json()["status"] == "canceled" and not fp.exists(),
              r_can.text)


def test_worker_claim_checkpoint_resume_cancel_and_sweeps():
    conn = _make_sqlite_db()
    test_file = UPLOAD_ROOT / "genome_resume.tar.gz"
    test_file.write_bytes(b"fake-bundle-bytes")
    runs: list[tuple[int, set[str], object]] = []

    def flaky_handler(ctx: W.ImportJobContext):
        runs.append((ctx.user_id, set(ctx.completed_stages()), db_context.current()))
        if "verify" not in ctx.completed_stages():
            ctx.stage("verify", status="running", detail="Hashing archive…")
            ctx.stage("verify", status="completed", checkpoint_patch={"sha256": "deadbeef"})
        if "unpack" not in ctx.completed_stages():
            ctx.stage("unpack", status="running", detail="Checking build…")
            if len(runs) == 1:
                raise RuntimeError("secret internal path /data/private/oops")
            ctx.stage("unpack", status="completed", data_ready=True)
        ctx.complete(result_summary={"variants": 1234}, status_line="Imported 1,234 variants")

    saved_handlers = dict(W._HANDLERS)
    W.register_handler("genome_bundle", flaky_handler)
    with _patched_db(conn):
        try:
            c1 = _client_for(1)
            job_id = IJ.create_import_job(
                conn, user_id=1, domain="genome", job_type="genome_bundle",
                filename="me.genome.tar.gz", file_path=str(test_file),
            )
            conn.commit()

            # First run fails on `unpack` — must scrub raw exception and retain temp file for 24h.
            check("worker run_once processes queued job", W.run_once() is True)
            check("handler ran under db_context.as_user(1)",
                  getattr(runs[0][2], "user_id", None) == 1, runs[0][2])
            check("PID file removed from PROD_JOBS_DIR after run", list(JOBS_DIR.glob("*.pid")) == [])
            row1 = conn.execute("SELECT * FROM import_jobs WHERE id = ?", (job_id,)).fetchone()
            ser1 = IJ.serialize_import_job(row1)
            check("first run failed with scrubbed copy, retained file, and verify checkpoint",
                  ser1["status"] == "failed"
                  and ser1["error_code"] == "error"
                  and "secret" not in (ser1["status_line"] or "")
                  and ser1["can_retry"] is True
                  and row1["retain_until"] is not None
                  and test_file.exists(),
                  ser1)

            # Retry via API resumes from checkpoint (`verify` already completed!).
            r_retry = c1.post(f"/api/imports/{job_id}/retry")
            check("retry re-queues failed job", r_retry.status_code == 200 and r_retry.json()["status"] == "queued", r_retry.text)
            check("worker run_once completes resumed job", W.run_once() is True)
            check("second run saw verify already completed",
                  [(u, s) for u, s, _ in runs] == [(1, set()), (1, {"verify"})], runs)
            row2 = conn.execute("SELECT * FROM import_jobs WHERE id = ?", (job_id,)).fetchone()
            ser2 = IJ.serialize_import_job(row2)
            check("completed job sets data_ready_at, result_summary, and cleans up file",
                  ser2["status"] == "completed"
                  and ser2["data_ready_at"] is not None
                  and ser2["result_summary"] == {"variants": 1234}
                  and not test_file.exists(),
                  ser2)

            # Canceling an already-completed job leaves it completed (no status_line clobber).
            r_late_can = c1.post(f"/api/imports/{job_id}/cancel")
            check("late cancel does not overwrite completed job",
                  r_late_can.status_code == 200 and r_late_can.json()["status"] == "completed"
                  and r_late_can.json()["status_line"] == "Imported 1,234 variants", r_late_can.text)

            # Unregistered handler -> handler_unavailable.
            unreg_id = IJ.create_import_job(conn, user_id=1, domain="workouts", job_type="strong_csv",
                                            filename="strong.csv")
            conn.commit()
            W.run_once()
            urow = conn.execute("SELECT status, error_code FROM import_jobs WHERE id = ?", (unreg_id,)).fetchone()
            check("unregistered handler -> failed/handler_unavailable",
                  urow["status"] == "failed" and urow["error_code"] == "handler_unavailable", dict(urow))

            # awaiting_confirmation + ImportHandlerError + implicit completion + API cancel on running.
            W.register_handler("food_export", lambda ctx: ctx.await_confirmation(result_summary={"days": 5}))
            fid = IJ.create_import_job(conn, user_id=1, domain="food", job_type="food_export", filename="mfp.zip")
            conn.commit()
            W.run_once()
            frow = conn.execute("SELECT * FROM import_jobs WHERE id = ?", (fid,)).fetchone()
            check("await_confirmation pauses job with preview",
                  frow["status"] == "awaiting_confirmation"
                  and IJ.serialize_import_job(frow)["result_summary"] == {"days": 5}, dict(frow))
            check("cancel awaiting_confirmation marks canceled",
                  c1.post(f"/api/imports/{fid}/cancel").json()["status"] == "canceled")

            W.register_handler("depth", lambda ctx: (_ for _ in ()).throw(W.ImportHandlerError("malformed_input")))
            did = IJ.create_import_job(conn, user_id=1, domain="depth", job_type="depth", filename="d.tsv")
            conn.commit()
            W.run_once()
            drow = conn.execute("SELECT status, error_code, status_line FROM import_jobs WHERE id = ?", (did,)).fetchone()
            check("ImportHandlerError maps to closed HUD-78 copy",
                  drow["status"] == "failed" and drow["error_code"] == "malformed_input"
                  and drow["status_line"] == IJ.IMPORT_ERRORS["malformed_input"], dict(drow))

            # Cooperative cancel via HTTP POST /cancel while running.
            cancel_file = UPLOAD_ROOT / "cancel_me.pdf"
            cancel_file.write_bytes(b"%PDF-1.4")

            def cancel_handler(ctx: W.ImportJobContext):
                ctx.stage("extract", status="running")
                resp = c1.post(f"/api/imports/{ctx.job_id}/cancel")
                assert resp.status_code == 200 and resp.json()["cancel_requested"] is True
                ctx.stage("parse", status="running")  # should raise JobCanceled

            W.register_handler("lab_pdf", cancel_handler)
            cid = IJ.create_import_job(conn, user_id=1, domain="lab", job_type="lab_pdf",
                                       filename="labs.pdf", file_path=str(cancel_file))
            conn.commit()
            W.run_once()
            crow = conn.execute("SELECT * FROM import_jobs WHERE id = ?", (cid,)).fetchone()
            check("HTTP cancel while running marks canceled and deletes file",
                  crow["status"] == "canceled" and not cancel_file.exists(), dict(crow))

            # Stale heartbeat healing & expired retained file sweep.
            stale_file = UPLOAD_ROOT / "stale.zip"
            stale_file.write_bytes(b"zip")
            old_ts = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
            sid = IJ.create_import_job(conn, user_id=1, domain="imaging", job_type="imaging_study",
                                       filename="ct.zip", file_path=str(stale_file), status="running")
            conn.execute("UPDATE import_jobs SET heartbeat_at = ?, started_at = ? WHERE id = ?", (old_ts, old_ts, sid))
            conn.commit()
            check("heal_stale_jobs marks stale running job interrupted", W.heal_stale_jobs(stale_minutes=15) == 1)
            srow = conn.execute("SELECT * FROM import_jobs WHERE id = ?", (sid,)).fetchone()
            check("healed job is failed/interrupted and retains file",
                  srow["status"] == "failed" and srow["error_code"] == "interrupted" and stale_file.exists(),
                  dict(srow))

            # Expire retain_until and verify sweep deletes file.
            past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
            conn.execute("UPDATE import_jobs SET retain_until = ? WHERE id = ?", (past, sid))
            conn.commit()
            check("sweep_expired_files removes expired failed archive", W.sweep_expired_files() == 1 and not stale_file.exists())
            r_exp = c1.post(f"/api/imports/{sid}/retry")
            check("retry after file expired returns 410 file_expired",
                  r_exp.status_code == 410 and r_exp.json().get("code") == "file_expired", r_exp.text)

            # Global abandoned chunk session sweep across users (including corrupt meta & orphan part).
            u2_dir = UPLOAD_ROOT / "imports" / IJ.user_import_folder_name(2)
            u2_dir.mkdir(parents=True, exist_ok=True)
            old_meta = u2_dir / "chunk_11111111111111111111111111111111.meta.json"
            old_part = u2_dir / "chunk_11111111111111111111111111111111.part"
            old_part.write_bytes(b"abandoned")
            old_meta.write_text(json.dumps({"created_at": (datetime.now(timezone.utc) - timedelta(hours=10)).isoformat()}))
            orphan_part = u2_dir / "chunk_22222222222222222222222222222222.part"
            orphan_part.write_bytes(b"orphan")
            old_epoch = (datetime.now(timezone.utc) - timedelta(hours=10)).timestamp()
            os.utime(orphan_part, (old_epoch, old_epoch))
            swept_chunks = W.sweep_stale_chunk_sessions(upload_root=UPLOAD_ROOT)
            check("sweep_stale_chunk_sessions cleans abandoned + orphan chunks across users",
                  swept_chunks == 2 and not old_part.exists() and not old_meta.exists() and not orphan_part.exists(),
                  swept_chunks)
        finally:
            W._HANDLERS.clear()
            W._HANDLERS.update(saved_handlers)


def _run() -> int:
    tests = [v for k, v in globals().items() if k.startswith("test_") and callable(v)]
    try:
        for t in tests:
            print(t.__name__)
            try:
                t()
            except Exception as exc:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                failures.append(f"{t.__name__}: {type(exc).__name__}: {exc}")
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{'all passed' if not failures else f'{len(failures)} failed: {failures}'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
