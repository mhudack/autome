#!/usr/bin/env python3
"""No read path re-resolves a row stored as printed (HUD-28).

A blood test row with `unresolved` set (m161) was stored exactly as printed,
with no canonical id, because its unit can't say what scale it is on: vitamin
D 30 with no unit is ng/mL from a US lab and would read as 30 nmol/L. The
whole point is lost if a read path maps it back to an analyte by name, with
`canonical_id or canonical_of(name)`, and converts it into the canonical
series. Several did exactly that.

So this lists every file that touches blood_test_results, with how it is
guarded. A new file that reads the table fails here until someone has looked
at it and added it; a file that maps names to analytes or converts units must
filter `unresolved`. Then the guarded paths are exercised against a database
with a row stored as printed.

`python backend/services/test_unresolved_read_paths.py`. No database server:
SQLite in memory, and a recording connection for Postgres-only SQL.
"""

import os
import re
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


# Every non-test, non-migration file that mentions blood_test_results, and why
# it is safe. "guarded" files map names to analytes, convert units or merge
# series, and must filter or branch on `unresolved`.
GUARDED = {
    "backend/services/biomarker_registry.py": "canonicalize_rows skips unresolved rows in every step",
    "backend/services/prior_phenotype.py": "_blood: unresolved IS NULL before canonical_of",
    "backend/services/absolute_risk.py": "lab inputs: unresolved IS NULL before canonical_of",
    "backend/routers/blood_tests.py": "trends: unresolved rows are their own series, never converted",
    "backend/routers/phenoage.py": "_marker_rows and _crp_history: unresolved IS NULL",
    "backend/routers/biomarkers.py": "alias approval never sets canonical_id on an unresolved row",
    "backend/routers/upload.py": "writes unresolved rows with canonical_id NULL, value and unit as printed",
    "backend/services/life_insights.py": "biomarker series: unresolved IS NULL",
    "backend/services/dna_insights.py": "latest value per marker: unresolved IS NULL",
    "backend/services/dna_live_overlay.py": "fetch_latest_biomarkers: skips unresolved trends and fallback SQL filters unresolved IS NULL",
    "backend/services/insight_reconcile.py": "latest value per marker: unresolved IS NULL",
    "backend/services/health_schema.py": "tells the SQL tool to filter unresolved when trending",
    "backend/services/weekly_digest.py": "lab facts and the retest check read resolved rows only: unresolved IS NULL",
    "backend/services/fitness_brief.py": "lab VO2 max query filters b.unresolved IS NULL",
    "mcp_server/dna_server.py": "trend fallbacks and list_biomarkers keep unresolved rows apart; rows carry the reason",
}
REVIEWED = {
    "backend/database.py": "the base schema; m161 adds the column",
    "backend/mcp_tools/tools/labs.py": "tool dispatch only; the SQL is in mcp_server/dna_server.py",
    "backend/routers/search.py": "shows each row's own value and unit; no resolution or conversion",
    "backend/services/doctor_summary.py": "series come from blood_tests.load_trends (guarded); its own queries count a "
                                           "report's rows and read value_comparator / flag_critical by result id; "
                                           "no resolution or conversion",
    "backend/services/blood_flag_actions.py": "the lab's 'A' and critical flags and the printed name; no resolution or conversion",
    "backend/services/lab_dedup.py": "an already-imported answer shows the earlier report's rows as stored, unresolved reason included; no resolution or conversion",
    "backend/services/account_data.py": "export copies every row as stored and deletion removes them; no resolution or conversion",
    "backend/services/gap_engine.py": "matches on canonical_id, which an unresolved row doesn't have",
    "backend/services/glp1/store.py": "HbA1c and glucose for the GLP-1 page by canonical_id, which an unresolved "
                                     "row doesn't have; listed as stored, no resolution or conversion",
    "backend/services/phenoage.py": "pure; its rows come from routers/phenoage.py, which filters",
    "backend/services/support_records.py": "an operator reads a referenced result under the person's grant exactly as stored, unresolved reason included; no resolution or conversion",
    "backend/services/supplement_engine.py": "flagged rows by the lab's own flag, value and range in one unit; no conversion",
    "pipeline/blood_test_parser.py": "the removed batch importer's docstring",
    "scripts/screenshot_seed.py": "inserts the demo's synthetic results into a throwaway database; reads none",
}

# Calls that map a name to an analyte or convert a value.
_RESOLVING = re.compile(r"canonical_of\(|to_canonical_units\(|display_name_of\(|resolve\(conn")


