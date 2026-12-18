#!/usr/bin/env python3
"""The doctor summary (HUD-40): one person's rows only, to their own app
session only, APOE as they chose, PharmCAT shown by the Pharmacogenomics
page's rules, facts without advice, and an honest empty page.

Runs the real service and the real routers on an in-memory SQLite database
behind the app's connection shape, through FastAPI's TestClient.

    .venv/bin/python backend/services/test_doctor_summary.py
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import sys
import traceback
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("JWT_SECRET_KEY", "test-secret")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend.auth.dependencies import require_auth  # noqa: E402
from backend.routers import account as ACCOUNT  # noqa: E402
from backend.routers import summary as R  # noqa: E402
from backend.services import doctor_summary as S  # noqa: E402

ME, YOU, EMPTY, CHIP = 7, 8, 9, 10
TODAY = date(2026, 10, 11)

SCHEMA = """
CREATE TABLE biomarker_registry (canonical_id TEXT PRIMARY KEY, display_name TEXT,
    loinc_code TEXT, canonical_unit TEXT, category TEXT);
CREATE TABLE biomarker_aliases (raw_name TEXT PRIMARY KEY, canonical_id TEXT, match_type TEXT, notes TEXT);
CREATE TABLE user_preferences (user_id INTEGER, key TEXT, value TEXT);
CREATE TABLE user_addresses (id INTEGER PRIMARY KEY, user_id INTEGER, address TEXT, postcode TEXT, timezone TEXT, is_primary BOOLEAN);
CREATE TABLE user_profile (user_id INTEGER, date_of_birth TEXT);
CREATE TABLE mcp_tokens (id TEXT PRIMARY KEY, user_id INTEGER, native_app BOOLEAN, revoked_at TEXT);
CREATE TABLE blood_test_reports (id INTEGER PRIMARY KEY, user_id INTEGER, test_date TEXT, lab_name TEXT);
CREATE TABLE blood_test_results (id INTEGER PRIMARY KEY, report_id INTEGER, biomarker_name TEXT,
    biomarker_category TEXT, value REAL, unit TEXT, reference_low REAL, reference_high REAL,
    range_low REAL, range_high REAL, range_text TEXT,
    flag TEXT, flag_critical BOOLEAN, canonical_id TEXT, unresolved TEXT, value_comparator TEXT,
    range_comparator TEXT, value_text TEXT);
CREATE TABLE health_notes (id INTEGER PRIMARY KEY, user_id INTEGER, note_type TEXT, title TEXT,
    content TEXT, date TEXT);
CREATE TABLE health_questionnaire (user_id INTEGER, question_key TEXT, answer TEXT, details TEXT);
CREATE TABLE supplement_definitions (id INTEGER PRIMARY KEY, user_id INTEGER, name TEXT, position INTEGER,
    created_at TEXT, archived_at TEXT);
CREATE TABLE supplement_periods (id INTEGER PRIMARY KEY, definition_id INTEGER, brand TEXT,
    morning_dose TEXT, evening_dose TEXT, start_date TEXT, end_date TEXT);
CREATE TABLE pharmcat_diplotypes (id INTEGER PRIMARY KEY, user_id INTEGER, gene TEXT, diplotype TEXT,
    phenotype TEXT, status TEXT, n_positions_missing INTEGER, missing_depth_ok BOOLEAN, generated_at TEXT,
    tool_version TEXT, assay TEXT, positions_assayed INTEGER, positions_total INTEGER, coverage_note TEXT,
    variants_detected TEXT);
CREATE TABLE pharmcat_recommendations (id INTEGER PRIMARY KEY, user_id INTEGER, drug TEXT, source TEXT,
    genes TEXT, classification TEXT, recommendation TEXT);
CREATE TABLE withings_blood_pressure (id INTEGER PRIMARY KEY, user_id INTEGER, date TEXT,
    timestamp TEXT, systolic INTEGER, diastolic INTEGER, heart_rate INTEGER);
CREATE TABLE imaging_studies (id INTEGER PRIMARY KEY, user_id INTEGER, study_type TEXT,
    study_date TEXT, body_part TEXT, facility_name TEXT, description TEXT,
    report_summary TEXT, report_impression TEXT);
CREATE TABLE prior_phenotype_status (user_id INTEGER, entry_key TEXT, prior_label TEXT,
    prior_type TEXT, prior_value TEXT, prior_percentile REAL, prior_tier TEXT,
    prior_available BOOLEAN, observed TEXT, latest_observed TEXT, trend TEXT,
    status TEXT, rule TEXT, framing TEXT, map_version TEXT, evaluated_at TEXT,
    apoe_excluded BOOLEAN DEFAULT 0);
"""

SEED = """
INSERT INTO user_profile VALUES (7, '1982-03-01'), (8, '1990-01-01');
INSERT INTO mcp_tokens VALUES ('900001', 7, 1, NULL), ('900002', 7, 0, NULL);
INSERT INTO blood_test_reports VALUES
    (1, 7, '2026-02-10', 'Lab A'), (2, 7, '2026-08-14', 'Lab A'), (3, 8, '2026-09-01', 'Lab B');
INSERT INTO blood_test_results (id, report_id, biomarker_name, biomarker_category, value, unit,
    reference_low, reference_high, flag, flag_critical, value_comparator) VALUES
    (10, 1, 'Ferritin', 'Iron', 40, 'ug/L', 30, 400, NULL, 0, NULL),
    (11, 2, 'Ferritin', 'Iron', 22, 'ug/L', 30, 400, 'L', 0, NULL),
    (12, 2, 'Potassium', 'Electrolytes', 6.6, 'mmol/L', 3.5, 5.3, 'H', 1, NULL),
    (13, 1, 'Glucose', 'Metabolic', 6.4, 'mmol/L', 3.9, 5.6, 'H', 0, NULL),
    (14, 2, 'Glucose', 'Metabolic', 5.1, 'mmol/L', 3.9, 5.6, NULL, 0, NULL),
    (15, 2, 'ApoE4 index', 'Lipids', 1.2, 'ratio', NULL, 1.0, 'H', 0, NULL),
    (16, 2, 'CRP', 'Inflammation', 0.3, 'mg/L', NULL, 5, 'A', 0, '<'),
    (17, 2, 'HBsAg', 'Serology', NULL, NULL, NULL, NULL, 'A', 0, NULL),
    (18, 1, 'Sodium', 'Electrolytes', 120, 'mmol/L', 135, 145, 'L', 1, NULL),
    (30, 3, 'Ferritin', 'Iron', 900, 'ug/L', 30, 400, 'H', 0, NULL),
    (31, 3, 'Sodium', 'Electrolytes', 150, 'mmol/L', 135, 145, 'H', 0, NULL);
