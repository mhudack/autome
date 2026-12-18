#!/usr/bin/env python3
"""Unit tests for Imports v2 Phase 2 domain handlers, confirm & paired finish (HUD-515)."""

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
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("JWT_SECRET_KEY", "test-handlers")
for _r2_var in ("R2_UPLOADS_BUCKET", "R2_UPLOADS_ACCESS_KEY_ID", "R2_UPLOADS_SECRET_ACCESS_KEY"):
    os.environ.pop(_r2_var, None)

TMP = Path(tempfile.mkdtemp(prefix="hud515-handlers-"))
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
from backend.routers import upload as _U  # noqa: E402, F401
from backend.routers import upload_imaging as UI  # noqa: E402
from backend.routers import upload_workout as UW  # noqa: E402
from backend.services import import_jobs as IJ  # noqa: E402
from backend.workers import import_handlers as H  # noqa: E402
from backend.workers import import_worker as W  # noqa: E402

failures: list[str] = []


def check(name: str, cond: bool, detail: object = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" :: {detail}"))
    if not cond:
        failures.append(name)


def _make_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT, name TEXT)")
    conn.execute("INSERT INTO users (id, email, name) VALUES (1, 'u1@example.com', 'U1'), (2, 'u2@example.com', 'U2')")
    conn.execute("""
        CREATE TABLE strong_workouts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT NOT NULL, start_time TEXT, name TEXT,
            duration_seconds INTEGER, exercise_count INTEGER,
            set_count INTEGER, total_volume REAL, user_id INTEGER
        )
    """)
    conn.execute("""
        CREATE TABLE strong_sets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            workout_id INTEGER, exercise_name TEXT, set_order INTEGER,
            weight_kg REAL, reps INTEGER, rpe REAL, distance_meters REAL,
            duration_seconds INTEGER, notes TEXT, user_id INTEGER
        )
    """)
    conn.execute("""
        CREATE TABLE imaging_studies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER, study_type TEXT, study_date TEXT NOT NULL, body_part TEXT,
            facility_name TEXT, description TEXT, series_count INTEGER,
            instance_count INTEGER, storage_size_bytes INTEGER DEFAULT 0, report_summary TEXT,
            report_findings TEXT, report_impression TEXT,
            storage_path TEXT, pdf_report_path TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE imaging_series (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            study_id INTEGER, series_uid TEXT, series_number INTEGER,
            series_description TEXT, modality TEXT, instance_count INTEGER,
            storage_path TEXT
        )
    """)
    M256.migrate(conn)
    return conn


@contextlib.contextmanager
def _patched_db(conn: sqlite3.Connection):
    @contextlib.contextmanager
    def fake_ctx():
        yield conn

    orig_r, orig_w, orig_h, orig_uw = R.get_db_context, W.get_db_context, H.get_db_context, UW.get_db_context
    R.get_db_context = fake_ctx
    W.get_db_context = fake_ctx
    H.get_db_context = fake_ctx
    UW.get_db_context = fake_ctx
    try:
        yield
    finally:
        R.get_db_context = orig_r
        W.get_db_context = orig_w
        H.get_db_context = orig_h
        UW.get_db_context = orig_uw


def _client_for(uid: int) -> TestClient:
    app = FastAPI()
    app.add_exception_handler(CodedHTTPException, coded_error_response)
    app.include_router(R.router)
    app.dependency_overrides[require_auth] = lambda: User(
        user_id=str(uid), email=f"u{uid}@example.com", name=f"U{uid}", picture=""
    )
    return TestClient(app)


