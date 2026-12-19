#!/usr/bin/env python3
"""Tests for unified InBody & DEXA body composition scans (HUD-577, m272).

Run: python3 backend/routers/test_body_comp_scans.py
"""

import contextlib
import io
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path = [ROOT] + [p for p in sys.path if os.path.abspath(p or ".") != _THIS_DIR]
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

from backend.auth.dependencies import User, require_auth  # noqa: E402
from backend.middleware import body_limit, rate_limit  # noqa: E402
from backend.migrations import m272_body_comp_scans as m272  # noqa: E402
from backend.routers import body_comp_scans as R  # noqa: E402
from backend.services import account_data, body_comp_scans as svc, pdf_sandbox  # noqa: E402
from mcp_server import dna_server  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" -> {detail}"))
    if not cond:
        failures.append(name)


def _jpeg_bytes(comment: bytes | None = None) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (80, 100), (180, 190, 200))
    kw = {"comment": comment} if comment else {}
    img.save(buf, format="JPEG", quality=85, **kw)
    return buf.getvalue()


def _make_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE body_comp_scans (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            scan_type TEXT NOT NULL CHECK (scan_type IN ('inbody', 'dexa')),
            scan_date TEXT NOT NULL CHECK (length(scan_date) = 10),
            scan_time TEXT,
            device_model TEXT,
            facility_name TEXT,
            weight_kg REAL,
            body_fat_pct REAL,
            fat_mass_kg REAL,
            lean_mass_kg REAL,
            skeletal_muscle_mass_kg REAL,
            bone_mineral_content_kg REAL,
            total_body_water_kg REAL,
            visceral_fat_level REAL,
            visceral_fat_area_cm2 REAL,
            visceral_fat_mass_g REAL,
            bmr_kcal REAL,
            ecw_tbw_ratio REAL,
            phase_angle_deg REAL,
            inbody_score REAL,
            bmd_total_g_cm2 REAL,
            bmd_t_score REAL,
            bmd_z_score REAL,
            almi_kg_m2 REAL,
            ag_ratio REAL,
            segmental_json TEXT,
            file_path TEXT,
            notes TEXT,
            created_at TEXT DEFAULT '2026-12-18T08:00:00'
        )
        """
    )
    return conn


def test_migration_and_registries():
    check("m272 version is 272", m272.MIGRATION_VERSION == 272)
    stmts = []

    class FakeConn:
        committed = False

        def execute(self, sql, params=None):
            stmts.append(sql)

        def commit(self):
            self.committed = True

    c = FakeConn()
    m272.migrate(c)
    check("m272 starts with lock_timeout", "lock_timeout" in stmts[0])
    check("m272 creates body_comp_scans", any("CREATE TABLE IF NOT EXISTS body_comp_scans" in s for s in stmts))
    check("m272 contains zero percent chars (ConnectionWrapper safe)", all("%" not in s for s in stmts))
    check("m272 committed", c.committed)
    check("body_comp_scans in account_data.BY_USER_ID", "body_comp_scans" in account_data.BY_USER_ID)
    check("body_comp_scans in account_data.FILE_COLUMNS", account_data.FILE_COLUMNS.get("body_comp_scans") == ("file_path",))
    check("body_comp_scans in dna_server._SQL_OWNED_TABLES", "body_comp_scans" in dna_server._SQL_OWNED_TABLES)
    check("extract route rate-limited (IP + user)",
          ("POST", "/api/body-comp-scans/extract") in rate_limit.LIMITS
          and ("POST", "/api/body-comp-scans/extract") in rate_limit.USER_LIMITS)
    check("body limits registered for extract, save, and parameterized routes",
          body_limit.limit_for("/api/body-comp-scans/extract") == 21 * 1024 * 1024
          and body_limit.limit_for("/api/body-comp-scans") == 21 * 1024 * 1024
          and body_limit.limit_for("/api/body-comp-scans/12") == 16 * 1024)
    check("PATCH/DELETE rate-limited via PATTERN_LIMITS and USER_LIMITS",
          rate_limit.limit_for("PATCH", "/api/body-comp-scans/12")[0] is not None
          and rate_limit.limit_for("DELETE", "/api/body-comp-scans/12")[0] is not None
          and ("PATCH", "/api/body-comp-scans/{scan_id}") in rate_limit.USER_LIMITS
          and ("DELETE", "/api/body-comp-scans/{scan_id}") in rate_limit.USER_LIMITS)


def test_validation_and_unit_conversion():
    # InBody sheet in pounds -> canonical kg
    inbody_lb_json = json.dumps({
        "scan_type": "inbody",
        "mass_unit": "lb",
        "scan_date": "2026-12-15",
        "scan_time": "08:30",
        "device_model": "InBody 570",
        "weight_kg": 180.0,
        "body_fat_pct": 14.8,
        "fat_mass_kg": 26.6,
        "lean_mass_kg": 153.4,
        "skeletal_muscle_mass_kg": 88.2,
        "total_body_water_kg": 112.0,
        "visceral_fat_level": 5,
        "bmr_kcal": 1985,
        "ecw_tbw_ratio": 0.376,
        "phase_angle_deg": 6.8,
        "inbody_score": 88,
        "segmental": {
            "left_arm": {"lean_kg": 9.2, "lean_pct_ideal": 114.2, "fat_kg": 1.4, "ecw_tbw": 0.374},
            "trunk": {"lean_kg": 66.0, "lean_pct_ideal": 108.5},
            "invalid_seg": {"lean_kg": 5.0},
        },
    })
    parsed = svc.parse_extraction_reply(inbody_lb_json)
    check("InBody lb->kg converts weight accurately", abs(parsed["weight_kg"] - 81.65) < 0.05, parsed["weight_kg"])
    check("InBody lb->kg converts SMM accurately", abs(parsed["skeletal_muscle_mass_kg"] - 40.01) < 0.05, parsed["skeletal_muscle_mass_kg"])
    check("InBody keeps BF%, BMR, ECW/TBW untouched", parsed["body_fat_pct"] == 14.8 and parsed["bmr_kcal"] == 1985 and parsed["ecw_tbw_ratio"] == 0.376, parsed)
    check("InBody converts segmental masses and drops unknown segments",
          "invalid_seg" not in parsed["segmental"]
          and abs(parsed["segmental"]["left_arm"]["lean_kg"] - 4.17) < 0.05
          and parsed["segmental"]["left_arm"]["lean_pct_ideal"] == 114.2,
          parsed["segmental"])

    # DEXA report with BMC in grams
    dexa_json = json.dumps({
        "scan_type": "dexa",
        "mass_unit": "kg",
        "scan_date": "2026-12-16",
        "device_model": "GE Lunar iDXA",
        "weight_kg": 81.5,
        "body_fat_pct": 15.2,
        "lean_mass_kg": 66.0,
        "bone_mineral_content_kg": 3120,
        "visceral_fat_mass_g": 310,
        "visceral_fat_area_cm2": 62.4,
        "bmd_total_g_cm2": 1.284,
        "bmd_t_score": 1.4,
        "bmd_z_score": 1.1,
        "almi_kg_m2": 8.95,
        "ag_ratio": 0.78,
    })
    dexa = svc.parse_extraction_reply(dexa_json)
    check("DEXA BMC grams converted to kg", dexa["bone_mineral_content_kg"] == 3.12, dexa["bone_mineral_content_kg"])
    check("DEXA bone & VAT metrics preserved",
          dexa["bmd_t_score"] == 1.4 and dexa["visceral_fat_mass_g"] == 310 and dexa["almi_kg_m2"] == 8.95,
          dexa)

    # Rejects NaN/Infinity/out-of-range and unrelated documents
    try:
        svc.parse_extraction_reply('{"scan_type": "inbody", "body_fat_pct": "NaN", "weight_kg": 99999}')
        check("blank/out-of-bounds extraction rejected", False)
    except svc.ScanValidationError:
        check("blank/out-of-bounds extraction rejected", True)

    try:
        svc.clean_scan_payload({"scan_type": "mri", "scan_date": "2026-12-15"}, require_date=True)
        check("invalid scan_type rejected", False)
    except svc.ScanValidationError:
        check("invalid scan_type rejected", True)


def test_routes_extract_crud_and_isolation():
    conn = _make_db()
    with tempfile.TemporaryDirectory() as tmp:
        @contextlib.contextmanager
        def db():
            yield conn

        current_user = {"u": User(email="a@example.com", name="A", picture="", user_id=10)}
        seen_extract = []

        async def fake_render(pdf_bytes, max_pages, all_pages=True):
            return [b"\x89PNG\r\n\x1a\nfake_page_1"]

        async def fake_extract(prompt, images, **kw):
            seen_extract.append((images, kw))
            return json.dumps({
                "scan_type": "inbody",
                "mass_unit": "kg",
                "scan_date": "2026-12-15",
                "device_model": "InBody 770",
                "weight_kg": 81.4,
                "body_fat_pct": 14.5,
                "skeletal_muscle_mass_kg": 40.2,
                "visceral_fat_level": 4,
            })

        app = FastAPI()
        app.include_router(R.router)
        app.dependency_overrides[require_auth] = lambda: current_user["u"]
        client = TestClient(app)

        saved = (R.get_db_context, R.extract_with_images, pdf_sandbox.render, R.UPLOAD_DIR)
        R.get_db_context = db
        R.extract_with_images = fake_extract
        pdf_sandbox.render = fake_render
        R.UPLOAD_DIR = Path(tmp)
        rate_limit._counter._hits.clear()
        try:
            # 1. Extract from PDF -> uses pdf_sandbox.render + MODEL_SONNET, writes 0 rows/files
            r_pdf = client.post(
                "/api/body-comp-scans/extract",
                files={"file": ("inbody.pdf", b"%PDF-1.4\nbody", "application/pdf")},
            )
            check("PDF extract returns 200", r_pdf.status_code == 200, (r_pdf.status_code, r_pdf.text))
            check("PDF extract uses MODEL_SONNET & lab_extract",
                  seen_extract[-1][1]["model"] == R.MODEL_SONNET and seen_extract[-1][1]["feature"] == "lab_extract",
                  seen_extract[-1][1])
            check("extract writes 0 DB rows before confirm",
                  conn.execute("SELECT COUNT(*) FROM body_comp_scans").fetchone()[0] == 0)

            # 2. Extract from JPEG strips EXIF comment before model
            jpg_exif = _jpeg_bytes(comment=b"PRIVATE_CAMERA_EXIF_999")
            r_img = client.post(
                "/api/body-comp-scans/extract",
                files={"file": ("sheet.jpg", jpg_exif, "image/jpeg")},
            )
            check("image extract returns 200", r_img.status_code == 200, r_img.status_code)
            check("image extract strips EXIF comment", b"PRIVATE_CAMERA_EXIF_999" not in seen_extract[-1][0][0][0])

            # 3. Save scan with PDF attached
            payload = r_pdf.json()["extracted"]
            r_save = client.post(
                "/api/body-comp-scans",
                data={"payload": json.dumps(payload)},
                files={"file": ("inbody.pdf", b"%PDF-1.4\nbody", "application/pdf")},
            )
            check("save scan returns 200 with has_file=True",
                  r_save.status_code == 200 and r_save.json()["has_file"] is True and r_save.json()["body_fat_pct"] == 14.5,
                  r_save.text)
            scan_id = r_save.json()["id"]

            # 4. List & file download for owner (attachment + sandbox CSP)
            r_list = client.get("/api/body-comp-scans")
            check("owner lists 1 scan", r_list.status_code == 200 and len(r_list.json()) == 1, r_list.json())
            r_file = client.get(f"/api/body-comp-scans/{scan_id}/file")
            check("owner downloads original PDF as sandboxed attachment",
                  r_file.status_code == 200
                  and r_file.content.startswith(b"%PDF-")
                  and "attachment" in (r_file.headers.get("content-disposition") or "").lower()
                  and "sandbox" in (r_file.headers.get("content-security-policy") or "").lower(),
                  (r_file.status_code, dict(r_file.headers)))

            # Oversized payload rejected with 413
            r_big = client.post(
                "/api/body-comp-scans",
                data={"payload": "{" + (" " * (R.MAX_PAYLOAD_CHARS + 10)) + "}"},
            )
            check("oversized payload rejected with 413", r_big.status_code == 413, r_big.status_code)

            # 5. Patch notes/metrics
            payload["notes"] = "Fasted morning"
            payload["body_fat_pct"] = 14.3
            r_patch = client.patch(f"/api/body-comp-scans/{scan_id}", json=payload)
            check("owner updates scan", r_patch.status_code == 200 and r_patch.json()["body_fat_pct"] == 14.3 and r_patch.json()["notes"] == "Fasted morning", r_patch.text)

            # 6. User B isolation: 0 listed, 404 on file/patch/delete
            current_user["u"] = User(email="b@example.com", name="B", picture="", user_id=20)
            check("user B lists 0 scans", client.get("/api/body-comp-scans").json() == [])
            check("user B gets 404 on file", client.get(f"/api/body-comp-scans/{scan_id}/file").status_code == 404)
            check("user B gets 404 on patch", client.patch(f"/api/body-comp-scans/{scan_id}", json=payload).status_code == 404)
            check("user B gets 404 on delete", client.delete(f"/api/body-comp-scans/{scan_id}").status_code == 404)

            # 7. Owner delete removes row & file
            current_user["u"] = User(email="a@example.com", name="A", picture="", user_id=10)
            r_del = client.delete(f"/api/body-comp-scans/{scan_id}")
            check("owner delete succeeds", r_del.status_code == 200 and r_del.json()["success"] is True)
            check("file removed from disk on delete", list(Path(tmp).rglob("*.pdf")) == [])
            check("list empty after delete", client.get("/api/body-comp-scans").json() == [])
        finally:
            R.get_db_context, R.extract_with_images, pdf_sandbox.render, R.UPLOAD_DIR = saved
            rate_limit._counter._hits.clear()


def _run() -> int:
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(name)
            try:
                fn()
            except Exception as e:
                import traceback
                traceback.print_exc()
                check(f"{name} raised", False, repr(e))
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