UPDATE blood_test_results SET value_text = 'Reactive' WHERE id = 17;
INSERT INTO health_notes VALUES
    (1, 7, 'medication', 'Atorvastatin 20 mg', 'Once daily, evening', '2026-07-01'),
    (4, 7, 'medication', 'Warfarin 5 mg', NULL, '2026-06-01'),
    (5, 7, 'medication', 'Clopidogrel 75 mg', NULL, '2026-05-01'),
    (2, 7, 'allergy', 'Penicillin', 'Rash', '2001-01-01'),
    (3, 8, 'medication', 'Metformin', 'YOURS', '2026-01-01');
INSERT INTO health_questionnaire VALUES (7, 'medications', 'yes', 'Atorvastatin'),
                                        (8, 'medications', 'yes', 'Metformin');
INSERT INTO supplement_definitions VALUES
    (1, 7, 'Vitamin D3', 0, '2026-01-01', NULL),
    (2, 7, 'Creatine', 1, '2026-01-01', NULL),
    (3, 7, 'Fish oil', 2, '2026-01-01', '2026-05-01'),
    (4, 8, 'Iron', 0, '2026-01-01', NULL);
INSERT INTO supplement_periods VALUES
    (1, 1, 'Brand', '2000 IU', NULL, '2026-01-01', NULL),
    (2, 2, NULL, '5 g', NULL, '2025-01-01', '2025-06-01'),
    (3, 3, NULL, '1 g', NULL, '2026-01-01', NULL),
    (4, 4, NULL, '65 mg', NULL, '2026-01-01', NULL);
INSERT INTO pharmcat_diplotypes (id, user_id, gene, diplotype, phenotype, status, n_positions_missing,
    missing_depth_ok, generated_at, tool_version, assay, positions_assayed, positions_total, coverage_note,
    variants_detected) VALUES
    (1, 7, 'SLCO1B1', '*1/*15', 'Decreased Function', 'called', 2, 0, '2026-09-26', 'pharmcat-3.4.0', NULL, NULL, NULL, NULL, NULL),
    (2, 7, 'CYP2C19', '*1/*1', 'Normal Metabolizer', 'called', 0, NULL, '2026-09-26', 'pharmcat-3.4.0', NULL, NULL, NULL, NULL, NULL),
    (3, 7, 'CYP2D6', NULL, NULL, 'not_callable', 0, NULL, '2026-09-26', 'pharmcat-3.4.0', NULL, NULL, NULL, NULL, NULL),
    (4, 7, 'APOE', 'e3/e4', 'Increased', 'called', 0, NULL, '2026-09-26', 'pharmcat-3.4.0', NULL, NULL, NULL, NULL, NULL),
    (5, 8, 'CYP2C9', '*3/*3', 'Poor Metabolizer', 'called', 0, NULL, '2026-09-26', 'pharmcat-3.4.0', NULL, NULL, NULL, NULL, NULL),
    (6, 7, 'CYP2C9', '*1/*1', 'Normal Metabolizer', 'called', 0, NULL, '2026-09-26', 'pharmcat-3.4.0', NULL, NULL, NULL, NULL, NULL),
    (7, 7, 'VKORC1', 'rs9923231 reference (C)/rs9923231 variant (T)', NULL, 'called', 0, NULL, '2026-09-26', 'pharmcat-3.4.0', NULL, NULL, NULL, NULL, NULL),
    (8, 7, 'UGT1A1', NULL, NULL, 'not_determined', 0, NULL, '2026-09-26', 'pharmcat-3.4.0', NULL, NULL, NULL, NULL,
        '[{"rsid": "rs4148323", "genotype": "0/1"}]'),
    (20, 10, 'RYR1', 'c.1840C>T/Reference', 'Malignant Hyperthermia Susceptibility', 'called', 0, NULL, '2026-09-26', 'pharmcat-3.4.0',
        'array', 3, 9, 'Rare variants not tested on this chip', NULL),
    (21, 10, 'CYP2C19', '*1/*1', 'Normal Metabolizer', 'called', 0, NULL, '2026-09-26', 'pharmcat-3.4.0',
        'array', 9, 9, NULL, NULL);
INSERT INTO pharmcat_recommendations (id, user_id, drug, source, genes, classification) VALUES
    (1, 7, 'atorvastatin', 'CPIC', 'SLCO1B1', 'Moderate'),
    (2, 7, 'clopidogrel', 'CPIC', 'CYP2C19', 'Strong'),
    (3, 7, 'simvastatin', 'DPWG', 'SLCO1B1', 'No recommendation'),
    (4, 7, 'donepezil', 'CPIC', 'APOE', 'Strong'),
    (6, 7, 'warfarin', 'CPIC', 'CYP2C9,VKORC1', 'Strong'),
    (5, 8, 'warfarin', 'CPIC', 'CYP2C9', 'Strong'),
    (20, 10, 'desflurane', 'CPIC', 'RYR1', 'Strong');
INSERT INTO health_notes VALUES (20, 10, 'medication', 'Desflurane', 'anesthesia 2025', '2025-01-01');
INSERT INTO withings_blood_pressure VALUES
    (1, 7, '2026-10-08', '2026-10-08T08:00:00Z', 136, 86, 62),
    (2, 7, '2026-10-08', '2026-10-08T08:02:00Z', 120, 76, 58),
    (3, 7, '2026-10-08', '2026-10-08T08:04:00Z', 118, 74, 56),
    (4, 7, '2026-10-01', '2026-10-01T08:00:00Z', 124, 78, 60),
    (5, 8, '2026-10-09', '2026-10-09T09:00:00Z', 165, 102, 74);