def test_default_handlers_registered():
    saved = dict(W._HANDLERS)
    try:
        W._HANDLERS.clear()
        H.register_default_handlers()
        expected = {"genome_bundle", "vcf", "array", "lab_pdf", "strong_csv", "food_export", "imaging_study", "depth"}
        check("all 8 domain handlers registered", set(W._HANDLERS.keys()) == expected, sorted(W._HANDLERS))
    finally:
        W._HANDLERS.clear()
        W._HANDLERS.update(saved)

    # Guard against Python `-m` double-import split (`__main__` vs `backend.workers.import_worker`).
    import subprocess
    code = "\n".join([
        "import runpy, backend.workers.import_worker as W",
        "def check_main():",
        "    from backend.workers.import_handlers import register_default_handlers",
        "    register_default_handlers()",
        "    assert len(W._HANDLERS) == 8, W._HANDLERS",
        "    print('OK', sorted(W._HANDLERS))",
        "W.main = check_main",
        "runpy.run_module('backend.workers.import_worker', run_name='__main__')",
    ])
    proc = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=15)
    check("python -m backend.workers.import_worker enters canonical module with all 8 handlers",
          proc.returncode == 0 and "OK ['array', 'depth', 'food_export', 'genome_bundle', 'imaging_study', 'lab_pdf', 'strong_csv', 'vcf']" in proc.stdout,
          (proc.returncode, proc.stdout, proc.stderr))


def test_paired_chunked_finish_and_vcf_autodetect():
    conn = _make_db()
    with _patched_db(conn):
        c1 = _client_for(1)
        c2 = _client_for(2)

        # Genome VCF filename auto-selects job_type='vcf'
        rv = c1.post("/api/imports/chunked", json={"domain": "genome", "filename": "me.vcf.gz", "size": 5})
        vsid = rv.json()["session_id"]
        c1.put(f"/api/imports/chunked/{vsid}?offset=0", content=b"12345")
        vfin = c1.post(f"/api/imports/chunked/{vsid}/finish")
        check("VCF filename auto-selects job_type=vcf",
              vfin.status_code == 202 and vfin.json()["job_type"] == "vcf", vfin.text)

        # Paired imaging upload (DICOM zip + report PDF)
        r1 = c1.post("/api/imports/chunked", json={"domain": "imaging", "filename": "mri.zip", "size": 4, "options": {"study_type": "mri"}})
        r2 = c1.post("/api/imports/chunked", json={"domain": "imaging", "filename": "report.pdf", "size": 8})
        s1, s2 = r1.json()["session_id"], r2.json()["session_id"]
        c1.put(f"/api/imports/chunked/{s1}?offset=0", content=b"PK\x03\x04")
        c1.put(f"/api/imports/chunked/{s2}?offset=0", content=b"%PDF-1.4")

        # Same session rejected
        check("same secondary_session_id -> 400",
              c1.post(f"/api/imports/chunked/{s1}/finish", json={"secondary_session_id": s1}).status_code == 400)
        # Cross-user secondary rejected 404
        r_u2 = c2.post("/api/imports/chunked", json={"domain": "imaging", "filename": "other.pdf", "size": 8})
        s_u2 = r_u2.json()["session_id"]
        c2.put(f"/api/imports/chunked/{s_u2}?offset=0", content=b"%PDF-1.4")
        check("cross-user secondary_session_id -> 404",
              c1.post(f"/api/imports/chunked/{s1}/finish", json={"secondary_session_id": s_u2}).status_code == 404)

        # Valid paired finish
        fin = c1.post(f"/api/imports/chunked/{s1}/finish", json={"secondary_session_id": s2})
        check("paired imaging finish -> 202 with secondary_filename",
              fin.status_code == 202
              and fin.json()["filename"] == "mri.zip"
              and fin.json()["secondary_filename"] == "report.pdf",
              fin.text)
        row = conn.execute("SELECT file_path, secondary_file_path FROM import_jobs WHERE id = ?", (fin.json()["id"],)).fetchone()
        check("both paired files persisted on disk",
              Path(row["file_path"]).is_file() and Path(row["secondary_file_path"]).is_file())

        # Non-imaging paired finish rejected 400
        ra1 = c1.post("/api/imports/chunked", json={"domain": "array", "filename": "a.txt", "size": 4}).json()["session_id"]
        ra2 = c1.post("/api/imports/chunked", json={"domain": "array", "filename": "b.txt", "size": 4}).json()["session_id"]
        c1.put(f"/api/imports/chunked/{ra1}?offset=0", content=b"1234")
        c1.put(f"/api/imports/chunked/{ra2}?offset=0", content=b"5678")
        check("non-imaging secondary_session_id rejected 400",
              c1.post(f"/api/imports/chunked/{ra1}/finish", json={"secondary_session_id": ra2}).status_code == 400)

        # Confirm rate limit registered in USER_LIMITS
        from backend.middleware import rate_limit as RL
        check("POST /api/imports/confirm registered in USER_LIMITS",
              ("POST", "/api/imports/confirm") in RL.USER_LIMITS)