def _files_touching_the_table():
    out = set()
    for base in ("backend", "mcp_server", "pipeline", "scripts"):
        for dirpath, dirnames, filenames in os.walk(os.path.join(ROOT, base)):
            dirnames[:] = [d for d in dirnames if d not in ("node_modules", "__pycache__", "migrations",
                                                            "fixtures", "testing")]
            for f in filenames:
                if not f.endswith(".py") or f.startswith("test_"):
                    continue
                path = os.path.join(dirpath, f)
                with open(path, encoding="utf-8") as fh:
                    if "blood_test_results" in fh.read():
                        out.add(os.path.relpath(path, ROOT))
    return out


def test_every_reader_is_listed():
    found = _files_touching_the_table()
    listed = set(GUARDED) | set(REVIEWED)
    new = sorted(found - listed)
    gone = sorted(listed - found)
    check("inventory: no unreviewed file reads blood_test_results", not new,
          f"review these for unresolved rows and add them here: {new}")
    check("inventory: no stale entry", not gone, f"no longer touch the table: {gone}")


def test_resolving_files_filter_unresolved():
    for path in sorted(_files_touching_the_table()):
        with open(os.path.join(ROOT, path), encoding="utf-8") as fh:
            src = fh.read()
        if _RESOLVING.search(src) and path != "backend/services/blood_test_validation.py":
            check(f"guard: {path} maps names or converts, so it is in GUARDED", path in GUARDED)
    for path in GUARDED:
        with open(os.path.join(ROOT, path), encoding="utf-8") as fh:
            check(f"guard: {path} handles unresolved", "unresolved" in fh.read())


def test_name_fallbacks_are_preceded_by_the_filter():
    """`canonical_id or canonical_of(name)` only after the query has excluded
    unresolved rows."""
    for path in ("backend/services/prior_phenotype.py", "backend/services/absolute_risk.py"):
        with open(os.path.join(ROOT, path), encoding="utf-8") as fh:
            src = fh.read()
        for m in re.finditer(r'canonical_id"\] or (?:breg\.)?canonical_of\(', src):
            before = src[max(0, m.start() - 1200):m.start()]
            check(f"fallback: {path} filters before re-resolving", "unresolved IS NULL" in before)


# --- behavior -----------------------------------------------------------------

def _dict_row(cursor, row):
    """Rows as dicts: [] and .get(), like the app's Row."""
    return {d[0]: v for d, v in zip(cursor.description, row)}


def _sqlite():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = _dict_row
    conn.executescript("""
        CREATE TABLE biomarker_registry (canonical_id TEXT PRIMARY KEY, display_name TEXT,
            loinc_code TEXT, canonical_unit TEXT, category TEXT);
        CREATE TABLE biomarker_aliases (raw_name TEXT PRIMARY KEY, canonical_id TEXT,
            match_type TEXT, notes TEXT);
        CREATE TABLE biomarker_review_queue (raw_name TEXT PRIMARY KEY, seen_count INTEGER,
            status TEXT, suggested_canonical_id TEXT);
        CREATE TABLE blood_test_reports (id INTEGER PRIMARY KEY, user_id INTEGER, test_date TEXT,
            lab_name TEXT, filename TEXT, parser TEXT, date_source TEXT);
        CREATE TABLE blood_test_results (id INTEGER PRIMARY KEY, report_id INTEGER, biomarker_name TEXT,
            biomarker_category TEXT, value REAL, unit TEXT, reference_low REAL, reference_high REAL,
            flag TEXT, canonical_id TEXT, assay TEXT, sample_condition TEXT,
            original_name TEXT, original_unit TEXT, original_value REAL, unresolved TEXT, range_comparator TEXT,
            value_comparator TEXT, unit_inferred BOOLEAN);
        INSERT INTO blood_test_reports (id, user_id, test_date) VALUES (1, 7, '2026-01-01'), (2, 7, '2026-06-01');
        INSERT INTO blood_test_results (id, report_id, biomarker_name, value, unit, canonical_id,
                                        original_name, original_unit, original_value, unresolved) VALUES
            (1, 1, 'Vitamin D', 75, 'nmol/L', 'vitamin_d', 'Vitamin D', 'nmol/L', 75, NULL),
            (2, 2, 'Vitamin D', 30, NULL, NULL, 'Vitamin D', NULL, 30, 'unit missing'),
            (3, 2, 'Glucose', 95, 'mg/dl x', NULL, 'Glucose', 'mg/dl x', 95, 'unit not recognized');
        UPDATE blood_test_results SET reference_high = 3, range_comparator = '<=' WHERE id = 2;
    """)
    return conn