INSERT INTO imaging_studies VALUES
    (1, 7, 'ct', '2026-06-12', 'Coronary', 'Heart Clinic', 'CT Calcium Score', 'Summary', 'Agatston score 0; no calcified plaque.'),
    (2, 7, 'mri', '2026-04-03', 'Brain', 'Imaging Lab', 'APOE study follow-up', 'APOE brain scan', 'No acute intracranial abnormality.'),
    (3, 8, 'mri', '2026-07-01', 'Knee', 'Other Clinic', 'Knee MRI', 'Summary', 'YOUR_IMAGING_IMPRESSION');
INSERT INTO prior_phenotype_status VALUES
    (7, 'ldl_prs', 'LDL cholesterol', 'prs', '{"prs": {"percentile": 94}}', 94.0, 'T1', 1, '{}',
     '{"LDL-C": {"value": 2.4, "unit": "mmol/L", "date": "2026-08-14"}}', 'stable', 'discordant-high',
     'prior high', 'framing', '2026-11-25', '2026-10-01', 0),
    (7, 'hfe', 'HFE (iron storage)', 'variants', '{"sites": [{"rsid": "rs1800562", "name": "HFE C282Y", "genotype": "0/1", "copies": 1}]}',
     NULL, 'T1', 1, '{}',
     '{"ferritin": {"value": 22, "unit": "ug/L", "date": "2026-08-14"}}', 'stable', 'concordant',
     'concordant', 'framing', '2026-11-25', '2026-10-01', 0),
    (7, 'apoe_alzheimer', 'APOE Alzheimer', 'variants', '{"sites": [{"rsid": "rs429358", "name": "APOE e4", "copies": 1}]}',
     NULL, 'T1', 1, '{}',
     '{"memory": {"value": 1, "unit": "", "date": "2026-08-14"}}', 'stable', 'concordant',
     'concordant', 'framing', '2026-11-25', '2026-10-01', 0),
    (8, 't2d_prs', 'Type 2 diabetes', 'prs', '{"prs": {"percentile": 98}}', 98.0, 'T1', 1, '{}',
     '{"HbA1c": {"value": 6.8, "unit": "%", "date": "2026-09-01"}}', 'up', 'concordant',
     'concordant', 'framing', '2026-11-25', '2026-10-01', 0);
"""


def _dict_row(cursor, row):
    return {d[0]: v for d, v in zip(cursor.description, row)}


class Shim:
    """sqlite3 behind the app's connection shape, recording every statement."""

    def __init__(self, conn):
        self.c = conn
        self.log: list[tuple[str, tuple]] = []

    def execute(self, sql, params=()):
        self.log.append((sql, tuple(params or ())))
        return self.c.execute(sql.replace("%s", "?"), tuple(params or ()))

    def commit(self):
        self.c.commit()

    def rollback(self):
        self.c.rollback()


def _db(seed=True) -> Shim:
    # BOOLEAN columns come back as bool, as from Postgres (_app_bearer
    # checks `native_app is True`).
    sqlite3.register_converter("BOOLEAN", lambda b: b not in (b"0", b""))
    c = sqlite3.connect(":memory:", check_same_thread=False, detect_types=sqlite3.PARSE_DECLTYPES)
    c.row_factory = _dict_row
    c.executescript(SCHEMA)
    if seed:
        c.executescript(SEED)
    return Shim(c)


def _set_pref(db: Shim, uid, value):
    db.c.execute("DELETE FROM user_preferences WHERE user_id = ?", (uid,))
    if value is not None:
        db.c.execute("INSERT INTO user_preferences VALUES (?, 'genome.apoe_disclosure', ?)",
                     (uid, json.dumps(value)))


class U:
    def __init__(self, uid):
        self.user_id = uid
        self.email = f"u{uid}@example.test"
        self.login_email = self.email
        self.name = "Test"


@contextlib.contextmanager
def _client(db: Shim, uid, owner=True):
    """The summary router as `uid`. With owner=False the real
    require_account_owner runs against the request's credentials."""
    saved = (R.get_db_context, R.today_for, ACCOUNT.get_db_context)
    ctx = contextlib.contextmanager(lambda: (yield db))
    R.get_db_context = ctx
    ACCOUNT.get_db_context = ctx
    R.today_for = lambda _c, _u: TODAY
    app = FastAPI()
    app.include_router(R.router)
    app.dependency_overrides[require_auth] = lambda: U(uid)
    if owner:
        app.dependency_overrides[ACCOUNT.require_account_owner] = lambda: U(uid)
    try:
        yield TestClient(app)
    finally:
        R.get_db_context, R.today_for, ACCOUNT.get_db_context = saved


# ── Scoping and who may ask ─────────────────────────────────────────────────

def test_the_endpoint_returns_only_the_callers_rows():
    db = _db()
    with _client(db, ME) as c:
        mine = c.get("/api/summary/doctor").json()
    with _client(db, YOU) as c:
        yours = c.get("/api/summary/doctor").json()
    text_mine, text_yours = json.dumps(mine), json.dumps(yours)
    for leak in ("Metformin", "*3/*3", "65 mg", "Lab B", "1990-01-01", "YOURS", "900.0", "165", "YOUR_IMAGING_IMPRESSION", "Type 2 diabetes"):
        assert leak not in text_mine, ("mine shows yours", leak)
    for leak in ("Atorvastatin", "Potassium", "SLCO1B1", "Vitamin D3", "Lab A", "1982-03-01", "Penicillin", "Agatston", "HFE C282Y"):
        assert leak not in text_yours, ("yours shows mine", leak)
    assert mine["person"]["date_of_birth"] == "1982-03-01"
    assert [m["name"] for m in yours["labs"]["flagged"]] == ["Ferritin", "Sodium"], yours["labs"]
    assert yours["labs"]["flagged"][0]["values"][0]["value"] == 900