def test_strong_csv_handler_and_replace():
    conn = _make_db()
    saved = dict(W._HANDLERS)
    H.register_default_handlers()
    with _patched_db(conn):
        try:
            csv_text = (
                'Workout #;Date;Workout Name;Duration (sec);Exercise Name;Set Order;Weight (kg);Reps;RPE;Distance (meters);Seconds;Notes;Workout Notes\n'
                '1;2026-10-01 08:00:00;Push Day;2700;Bench Press;1;80;8;8;0;0;;\n'
                '1;2026-10-01 08:00:00;Push Day;2700;Bench Press;2;80;8;8.5;0;0;;\n'
            )
            f1 = UPLOAD_ROOT / "strong1.csv"
            f1.write_text(csv_text, encoding="utf-8")
            jid = IJ.create_import_job(conn, user_id=1, domain="workouts", job_type="strong_csv",
                                       filename="strong1.csv", file_path=str(f1))
            conn.commit()
            check("strong_csv worker runs job", W.run_once() is True)
            row = conn.execute("SELECT * FROM import_jobs WHERE id = ?", (jid,)).fetchone()
            ser = IJ.serialize_import_job(row)
            check("strong_csv completed with 1 workout, 2 sets",
                  ser["status"] == "completed"
                  and ser["result_summary"]["workouts_imported"] == 1
                  and ser["result_summary"]["sets_imported"] == 2
                  and not f1.exists(),
                  ser)

            # Second run with replace=True clears and re-imports 1 workout
            f2 = UPLOAD_ROOT / "strong2.csv"
            f2.write_text(csv_text, encoding="utf-8")
            jid2 = IJ.create_import_job(conn, user_id=1, domain="workouts", job_type="strong_csv",
                                        filename="strong2.csv", file_path=str(f2), options={"replace": True})
            conn.commit()
            W.run_once()
            ser2 = IJ.serialize_import_job(conn.execute("SELECT * FROM import_jobs WHERE id = ?", (jid2,)).fetchone())
            check("strong_csv replace=True replaces existing workouts",
                  ser2["status"] == "completed" and ser2["result_summary"]["workouts_imported"] == 1, ser2)
        finally:
            W._HANDLERS.clear()
            W._HANDLERS.update(saved)