class _PgShim:
    """sqlite3 behind the app's connection shape: `?` placeholders as-is, a
    `%s` rewritten, and Postgres casts dropped."""
    def __init__(self, conn):
        self.c = conn

    def execute(self, sql, params=()):
        sql = sql.replace("%s", "?").replace("::text", "")
        return self.c.execute(sql, tuple(params or ()))

    def executescript(self, sql):
        return self.c.executescript(sql)

    def commit(self):
        self.c.commit()

    def rollback(self):
        self.c.rollback()


def test_canonicalize_rows_leaves_printed_rows_alone():
    from backend.services import biomarker_registry as breg
    conn = _sqlite()
    breg.canonicalize_rows(conn)
    rows = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM blood_test_results")}
    for i in (2, 3):
        r = rows[i]
        check(f"canonicalize: row {i} keeps no canonical id", r["canonical_id"] is None, r)
        check(f"canonicalize: row {i} value and unit as printed",
              (r["value"], r["unit"]) == ((30, None) if i == 2 else (95, "mg/dl x")), r)
        check(f"canonicalize: row {i} name as printed", r["biomarker_name"] == r["original_name"], r)


def test_canonicalize_rows_runs_before_the_column_exists():
    """m139 calls canonicalize_rows, and on a fresh database that is before m161."""
    from backend.services import biomarker_registry as breg
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE biomarker_registry (canonical_id TEXT PRIMARY KEY, display_name TEXT,
            loinc_code TEXT, canonical_unit TEXT, category TEXT);
        CREATE TABLE biomarker_aliases (raw_name TEXT PRIMARY KEY, canonical_id TEXT, match_type TEXT, notes TEXT);
        CREATE TABLE biomarker_review_queue (raw_name TEXT PRIMARY KEY, seen_count INTEGER,
            status TEXT, suggested_canonical_id TEXT);
        CREATE TABLE blood_test_results (id INTEGER PRIMARY KEY, report_id INTEGER, biomarker_name TEXT,
            biomarker_category TEXT, value REAL, unit TEXT, reference_low REAL, reference_high REAL,
            canonical_id TEXT, assay TEXT, original_name TEXT, original_unit TEXT, original_value REAL);
        INSERT INTO blood_test_results (id, biomarker_name, value, unit) VALUES (1, 'Glucose', 5.0, 'mmol/L');
    """)
    stats = breg.canonicalize_rows(conn)
    check("canonicalize: works without the m161 column", stats["resolved"] == 1, stats)


def test_prior_phenotype_and_absolute_risk_skip_printed_rows():
    from backend.services import prior_phenotype as PP
    conn = _PgShim(_sqlite())
    pts = PP._blood(conn, 7, "vitamin_d")
    check("prior_phenotype: only the resolved vitamin D", [p["value"] for p in pts] == [75.0], pts)


def test_phenoage_marker_rows_skip_printed_rows():
    from backend.routers import phenoage as PA
    conn = _PgShim(_sqlite())
    rows = PA._marker_rows(conn, 7)
    names = sorted((r["name"], r["value"]) for r in rows)
    check("phenoage: printed rows are not PhenoAge inputs", names == [("Vitamin D", 75)], names)


def test_dna_live_overlay_skips_printed_rows():
    from datetime import date
    from backend.services.dna_live_overlay import fetch_latest_biomarkers
    conn = _PgShim(_sqlite())
    rows = fetch_latest_biomarkers(conn, 7, today=date(2026, 7, 1))
    names = sorted((r["marker"], r["value"]) for r in rows)
    check("dna_live_overlay: skips printed unresolved rows", names == [("Vitamin D", 75)], names)


def test_trends_keep_printed_rows_apart():
    import contextlib
    from backend.routers import blood_tests as BT

    class U:
        user_id = 7
    conn = _PgShim(_sqlite())
    saved = BT.get_db_context
    BT.get_db_context = contextlib.contextmanager(lambda: (yield conn))
    try:
        trends = {t["biomarker_name"]: t for t in BT.get_all_trends(user=U())}
        one = BT.get_biomarker_trend("Vitamin D (no unit)", user=U())
    finally:
        BT.get_db_context = saved
    canon = [t for t in trends.values() if t["canonical_id"] == "vitamin_d"]
    check("trends: the canonical series has only the resolved point",
          len(canon) == 1 and [p["value"] for p in canon[0]["data_points"]] == [75], canon)
    printed = trends.get("Vitamin D (no unit)")
    check("trends: the printed row is its own series, unconverted",
          printed is not None and printed["canonical_id"] is None
          and [p["value"] for p in printed["data_points"]] == [30]
          and printed["unresolved"] == "unit missing", trends.keys())
    check("trends: an unrecognized unit charts under that unit",
          "Glucose (mg/dl x)" in trends and trends["Glucose (mg/dl x)"]["data_points"][0]["value"] == 95,
          trends.keys())
    check("trend by name: the printed series alone",
          [p["value"] for p in one["data_points"]] == [30] and one["unresolved"] == "unit missing", one)
    # HUD-134: the comparator the lab printed rides along on each point.
    check("trends: a point carries the printed range comparator",
          printed["data_points"][0].get("range_comparator") == "<=", printed)
    check("trend by name: a point carries the printed range comparator",
          one["data_points"][0].get("range_comparator") == "<=", one)
    check("trends: no comparator stays None",
          canon[0]["data_points"][0].get("range_comparator") is None, canon)


def test_lab_units_us_reaches_the_read_paths():
    """HUD-123: units.labs = us converts /blood/trends; si, unset and a failed read leave them be."""
    import contextlib
    from backend.routers import blood_tests as BT

    class U:
        user_id = 7

    def run(pref, fn):
        conn = _PgShim(_sqlite())
        conn.executescript("""
            CREATE TABLE user_preferences (user_id INTEGER, key TEXT, value TEXT);
            CREATE TABLE user_addresses (user_id INTEGER, address TEXT, postcode TEXT, timezone TEXT,
                                         is_primary BOOLEAN, id INTEGER);
            INSERT INTO blood_test_results (id, report_id, biomarker_name, value, unit, canonical_id,
                                            reference_low, reference_high, flag, original_name, original_unit,
                                            original_value) VALUES
                (10, 2, 'LDL Cholesterol', 3.0, 'mmol/L', 'ldl_cholesterol', 1.0, 3.0, 'H', 'LDL Cholesterol', 'mmol/L', 3.0),
                (11, 2, 'Total Cholesterol', 200, 'mg/dL', 'total_cholesterol', 100, 200, 'H', 'Total Cholesterol', 'mg/dL', 200);
        """)
        if pref:
            conn.execute("INSERT INTO user_preferences VALUES (7, 'units.labs', %s)", (f'"{pref}"',))
        saved = BT.get_db_context
        BT.get_db_context = contextlib.contextmanager(lambda: (yield conn))
        try:
            return fn(conn)
        finally:
            BT.get_db_context = saved

    def trend(conn):
        return {t["biomarker_name"]: t for t in BT.get_all_trends(user=U())}["LDL Cholesterol"]

    t = run("us", trend)
    check("labs=us: the trend is in mg/dL, range too",
          t["unit"] == "mg/dL" and t["data_points"][0]["value"] == 116.0
          and t["data_points"][0]["range_low"] == 39.0, t)
    for pref in ("si", None):
        t = run(pref, trend)
        check(f"labs={pref}: the trend is as stored", t["unit"] == "mmol/L" and t["data_points"][0]["value"] == 3.0, t)
    def broken(conn):
        conn.execute("DROP TABLE user_preferences")
        return trend(conn)
    t = run("us", broken)
    check("a failed preference read leaves the trend in SI, not an error", t["unit"] == "mmol/L", t)


def test_insight_and_alias_sql_filters():
    """Postgres-only SQL (DISTINCT ON, ::date): check the statements."""
    import inspect
    from backend.services import dna_insights, life_insights
    for mod in (dna_insights, life_insights):
        src = inspect.getsource(mod)
        for m in re.finditer(r"FROM blood_test_results res\b", src):
            window = src[m.start():m.start() + 600]
            check(f"{mod.__name__}: query filters unresolved", "unresolved IS NULL" in window)
    from backend.routers import biomarkers as B
    src = inspect.getsource(B.approve_alias)
    check("alias approval: leaves printed rows alone", "unresolved IS NULL" in src)


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        try:
            t()
        except Exception as e:
            check(t.__name__, False, f"{type(e).__name__}: {e}")
    print(f"\n{'FAILED: ' + ', '.join(failures) if failures else 'all passed'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