def test_every_statement_filters_on_the_person():
    db = _db()
    S.build(db, ME, TODAY)
    personal = re.compile(r"\bFROM\s+(blood_test|health_|supplement_|pharmcat_|user_|withings_|imaging_|prior_phenotype)", re.I)
    for sql, params in db.log:
        if not personal.search(sql):
            continue
        assert re.search(r"\buser_id\s*=\s*(\?|%s)", sql), sql
        assert ME in params, (sql, params)


def test_only_the_persons_own_app_session_may_ask():
    """S2: require_account_owner. A connector or MCP token is refused; the
    iOS app's own token and the web session are not."""
    from backend.auth import token_manager as TM

    class P:
        def __init__(self, kind, jti, email="u7@example.test"):
            self.token_type, self.jti, self.email = kind, jti, email

    tokens = {"app": P("mcp", "900001"), "claude": P("mcp", "900002"), "oauth": P("mcp", None),
              "cookie": P("session", "s1")}
    saved = (TM.token_manager.decode_token, TM.token_manager.session_is_revoked)
    TM.token_manager.decode_token = lambda t: tokens.get(t)
    TM.token_manager.session_is_revoked = lambda j: False
    try:
        db = _db()
        with _client(db, ME, owner=False) as c:
            def get(bearer=None, cookie=None):
                return c.get("/api/summary/doctor",
                             headers={"Authorization": f"Bearer {bearer}"} if bearer else {},
                             cookies={"fulldna_session": cookie} if cookie else {}).status_code
            assert get(bearer="claude") == 403, "a connector token"
            assert get(bearer="oauth") == 403, "an OAuth client token"
            assert get() == 403, "no credential"
            assert get(bearer="app") == 200, "the iOS app's own token"
            assert get(cookie="cookie") == 200, "the web session"
    finally:
        TM.token_manager.decode_token, TM.token_manager.session_is_revoked = saved
    deps = {getattr(d.call, "__name__", "") for r in R.router.routes for d in r.dependant.dependencies}
    assert "require_account_owner" in deps, deps


def test_blood_results_are_each_persons_own():
    """S1 regression: GET /api/blood/results 500'd after the trends refactor."""
    from backend.routers import blood_tests as BT
    db = _db()
    saved = BT.get_db_context
    BT.get_db_context = contextlib.contextmanager(lambda: (yield db))
    try:
        out = {}
        for uid in (ME, YOU):
            app = FastAPI()
            app.include_router(BT.router)
            app.dependency_overrides[require_auth] = lambda uid=uid: U(uid)
            r = TestClient(app).get("/api/blood/results")
            assert r.status_code == 200, r.text
            out[uid] = {x["report_id"] for x in r.json()["results"]}
        assert out[ME] == {1, 2}, out
        assert out[YOU] == {3}, out
    finally:
        BT.get_db_context = saved


# ── APOE (HUD-66) ───────────────────────────────────────────────────────────

def test_apoe_is_hidden_unless_the_person_chose_to_see_it():
    for value in (None, "ask", "hide", "show"):
        db = _db()
        _set_pref(db, ME, value)
        out = S.build(db, ME, TODAY)
        text = json.dumps(out)
        markers = {m["name"] for m in out["labs"]["flagged"]}
        assert "APOE" not in {g["gene"] for g in out["pgx"]["genes"]}, value
        assert "donepezil" not in text, value
        report = out["labs"]["latest_report"]
        if value == "show":
            assert "ApoE4 index" in markers, (value, markers)
            assert (report["markers"], report["flagged"]) == (6, 5), report
        else:
            assert "ApoE4 index" not in markers, (value, markers)
            assert "ApoE" not in text and "e3/e4" not in text, value
            # G6: the counts don't give the hidden result away either.
            assert (report["markers"], report["flagged"]) == (5, 4), report


def test_labs_survive_a_database_without_value_text():
    """HUD-377's 500: selecting a column the database lacks took the whole
    section down. Before m236 runs, the flag shows with no text."""
    db = _db()
    db.c.executescript("ALTER TABLE blood_test_results DROP COLUMN value_text")
    labs = S.build(db, ME, TODAY)["labs"]
    hbs = next(m for m in labs["flagged"] if m["name"] == "HBsAg")
    assert hbs["values"][0]["text"] is None and hbs["values"][0]["flag"] == "A", hbs


def test_the_route_is_in_the_apoe_registry():
    from backend.services import disclosure as DISC
    how = DISC.ROUTES.get(("GET", "/api/summary/doctor"), "")
    assert how.startswith("gated"), how


# ── Labs ────────────────────────────────────────────────────────────────────

def test_labs_are_the_markers_flagged_at_their_latest_result():
    labs = S.build(_db(), ME, TODAY)["labs"]
    names = [m["name"] for m in labs["flagged"]]
    # Glucose was flagged in February and is in range in August: not listed.
    assert "Glucose" not in names, names
    # Critical first whatever the date (D3), then newest, then by name.
    assert names == ["Potassium", "Sodium", "CRP", "Ferritin", "HBsAg"], names
    ferritin = next(m for m in labs["flagged"] if m["name"] == "Ferritin")
    assert [v["date"] for v in ferritin["values"]] == ["2026-08-14", "2026-02-10"], ferritin
    assert ferritin["values"][0]["range_low"] == 30 and ferritin["unit"]
    assert all(v["unit"] for v in ferritin["values"]), ferritin   # D6
    crp = next(m for m in labs["flagged"] if m["name"] == "CRP")
    assert crp["values"][0]["comparator"] == "<", crp
    # D2: a result with no number shows no value and no range, and (m236,
    # HUD-389) the words the lab printed when the row has them.
    hbs = next(m for m in labs["flagged"] if m["name"] == "HBsAg")
    v = hbs["values"][0]
    assert (v["text"], v["value"], v["range_low"], v["range_high"]) == ("Reactive", None, None, None), v
    assert labs["latest_report"] == {"date": "2026-08-14", "lab_name": "Lab A", "markers": 5, "flagged": 4}, \
        labs["latest_report"]
    # The report's flagged count is the table's rows from that report.
    on_report = [m for m in labs["flagged"] if m["values"][0]["date"] == "2026-08-14"]
    assert len(on_report) == labs["latest_report"]["flagged"], on_report