def test_food_confirm_endpoint_and_expiry_sweep():
    conn = _make_db()
    with _patched_db(conn):
        c1 = _client_for(1)
        c2 = _client_for(2)

        fp = UPLOAD_ROOT / "mfp.zip"
        fp.write_bytes(b"zip")
        jid = IJ.create_import_job(conn, user_id=1, domain="food", job_type="food_export",
                                   filename="mfp.zip", file_path=str(fp), status="running")
        IJ.mark_job_awaiting_confirmation(
            conn, jid,
            result_summary={"vendor": "myfitnesspal", "days": 3, "file_sha256": "secret-hash"},
            status_line="Review & confirm",
        )
        conn.commit()

        # Serialize strips file_sha256
        g = c1.get(f"/api/imports/{jid}").json()
        check("awaiting_confirmation strips file_sha256 and sets confirm stage running",
              g["status"] == "awaiting_confirmation"
              and "file_sha256" not in (g["result_summary"] or {})
              and g["current_stage"] == "confirm", g)

        # Cross-user confirm refused 404
        check("cross-user confirm -> 404", c2.post(f"/api/imports/{jid}/confirm", json={}).status_code == 404)

        # Confirm re-queues job with choices & energy_unit
        conf = c1.post(f"/api/imports/{jid}/confirm", json={
            "choices": {"2026-10-01": "alongside", "bad-date": "skip"},
            "energy_unit": "kJ",
        })
        check("confirm transitions awaiting_confirmation -> queued",
              conf.status_code == 200 and conf.json()["status"] == "queued", conf.text)
        row = conn.execute("SELECT options_json, checkpoint_json FROM import_jobs WHERE id = ?", (jid,)).fetchone()
        opts = json.loads(row["options_json"])
        ckpt = json.loads(row["checkpoint_json"])
        check("confirm stores validated choices, lowercase energy_unit, and confirmed=True",
              opts.get("choices") == {"2026-10-01": "alongside"}
              and opts.get("energy_unit") == "kj"
              and ckpt.get("confirmed") is True,
              (opts, ckpt))

        # Re-confirming a queued job -> 409
        check("confirm non-awaiting -> 409", c1.post(f"/api/imports/{jid}/confirm", json={}).status_code == 409)

        # Sweep abandoned awaiting_confirmation jobs past retain_until
        ab_file = UPLOAD_ROOT / "abandoned_food.zip"
        ab_file.write_bytes(b"zip")
        ab_id = IJ.create_import_job(conn, user_id=1, domain="food", job_type="food_export",
                                     filename="old.zip", file_path=str(ab_file), status="running")
        IJ.mark_job_awaiting_confirmation(conn, ab_id, result_summary={"days": 1})
        past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        conn.execute("UPDATE import_jobs SET retain_until = ? WHERE id = ?", (past, ab_id))
        conn.commit()
        check("sweep_expired_confirmations cancels abandoned preview & deletes file",
              W.sweep_expired_confirmations() == 1
              and not ab_file.exists()
              and conn.execute("SELECT status FROM import_jobs WHERE id = ?", (ab_id,)).fetchone()["status"] == "canceled")


def test_depth_handler_hides_apoe():
    conn = _make_db()
    saved = dict(W._HANDLERS)
    H.register_default_handlers()
    with _patched_db(conn):
        try:
            df = UPLOAD_ROOT / "d.tsv"
            df.write_text("chr1\t100\t35\n")
            jid = IJ.create_import_job(conn, user_id=1, domain="depth", job_type="depth",
                                       filename="d.tsv", file_path=str(df))
            conn.commit()
            with mock.patch("pipeline.depth.import_depth", return_value={"read": 100, "stored": 50, "source": "d.tsv"}), \
                 mock.patch("pipeline.depth.after_depth_loaded", return_value={"apoe": "e3/e4", "pharmcat": {"ok": True}}):
                W.run_once()
            row = conn.execute("SELECT * FROM import_jobs WHERE id = ?", (jid,)).fetchone()
            ser = IJ.serialize_import_job(row)
            check("depth handler completes without exposing APOE diplotype (HUD-66)",
                  ser["status"] == "completed"
                  and ser["result_summary"]["sites_stored"] == 50
                  and ser["result_summary"]["apoe_recalled"] is True
                  and "apoe" not in ser["result_summary"]
                  and "e3/e4" not in json.dumps(ser),
                  ser)
        finally:
            W._HANDLERS.clear()
            W._HANDLERS.update(saved)