def test_labs_follow_the_persons_lab_units():
    """HUD-123: units.labs = us shows the doctor summary's series in US units,
    and nothing else about the row changes."""
    db = _db()
    db.c.execute("INSERT INTO user_preferences VALUES (?, 'units.labs', '\"us\"')", (ME,))
    labs = S.build(db, ME, TODAY)["labs"]
    pot = next(m for m in labs["flagged"] if m["name"] == "Potassium")
    assert pot["unit"] == "mEq/L" and pot["values"][0]["value"] == 6.6, pot
    assert pot["values"][0]["range_high"] == 5.3, pot
    fer = next(m for m in labs["flagged"] if m["name"] == "Ferritin")
    assert fer["unit"] == "ng/mL" and fer["values"][0]["value"] == 22, fer
    si = S.build(_db(), ME, TODAY)["labs"]
    assert next(m for m in si["flagged"] if m["name"] == "Potassium")["unit"] == "mmol/L"


def test_critical_rows_are_never_cut():
    saved = S.LAB_ROWS
    S.LAB_ROWS = 1
    try:
        labs = S.build(_db(), ME, TODAY)["labs"]
    finally:
        S.LAB_ROWS = saved
    assert [m["name"] for m in labs["flagged"]] == ["Potassium", "Sodium"], labs["flagged"]
    assert labs["flagged_total"] == 5


# ── Notes, supplements ──────────────────────────────────────────────────────

def test_notes_allergies_and_supplements_as_stored():
    out = S.build(_db(), ME, TODAY)
    notes = out["medications"]["notes"]
    assert [n["title"] for n in notes] == ["Atorvastatin 20 mg", "Warfarin 5 mg", "Clopidogrel 75 mg"], notes
    assert notes[0]["date"] == "2026-07-01"
    assert out["medications"]["questionnaire"] == {"answer": "yes", "details": "Atorvastatin"}
    assert out["allergies"] == [{"title": "Penicillin", "detail": "Rash", "date": "2001-01-01"}]
    # Creatine's only period ended; fish oil is archived.
    assert [s["name"] for s in out["supplements"]] == ["Vitamin D3"], out["supplements"]


# ── PharmCAT ────────────────────────────────────────────────────────────────

def test_pgx_on_a_whole_genome():
    pgx = S.build(_db(), ME, TODAY)["pgx"]
    genes = {g["gene"]: g for g in pgx["genes"]}
    assert set(genes) == {"SLCO1B1", "CYP2C19", "CYP2C9", "VKORC1"}, genes
    assert genes["SLCO1B1"]["evidence_tier"] == "T2" and genes["CYP2C19"]["evidence_tier"] == "T1"
    # D1: guidance listed only for a gene whose phenotype isn't normal.
    assert [r["drug"] for r in genes["SLCO1B1"]["guidance"]] == ["atorvastatin"]
    assert genes["CYP2C19"]["guidance"] == [] and genes["CYP2C9"]["guidance"] == []
    # G5: VKORC1's genotype on the gene's strand, with the strand note.
    assert genes["VKORC1"]["genotype_label"] == "−1639 G/A", genes["VKORC1"]
    assert "rs9923231 C/T" in genes["VKORC1"]["strand_note"]
    assert [r["drug"] for r in genes["VKORC1"]["guidance"]] == ["warfarin"]
    # G4: two lists.
    assert pgx["not_callable"] == ["CYP2D6"]
    assert pgx["not_determined"] == [{"gene": "UGT1A1", "detected": "rs4148323 0/1"}], pgx["not_determined"]
    assert pgx["guidance_unlisted"] == 1
    assert pgx["provenance"] == "PharmCAT · Whole genome · Sep 26, 2026", pgx["provenance"]
    assert pgx["tier_key"] == S.TIER_KEY["wgs"]
    assert all(g["confirmation"] is None for g in pgx["genes"])


def test_pgx_on_a_chip():
    out = S.build(_db(), CHIP, TODAY)
    pgx = out["pgx"]
    genes = {g["gene"]: g for g in pgx["genes"]}
    ryr1 = genes["RYR1"]
    # G1: a chip's positive RYR1 call is marked, and so is its guidance.
    assert ryr1["confirmation_label"] == "Array genotype · not clinically confirmed", ryr1
    assert ryr1["guidance"][0]["confirmation_label"] == "Array genotype · not clinically confirmed"
    # G2: coverage per gene, the chip line, the array footnote.
    assert ryr1["coverage_label"] == "3 of 9 defining positions assayed", ryr1
    assert ryr1["coverage_note"] == "Rare variants not tested on this chip"
    assert ryr1["evidence_tier"] == "T2" and genes["CYP2C19"]["evidence_tier"] == "T1"
    assert pgx["provenance"] == ("PharmCAT · Genotyping array · Chip: 12 of 18 PharmCAT positions assayed · "
                                 "Sep 26, 2026"), pgx["provenance"]
    assert pgx["tier_key"] == S.TIER_KEY["array"]
    assert out["questions"] == [
        "Desflurane (in medication notes): CPIC Strong guideline for RYR1 c.1840C>T/Reference "
        "(Malignant Hyperthermia Susceptibility). The RYR1 result is an array genotype, not clinically confirmed.",
    ], out["questions"]


def test_an_ambiguous_call_with_one_normal_candidate_is_not_normal():
    """Final-round G1: "Normal Metabolizer; Intermediate Metabolizer" keeps
    its guidance and is weighted (normal_phenotype false)."""
    db = _db()
    db.c.execute("UPDATE pharmcat_diplotypes SET diplotype = '*1/*1 | *1/*2', status = 'called', "
                 "phenotype = 'Normal Metabolizer; Intermediate Metabolizer' WHERE id = 2")
    genes = {g["gene"]: g for g in S.build(db, ME, TODAY)["pgx"]["genes"]}
    assert genes["CYP2C19"]["normal_phenotype"] is False, genes["CYP2C19"]
    assert [r["drug"] for r in genes["CYP2C19"]["guidance"]] == ["clopidogrel"], genes["CYP2C19"]
    assert S.is_normal("Normal Metabolizer") and not S.is_normal("Normal Metabolizer; Poor Metabolizer")
    assert not S.is_normal(None) and not S.is_normal("")