def test_imaging_handler_report_pdf_sandbox():
    conn = _make_db()
    saved = dict(W._HANDLERS)
    H.register_default_handlers()
    with _patched_db(conn):
        try:
            pf = UPLOAD_ROOT / "rad.pdf"
            pf.write_bytes(b"%PDF-1.4\nfake")
            jid = IJ.create_import_job(conn, user_id=1, domain="imaging", job_type="imaging_study",
                                       filename="rad.pdf", file_path=str(pf), options={"study_type": "mri"})
            conn.commit()

            async def fake_parse_img(_b: bytes):
                return {
                    "study_type": "mri",
                    "study_date": None,  # undated PDF must still satisfy study_date NOT NULL
                    "body_part": "Brain",
                    "facility_name": "Test Imaging",
                    "summary": "Normal study",
                    "findings": "No acute abnormality",
                    "impression": "Normal",
                }

            with mock.patch.object(UI, "_parse_imaging_report", side_effect=fake_parse_img):
                W.run_once()
            row = conn.execute("SELECT * FROM import_jobs WHERE id = ?", (jid,)).fetchone()
            ser = IJ.serialize_import_job(row)
            study_row = conn.execute("SELECT study_date, pdf_report_path FROM imaging_studies WHERE user_id = 1").fetchone()
            check("imaging handler parses PDF via sandbox and stores study with absolute path & default date",
                  ser["status"] == "completed"
                  and ser["result_summary"]["study_type"] == "mri"
                  and ser["result_summary"]["has_report"] is True
                  and study_row is not None
                  and bool(study_row["study_date"])
                  and Path(study_row["pdf_report_path"]).is_absolute()
                  and Path(study_row["pdf_report_path"]).is_file(),
                  (ser, dict(study_row) if study_row else None))

            # Zip-slip archive rejected by _safe_extract_zip
            import zipfile
            from pipeline.dicom_parser import _safe_extract_zip
            bad_zip = UPLOAD_ROOT / "evil.zip"
            with zipfile.ZipFile(bad_zip, "w") as zf:
                zf.writestr("../escape.dcm", b"evil")
            out_dir = UPLOAD_ROOT / "evil_out"
            out_dir.mkdir(exist_ok=True)
            rejected = False
            try:
                _safe_extract_zip(bad_zip, out_dir)
            except ValueError:
                rejected = True
            check("DICOM _safe_extract_zip refuses path traversal (zip-slip)", rejected)
        finally:
            W._HANDLERS.clear()
            W._HANDLERS.update(saved)


def test_array_handler_contract_and_hud109_d1():
    conn = _make_db()
    saved = dict(W._HANDLERS)
    H.register_default_handlers()
    from backend.services.imports import contract, genome_array as GA
    with _patched_db(conn):
        try:
            af = UPLOAD_ROOT / "raw_23andme.txt"
            af.write_text("# rsid\tchromosome\tposition\tgenotype\nrs1\t1\t100\tAA\n")
            jid = IJ.create_import_job(conn, user_id=1, domain="array", job_type="array",
                                       filename="raw_23andme.txt", file_path=str(af))
            conn.commit()

            # Simulate real ParseResult where summary.stored (102) includes 2 hidden APOE positions
            # while genome_sources.counts.called (100) excludes them (HUD-109).
            fake_parsed = contract.ParseResult(
                records=[
                    contract.Record(
                        table="genome_sources",
                        key=("array",),
                        values={"kind": "array", "counts": {"called": 100}},
                        source_line=0,
                    ),
                ],
                summary=contract.ImportSummary(
                    parsed=105, stored=102, skipped={}, detected={"vendor": "23andme", "chip": "v5"},
                ),
            )
            fake_loaded = contract.ImportSummary(
                parsed=105, stored=102, skipped={}, detected={"vendor": "23andme", "chip": "v5", "primary": False},
            )
            with mock.patch.object(GA, "sniff", return_value="23andme"), \
                 mock.patch.object(GA, "production_providers", return_value={}), \
                 mock.patch.object(GA, "parse", return_value=fake_parsed), \
                 mock.patch.object(GA, "load", return_value=fake_loaded):
                W.run_once()

            ser = IJ.serialize_import_job(conn.execute("SELECT * FROM import_jobs WHERE id = ?", (jid,)).fetchone())
            check("array handler uses real ImportContext/ParseResult, reports HUD-109 visible count, and D1-deletes raw file",
                  ser["status"] == "completed"
                  and ser["result_summary"]["variants"] == 100
                  and not af.exists(),
                  ser)
        finally:
            W._HANDLERS.clear()
            W._HANDLERS.update(saved)