def test_a_withheld_single_variant_genotype_is_not_printed_raw():
    """Final-round G2: VKORC1 on a whole genome, ref-filled without depth
    confirmation: HUD-112 withholds the label, and the drug line says so
    rather than printing the alleles."""
    db = _db()
    db.c.execute("UPDATE pharmcat_diplotypes SET n_positions_missing = 1, missing_depth_ok = 0 WHERE id = 7")
    out = S.build(db, ME, TODAY)
    vk = next(g for g in out["pgx"]["genes"] if g["gene"] == "VKORC1")
    assert vk["genotype_label"] is None and vk["strand_note"] is None, vk
    line = next(q for q in out["questions"] if q.startswith("Warfarin"))
    assert line == ("Warfarin (in medication notes): CPIC Strong guideline for CYP2C9 *1/*1 (Normal Metabolizer), "
                    "VKORC1 (genotype not confirmed by read depth)."), line
    assert "rs9923231" not in line


# ── To discuss ──────────────────────────────────────────────────────────────

def test_to_discuss_restates_facts():
    q = S.build(_db(), ME, TODAY)["questions"]
    assert q == [
        "Potassium: marked critical by the lab, Aug 14, 2026.",
        "Sodium: marked critical by the lab, Feb 10, 2026.",
        "3 markers flagged on Aug 14, 2026 (below).",
        "Atorvastatin (in medication notes): CPIC Moderate guideline for SLCO1B1 *1/*15 (Decreased Function).",
        "Warfarin (in medication notes): CPIC Strong guideline for CYP2C9 *1/*1 (Normal Metabolizer), "
        "VKORC1 −1639 G/A.",
    ], q
    # Clopidogrel is in the notes, but its only gene's phenotype is normal.
    assert not any("lopidogrel" in x for x in q), q


def test_a_single_flag_on_a_date_reads_as_a_sentence():
    labs = {"flagged": [{"name": "Ferritin", "values": [{"date": "2026-08-14", "flag": "L", "critical": False}]},
                        {"name": "TSH", "values": [{"date": "2026-03-02", "flag": "H", "critical": False}]}]}
    assert S.build_questions(labs, None, None) == [
        "Ferritin: flagged low, Aug 14, 2026.", "TSH: flagged high, Mar 2, 2026."]


ADVICE = re.compile(
    r"\b(should|recommend\w*|consider\w*|advis\w*|advice|suggest\w*|diagnos\w*|treat\w*|"
    r"risk\w*|worr\w*|concern\w*|reassur\w*|healthy|unhealthy|good|bad|fine|safe|unsafe|"
    r"dangerous|alarming|must|need\w*|try|stop|start|avoid|increase|decrease|"
    r"likely|probably|may indicate|suggests|means|normal range)\b", re.I)


def test_no_advice_or_diagnosis_words_in_the_templates():
    for t in S.iter_template_text():
        assert not ADVICE.search(t), t


def test_no_advice_or_diagnosis_words_in_the_page_copy():
    """Every user-facing string the page adds lives in one object in
    frontend/src/lib/doctorSummary.ts; each one is checked."""
    path = os.path.join(ROOT, "frontend", "src", "lib", "doctorSummary.ts")
    src = open(path, encoding="utf-8").read()
    block = src.split("export const COPY = {", 1)[1].split("\n} as const", 1)[0]
    strings = re.findall(r"'((?:[^'\\]|\\.)*)'|\"((?:[^\"\\]|\\.)*)\"|`([^`]*)`", block)
    strings = [a or b or c for a, b, c in strings]
    assert "Couldn't be read." in strings, strings
    assert len(strings) >= 15, strings
    for s in strings:
        assert not ADVICE.search(s), s
        # en-US (CLAUDE.md): no UK spellings in what we add.
        assert not re.search(r"colour|analys|haemo|organis|behaviour", s, re.I), s


# ── Empty and failed ────────────────────────────────────────────────────────

def test_a_person_with_nothing_gets_empty_sections_not_errors():
    with _client(_db(), EMPTY) as c:
        r = c.get("/api/summary/doctor")
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["errors"] == {}, out["errors"]
    assert out["labs"] == {"latest_report": None, "flagged": [], "flagged_total": 0, "baseline": []}, out["labs"]
    assert out["blood_pressure"]["sessions"] == 0 and out["blood_pressure"]["latest"] is None, out["blood_pressure"]
    assert out["imaging"] == [], out["imaging"]
    assert out["genetics"] == [], out["genetics"]
    assert out["medications"] == {"notes": [], "questionnaire": None}
    assert out["allergies"] == [] and out["supplements"] == []
    assert out["pgx"]["genes"] == [] and out["pgx"]["not_callable"] == [] and out["pgx"]["not_determined"] == []
    assert out["person"] == {"date_of_birth": None}
    a = out["activity"]
    assert all(a[k] is None for k in ("sleep_seconds", "resting_heart_rate", "hrv", "steps")), a
    assert a["start"] == "2026-09-11" and a["end"] == "2026-10-10" and a["days"] == 30, a
    assert out["questions"] == []
    assert out["glp1"] is None, out["glp1"]      # tracking off: no section (HUD-454)


def test_a_failed_section_says_so_and_the_rest_stand():
    db = _db()
    db.c.execute("DROP TABLE pharmcat_recommendations")
    out = S.build(db, ME, TODAY)
    assert out["errors"] == {"pgx": "unavailable"}, out["errors"]
    assert out["pgx"] is None
    assert out["labs"]["flagged"], out["labs"]