def test_food_handler_both_phases_contract():
    conn = _make_db()
    saved = dict(W._HANDLERS)
    H.register_default_handlers()
    import importlib
    from backend.services.imports import contract, nutrition as N
    NL = importlib.import_module("backend.services.imports.nutrition.load")
    with _patched_db(conn):
        try:
            ff = UPLOAD_ROOT / "mfp_export.csv"
            ff.write_text("Date,Meal,Calories\n2026-10-01,Lunch,600\n")
            jid = IJ.create_import_job(conn, user_id=1, domain="food", job_type="food_export",
                                       filename="mfp_export.csv", file_path=str(ff))
            conn.commit()

            fake_parsed = contract.ParseResult(
                records=[],
                summary=contract.ImportSummary(
                    parsed=5,
                    stored=5,
                    skipped={"blank": 1},
                    detected={
                        "vendor": "myfitnesspal",
                        "container": "csv",
                        "granularity": ["entry"],
                        "date_from": "2026-10-01",
                        "date_to": "2026-10-01",
                        "days": 1,
                        "energy_unit": "kcal",
                    },
                ),
            )
            fake_loaded = contract.ImportSummary(
                parsed=5,
                stored=5,
                skipped={},
                detected={"vendor": "myfitnesspal", "days_imported": 1, "import_id": 42},
            )
            with mock.patch.object(N, "detect", return_value="myfitnesspal"), \
                 mock.patch.object(N, "parse", return_value=fake_parsed), \
                 mock.patch.object(NL, "conflicts_for", return_value=[]):
                W.run_once()

            ser1 = IJ.serialize_import_job(conn.execute("SELECT * FROM import_jobs WHERE id = ?", (jid,)).fetchone())
            check("food handler phase 1 reaches awaiting_confirmation with granularity_label list",
                  ser1["status"] == "awaiting_confirmation"
                  and ser1["result_summary"]["days"] == 1
                  and ser1["result_summary"]["rows"] == 5
                  and isinstance(ser1["result_summary"]["granularity_label"], list),
                  ser1)

            # Confirm & run phase 2
            job_c, err_c = IJ.confirm_import_job(conn, 1, jid, choices={}, energy_unit="kcal")
            conn.commit()
            check("food confirm re-queues job", err_c is None and job_c["status"] == "queued")

            with mock.patch.object(N, "parse", return_value=fake_parsed), \
                 mock.patch.object(N, "load", return_value=fake_loaded), \
                 mock.patch.object(NL, "production_wall_time", return_value=lambda *_a, **_k: None):
                W.run_once()

            ser2 = IJ.serialize_import_job(conn.execute("SELECT * FROM import_jobs WHERE id = ?", (jid,)).fetchone())
            check("food handler phase 2 completes and deletes temp file",
                  ser2["status"] == "completed"
                  and ser2["result_summary"]["days_imported"] == 1
                  and not ff.exists(),
                  ser2)
        finally:
            W._HANDLERS.clear()
            W._HANDLERS.update(saved)


def test_job_canceled_not_swallowed_by_exception():
    check("JobCanceled inherits from BaseException (not Exception)",
          issubclass(W.JobCanceled, BaseException) and not issubclass(W.JobCanceled, Exception))