def test_activity_averages_state_the_period_and_the_source():
    days = [
        {"day": "2026-10-10", "sleep": {"value": 7 * 3600, "source": "oura"},
         "resting_heart_rate": {"value": 50, "source": "oura", "definition": "lowest_overnight"},
         "hrv": {"value": 60, "source": "oura", "measure": "rmssd"}, "steps": {"value": 10000, "source": "apple_health"}},
        {"day": "2026-10-09", "sleep": {"value": 8 * 3600, "source": "apple_health"},
         "resting_heart_rate": {"value": 54, "source": "oura", "definition": "lowest_overnight"},
         "hrv": None, "steps": {"value": 6000, "source": "apple_health"}},
    ]
    a = S.summarize_activity(days, date(2026, 9, 11), date(2026, 10, 10))
    assert a["sleep_seconds"] == {"value": 7.5 * 3600, "days": 2, "sources": ["apple_health", "oura"]}, a
    assert a["resting_heart_rate"]["value"] == 52 and a["resting_heart_rate"]["definition"] == "lowest_overnight"
    assert a["hrv"] == {"value": 60.0, "days": 1, "sources": ["oura"], "measure": "rmssd"}, a["hrv"]
    assert a["steps"]["value"] == 8000 and a["days"] == 30


def test_us_dates():
    assert S.us_date("2026-08-14") == "Aug 14, 2026"
    assert S.us_date(date(2026, 1, 5)) == "Jan 5, 2026"
    assert S.us_date(None) == ""


def test_v2_baseline_labs_bp_imaging_and_genetics():
    db = _db()
    out = S.build(db, ME, TODAY)
    assert out["errors"] == {}, out["errors"]

    # Baseline labs: Glucose is unflagged at latest measurement; flagged markers are excluded.
    baseline_names = [m["name"] for m in out["labs"]["baseline"]]
    assert baseline_names == ["Glucose"], baseline_names
    assert out["labs"]["baseline"][0]["values"][0]["value"] == 5.1

    # Blood pressure: ESH/NICE protocol drops the first reading (136/86) of the
    # 2026-10-08 sitting -> sitting value is avg(120/76, 118/74) = 119/75.
    # Averaged with 2026-10-01 sitting (124/78) -> 122/77 across 2 sittings.
    bp = out["blood_pressure"]
    assert bp["sessions"] == 2 and bp["readings"] == 4 and bp["days"] == 30, bp
    assert bp["latest"]["systolic"] == 119 and bp["latest"]["diastolic"] == 75, bp["latest"]
    assert bp["avg_systolic"] == 122 and bp["avg_diastolic"] == 76, bp

    # Imaging: APOE-mentioning study hidden by default; Coronary CT shown.
    assert len(out["imaging"]) == 1, out["imaging"]
    assert out["imaging"][0]["study_type"] == "CT"
    assert "Agatston score 0" in out["imaging"][0]["impression"]

    # Genetics: APOE entry and APOE-overlapping ldl_prs (without apoe_excluded row)
    # are withheld while APOE is hidden; HFE stays visible with no raw "0/1" genotype.
    keys = [g["entry_key"] for g in out["genetics"]]
    assert "apoe_alzheimer" not in keys and "ldl_prs" not in keys, keys
    assert keys == ["hfe"], keys
    hfe = out["genetics"][0]
    assert "0/1" not in hfe["prior"] and "1 copy" in hfe["prior"], hfe

    # Once APOE disclosure is shown, APOE imaging, apoe_alzheimer, and ldl_prs appear.
    _set_pref(db, ME, "show")
    shown = S.build(db, ME, TODAY)
    assert len(shown["imaging"]) == 2, shown["imaging"]
    shown_keys = [g["entry_key"] for g in shown["genetics"]]
    assert set(shown_keys) == {"hfe", "apoe_alzheimer", "ldl_prs"}, shown_keys
    ldl = next(g for g in shown["genetics"] if g["entry_key"] == "ldl_prs")
    assert "94th percentile" in ldl["prior"] and "LDL-C: 2.4 mmol/L" in ldl["observed"], ldl


def test_v2_bp_90d_fallback_and_null_row():
    """NULL BP rows in the last 30 days don't block fallback to valid 31-90d sittings,
    and readings older than 90 days are excluded."""
    db = _db(seed=False)
    db.c.execute(
        "INSERT INTO withings_blood_pressure VALUES "
        "(1, 7, '2026-10-05', '2026-10-05T08:00:00Z', NULL, 80, 60), "
        "(2, 7, '2026-08-15', '2026-08-15T08:00:00Z', 130, 82, 62), "
        "(3, 7, '2026-08-15', '2026-08-15T08:02:00Z', 118, 74, 58), "
        "(4, 7, '2026-01-01', '2026-01-01T08:00:00Z', 180, 110, 90)"
    )
    bp = S.load_blood_pressure(db, ME, TODAY)
    assert bp["days"] == 90 and bp["sessions"] == 1 and bp["readings"] == 2, bp
    assert bp["avg_systolic"] == 118 and bp["avg_diastolic"] == 74, bp


def test_v2_baseline_labs_unresolved_units_and_hscrp():
    """Unresolved lab rows are excluded from baseline; hs-CRP isn't overwritten by CRP;
    baseline respects units.labs = 'us'."""
    db = _db(seed=False)
    db.c.execute("INSERT INTO user_preferences VALUES (7, 'units.labs', '\"us\"')")
    db.c.execute("INSERT INTO blood_test_reports VALUES (1, 7, '2026-08-14', 'Lab A')")
    db.c.execute(
        "INSERT INTO blood_test_results (id, report_id, biomarker_name, biomarker_category, "
        "value, unit, reference_low, reference_high, flag, flag_critical, canonical_id, unresolved) VALUES "
        "(1, 1, 'CRP', 'Inflammation', 4.0, 'mg/L', NULL, 5.0, NULL, 0, 'c_reactive_protein', NULL), "
        "(2, 1, 'hs-CRP', 'Inflammation', 0.6, 'mg/L', NULL, 1.0, NULL, 0, 'hs_crp', NULL), "
        "(3, 1, 'Glucose', 'Metabolic', 5.0, 'mmol/L', 3.9, 5.6, NULL, 0, 'glucose', NULL), "
        "(4, 1, 'Vitamin D', 'Vitamins', 30.0, NULL, NULL, NULL, NULL, 0, NULL, 'missing unit')"
    )
    labs = S.load_labs(db, ME, apoe_hidden=True)
    names = [m["name"] for m in labs["baseline"]]
    assert "hs-CRP" in names and "CRP" in names and "Glucose" in names, names
    assert "Vitamin D" not in names, names
    gluc = next(m for m in labs["baseline"] if m["name"] == "Glucose")
    assert gluc["unit"] == "mg/dL" and 89 <= gluc["values"][0]["value"] <= 91, gluc


def test_v2_imaging_apoe_facility_and_limit_after_filter():
    """Imaging checks facility_name for APOE and applies IMAGING_ROWS after filtering."""
    db = _db(seed=False)
    for i in range(1, 10):
        fac = "APOE Memory Clinic" if i == 9 else f"Clinic {i}"
        db.c.execute(
            "INSERT INTO imaging_studies VALUES (?, 7, 'ct', ?, 'Chest', ?, 'Scan', NULL, 'Clear.')",
            (i, f"2026-01-{i:02d}", fac),
        )
    imgs = S.load_imaging(db, ME, apoe_hidden=True)
    assert len(imgs) == S.IMAGING_ROWS, len(imgs)
    assert all("APOE" not in (x["facility_name"] or "") for x in imgs), imgs


def test_v2_genetics_zero_copy_xapoe_formatting_and_filtering():
    """0-copy discordant-low variants stay; apoe_excluded carries HUD-109 label;
    values >= 1000 avoid scientific notation; diagnosis shows year only;
    SLCO1B1 medication rows and routine mid-range concordant rows are omitted."""
    db = _db(seed=False)
    db.c.execute("INSERT INTO user_preferences VALUES (7, 'units.labs', '\"us\"')")
    db.c.executemany(
        "INSERT INTO prior_phenotype_status VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (7, "mthfr_homocysteine", "MTHFR (homocysteine)", "variants",
             '{"level": "low", "sites": [{"rsid": "rs1801133", "name": "MTHFR C677T", "copies": 0}]}',
             None, "T1", 1, "{}",
             '{"homocysteine": {"value": 22.0, "unit": "umol/L", "date": "2026-08-14", "high": 15}}',
             "up", "discordant-low", "prior low; abnormal", "framing", "2026-11-25", "2026-10-01", 0),
            (7, "hfe", "HFE (iron)", "variants",
             '{"level": "high", "sites": [{"rsid": "rs1800562", "name": "HFE C282Y", "copies": 2}]}',
             None, "T1", 1, "{}",
             '{"ferritin": {"value": 1250.0, "unit": "ug/L", "date": "2026-08-14", "high": 300}}',
             "up", "concordant", "prior high; abnormal", "framing", "2026-11-25", "2026-10-01", 0),
            (7, "vte", "VTE", "variants",
             '{"level": "high", "sites": [{"rsid": "rs6025", "name": "Factor V Leiden", "copies": 1}]}',
             None, "T1", 1, "{}",
             '{"VTE history": {"value": 1, "unit": "diagnosis", "date": "2019-01-01"}}',
             "stable", "concordant", "prior high; history", "framing", "2026-11-25", "2026-10-01", 0),
            (7, "ldl_prs", "LDL cholesterol", "prs",
             '{"level": "high", "prs": {"percentile": 93, "pgs_id": "PGS000061_xAPOE"}}',
             93.0, "T1", 1, "{}",
             '{"LDL-C": {"value": 3.2, "unit": "mmol/L", "date": "2026-08-14", "high": 3.0}}',
             "stable", "discordant-high", "prior high; in range", "framing", "2026-11-25", "2026-10-01", 1),
            (7, "slco1b1_lipids", "SLCO1B1", "pgx+variants",
             '{"kind": "medication", "level": "high", "pgx": {"gene": "SLCO1B1", "diplotype": "*1/*15", "phenotype": "Decreased Function"}}',
             None, "T1", 1, "{}",
             '{"LDL-C": {"value": 2.1, "unit": "mmol/L", "date": "2026-08-14"}}',
             "stable", "concordant", "medication", "framing", "2026-11-25", "2026-10-01", 0),
            (7, "t2d_prs", "Type 2 diabetes", "prs",
             '{"level": "mid", "prs": {"percentile": 52}}',
             52.0, "T1", 1, "{}",
             '{"HbA1c": {"value": 36.0, "unit": "mmol/mol", "date": "2026-08-14"}}',
             "stable", "concordant", "prior mid", "framing", "2026-11-25", "2026-10-01", 0),
        ],
    )
    rows = {r["entry_key"]: r for r in S.load_genetics(db, ME, apoe_hidden=True)}
    assert "slco1b1_lipids" not in rows and "t2d_prs" not in rows, rows
    assert rows["mthfr_homocysteine"]["prior"] == "No variant allele", rows["mthfr_homocysteine"]
    assert rows["mthfr_homocysteine"]["status"] == "discordant-low"
    assert "1,250" in rows["hfe"]["observed"] and "e+" not in rows["hfe"]["observed"], rows["hfe"]
    assert rows["hfe"]["status"] == "concordant-high"
    assert rows["vte"]["observed"] == "VTE history: recorded (2019)", rows["vte"]
    assert rows["ldl_prs"]["note"] == "Calculated without the APOE region", rows["ldl_prs"]
    assert "mg/dL" in rows["ldl_prs"]["observed"], rows["ldl_prs"]


def test_v2_failed_sections_isolate_cleanly():
    for table, key in (
        ("withings_blood_pressure", "blood_pressure"),
        ("imaging_studies", "imaging"),
        ("prior_phenotype_status", "genetics"),
    ):
        db = _db()
        db.c.execute(f"DROP TABLE {table}")
        out = S.build(db, ME, TODAY)
        assert out["errors"] == {key: "unavailable"}, (table, out["errors"])
        assert out[key] is None and out["labs"]["flagged"], (table, out)


def _run() -> int:
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"  ok   {name}")
        except Exception:  # noqa: BLE001
            failed += 1
            print(f"  FAIL {name}")
            traceback.print_exc()
    print(f"{len(tests) - failed}/{len(tests)} passed" if failed else "all passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