def test_background_heartbeat_advances_and_dicom_series_int_only():
    import time as _time
    from pipeline.dicom_parser import _safe_int_tag

    # Crafted DICOM SeriesNumber traversal strings must coerce to None (never path-joined)
    check("DICOM _safe_int_tag refuses path traversal and bools",
          _safe_int_tag("../../evil") is None
          and _safe_int_tag("/tmp/pwn") is None
          and _safe_int_tag(True) is None
          and _safe_int_tag("42") == 42
          and _safe_int_tag(7) == 7)

    # Background heartbeat thread calls IJ.touch_heartbeat and advances heartbeat_at
    conn = _make_db()
    saved = dict(W._HANDLERS)
    orig_hb = os.environ.get("IMPORT_WORKER_HEARTBEAT_S")
    os.environ["IMPORT_WORKER_HEARTBEAT_S"] = "0.05"
    observed: list[str] = []

    def slow_silent_handler(ctx: W.ImportJobContext):
        initial = conn.execute("SELECT heartbeat_at FROM import_jobs WHERE id = ?", (ctx.job_id,)).fetchone()["heartbeat_at"]
        observed.append(str(initial))
        _time.sleep(0.18)
        later = conn.execute("SELECT heartbeat_at FROM import_jobs WHERE id = ?", (ctx.job_id,)).fetchone()["heartbeat_at"]
        observed.append(str(later))
        ctx.complete(status_line="Done", cleanup_files=False)

    W.register_handler("slow_hb_test", slow_silent_handler)
    with _patched_db(conn):
        try:
            jid = IJ.create_import_job(conn, user_id=1, domain="lab", job_type="lab_pdf", filename="a.pdf")
            conn.execute("UPDATE import_jobs SET job_type = 'slow_hb_test' WHERE id = ?", (jid,))
            conn.commit()
            W.run_once()
            check("background heartbeat thread advances heartbeat_at via IJ.touch_heartbeat",
                  len(observed) == 2 and observed[1] > observed[0], observed)
        finally:
            W._HANDLERS.clear()
            W._HANDLERS.update(saved)
            if orig_hb is None:
                os.environ.pop("IMPORT_WORKER_HEARTBEAT_S", None)
            else:
                os.environ["IMPORT_WORKER_HEARTBEAT_S"] = orig_hb


def test_genome_bundle_resume_from_post_load_checkpoint():
    conn = _make_db()
    saved = dict(W._HANDLERS)
    H.register_default_handlers()
    with _patched_db(conn):
        try:
            jid = IJ.create_import_job(conn, user_id=1, domain="genome", job_type="genome_bundle",
                                       filename="me.genome.tar.gz", file_path=None)
            # Simulate a retry after load_variants already committed (original file already deleted!)
            ckpt = {
                "completed_stages": ["verify", "unpack", "callability", "load_variants", "qc", "annotations", "scoring"],
                "load_summary": {"variants": 4200000},
                "archive_sha256": "abc123",
            }
            conn.execute("UPDATE import_jobs SET checkpoint_json = ? WHERE id = ?", (json.dumps(ckpt), jid))
            conn.commit()

            post_called = []

            def fake_post(ctx, *, platform, file_sha256=None, vcf_path=None):
                post_called.append((platform, file_sha256))
                ctx.stage("synthesis", status="completed", detail="Done")
                return {"brief_generated": True}

            with mock.patch.object(H, "_run_post_load_genome_stages", side_effect=fake_post):
                W.run_once()
            ser = IJ.serialize_import_job(conn.execute("SELECT * FROM import_jobs WHERE id = ?", (jid,)).fetchone())
            check("genome_bundle resumes from post-load checkpoint without needing archive file",
                  ser["status"] == "completed"
                  and post_called == [("wgs", "abc123")]
                  and ser["result_summary"]["variants"] == 4200000,
                  (ser, post_called))
        finally:
            W._HANDLERS.clear()
            W._HANDLERS.update(saved)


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
