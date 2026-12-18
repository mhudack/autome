"""Regression tests for the blood-test MCP tools (#67).

Seeds an in-memory SQLite DB with the REAL blood_test schema and exercises each
tool. If a tool's SQL drifts to a non-existent column, SQLite raises
OperationalError and the test fails loudly — which is the durable fix, not just
patching the queries once.

Pure-stdlib: `python mcp_server/test_blood_tools.py` (also pytest-discoverable).
"""

import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dna_server as D  # noqa: E402

# The caller these fixtures belong to. The tools filter every read by it now
# (tenancy audit, finding 5), so rows seeded under anyone else are invisible —
# which is the point, but it makes a fixture that says 'u' look like a bug.
ME = "alice@example.com"
ME_ID = 1

# Counted by get_database_stats — created empty so it runs end to end. The
# owned ones carry user_email because that is what the tools filter on; a stub
# without it raises "no such column" rather than returning nothing.
_OTHER_TABLES = {
    # chrom/pos/ref: while APOE is hidden (no preference row here) the
    # variant counts leave out the hidden positions (HUD-109).
    "variants": "rsid TEXT, user_email TEXT, user_id INTEGER, chrom TEXT, pos INTEGER, ref TEXT",
    "snpedia_annotations": "rsid TEXT",
    "clinvar_annotations": "clinical_significance TEXT",
    "pharmgkb_annotations": "drug TEXT",
    "gwas_associations": "mapped_trait TEXT",
    "strong_workouts": "id INTEGER, user_email TEXT, user_id INTEGER",
    "strong_sets": "exercise_name TEXT, user_email TEXT, user_id INTEGER",
    "oura_workouts": "id INTEGER, user_email TEXT, user_id INTEGER",
    "manual_workouts": "id INTEGER, user_email TEXT, user_id INTEGER, status TEXT",
    "manual_sets": "exercise_name TEXT, user_email TEXT, user_id INTEGER, workout_id INTEGER",
}


def _seed():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE blood_test_reports (
            id INTEGER PRIMARY KEY, user_email TEXT, user_id INTEGER,
            test_date TEXT, lab_name TEXT, filename TEXT, created_at TEXT);
        CREATE TABLE blood_test_results (
            id INTEGER PRIMARY KEY, report_id INTEGER, biomarker_name TEXT,
            biomarker_category TEXT, value REAL, unit TEXT,
            reference_low REAL, reference_high REAL, flag TEXT,
            canonical_id TEXT, original_name TEXT, unresolved TEXT);
        INSERT INTO blood_test_reports VALUES
            (1,'alice@example.com',1,'2026-01-01','Acme','r1.pdf','2026-01-01'),
            (2,'alice@example.com',1,'2026-06-01','Acme','r2.pdf','2026-06-01');
        -- Someone else's draw, to prove the tools can't reach it.
        INSERT INTO blood_test_reports VALUES
            (3,'someone@else.com',99,'2026-07-01','Acme','r3.pdf','2026-07-01');
        INSERT INTO blood_test_results VALUES
            (99,3,'RDW','Haematology',99.9,'%',11.5,14.5,'H',NULL,NULL,NULL);
        INSERT INTO blood_test_results VALUES
            (1,1,'RDW','Haematology',12.3,'%',11.5,14.5,NULL,NULL,NULL,NULL),
            (2,1,'Albumin','Liver',38,'g/L',35,50,'L',NULL,NULL,NULL),
            (3,2,'RDW','Haematology',13.1,'%',11.5,14.5,NULL,NULL,NULL,NULL),
            (4,2,'Glucose (Random)','Metabolic',9.9,'mmol/L',3.9,5.8,'H',NULL,NULL,NULL);
        -- m162: '<' for a result printed "<5", stored as 5.
        ALTER TABLE blood_test_results ADD COLUMN value_comparator TEXT;
        -- m176: the lab marked it critical (HUD-95).
        ALTER TABLE blood_test_results ADD COLUMN flag_critical BOOLEAN;
        """
    )
    for t, cols in _OTHER_TABLES.items():
        conn.execute(f"CREATE TABLE {t} ({cols})")
    return conn


def _patch(conn):
    D.get_db = lambda: conn  # noqa: E731 — tools call get_db() internally
    # Tools read their caller from a ContextVar the transport sets, and
    # raise without one. No transport here, so bind a caller.
    D.set_caller_email(ME, ME_ID)


def test_get_latest_blood_test():
    _patch(_seed())
    out = json.loads(D.get_latest_blood_test())
    assert out["report"]["test_date"] == "2026-06-01"   # most recent
    assert out["total_biomarkers"] == 2                  # report 2 has 2 rows
    # HUD-340: the draw date and whether it is too old to call current.
    f = out["freshness"]
    assert f["last_measured"] == "2026-06-01" and f["out_of_date_after_days"] == 365
    assert isinstance(f["out_of_date"], bool) and f["days_ago"] >= 0


def test_get_blood_test_results():
    _patch(_seed())
    out = json.loads(D.get_blood_test_results())
    assert len(out) == 4
    assert {r["biomarker_name"] for r in out} >= {"RDW", "Albumin"}
    # reference_low/high are the real columns
    rdw = next(r for r in out if r["biomarker_name"] == "RDW")
    assert rdw["reference_low"] == 11.5 and rdw["unit"] == "%"


def test_get_biomarker_trend():
    _patch(_seed())
    out = json.loads(D.get_biomarker_trend("RDW"))
    assert len(out) == 2 and out[0]["test_date"] <= out[1]["test_date"]


def _seed_with_unresolved():
    """The fixture plus an Albumin stored as printed (no unit): HUD-28."""
    conn = _seed()
    conn.execute("INSERT INTO blood_test_results VALUES "
                 "(5,2,'Albumin','Liver',4.1,NULL,NULL,NULL,NULL,NULL,'Albumin','unit missing',NULL,NULL)")
    return conn


def test_trend_never_mixes_a_row_stored_as_printed():
    _patch(_seed_with_unresolved())
    out = json.loads(D.get_biomarker_trend("Albumin"))
    assert [r["value"] for r in out] == [38], out
    # Asked for by a name only it carries, it comes back alone and marked.
    conn = _seed()
    conn.execute("INSERT INTO blood_test_results VALUES "
                 "(6,2,'Vitamin D','Vitamins',30,NULL,NULL,NULL,NULL,NULL,'Vitamin D','unit missing',NULL,NULL)")
    _patch(conn)
    out = json.loads(D.get_biomarker_trend("Vitamin D"))
    assert len(out) == 1 and out[0]["unresolved"] == "unit missing", out


def test_results_carry_the_unresolved_reason():
    _patch(_seed_with_unresolved())
    out = json.loads(D.get_blood_test_results())
    marked = [r for r in out if r["unresolved"]]
    assert len(marked) == 1 and marked[0]["value"] == 4.1, out
    _patch(_seed_with_unresolved())  # each tool closes its connection
    latest = json.loads(D.get_latest_blood_test())
    rows = [r for rs in latest["results_by_category"].values() for r in rs]
    assert all("unresolved" in r for r in rows), rows


def test_list_biomarkers_keeps_a_printed_row_apart():
    _patch(_seed_with_unresolved())
    out = json.loads(D.list_biomarkers())
    albumin = [r for r in out if r["biomarker_name"] == "Albumin"]
    assert len(albumin) == 2 and sorted(r["test_count"] for r in albumin) == [1, 1], albumin


def test_get_flagged_blood_results():
    _patch(_seed())
    out = json.loads(D.get_flagged_blood_results())
    flags = {r["biomarker_name"]: r["flag"] for r in out}
    assert flags == {"Albumin": "L", "Glucose (Random)": "H"}


def _seed_hud81():
    """The fixture plus a CRP printed "<0.3" and a result the lab flagged 'A'."""
    conn = _seed()
    conn.execute("INSERT INTO blood_test_results VALUES "
                 "(7,2,'CRP','Inflammation',0.3,'mg/L',0,5,NULL,'c_reactive_protein','CRP',NULL,'<',NULL)")
    conn.execute("INSERT INTO blood_test_results VALUES "
                 "(8,2,'Potassium','Electrolytes',5.0,'mmol/L',3.5,5.1,'A','potassium','Potassium',NULL,NULL,NULL)")
    return conn


def test_summary_counts_abnormal_apart():
    """HUD-81: 'A' is counted on its own; high and low are unchanged."""
    _patch(_seed_hud81())
    out = json.loads(D.get_blood_test_summary())
    assert (out["high_count"], out["low_count"], out["abnormal_count"]) == (1, 1, 1), out
    _patch(_seed())
    assert json.loads(D.get_blood_test_summary())["abnormal_count"] == 0


def test_value_comparator_is_exposed():
    """HUD-81: "<0.3" reaches the AI as 0.3 with '<', in every result tool."""
    def crp(rows):
        return next(r for r in rows if r["biomarker_name"] == "CRP")
    _patch(_seed_hud81())
    assert crp(json.loads(D.get_blood_test_results()))["value_comparator"] == "<"
    _patch(_seed_hud81())
    latest = json.loads(D.get_latest_blood_test())
    rows = [r for rs in latest["results_by_category"].values() for r in rs]
    assert crp(rows)["value_comparator"] == "<" and all("value_comparator" in r for r in rows)
    _patch(_seed_hud81())
    out = json.loads(D.get_biomarker_trend("CRP"))
    assert out and all("value_comparator" in r for r in out), out
    assert [r["value_comparator"] for r in out if r["value"] == 0.3] == ["<"], out
    _patch(_seed_hud81())
    flagged = json.loads(D.get_flagged_blood_results("A"))
    assert [(r["biomarker_name"], r["flag"]) for r in flagged] == [("Potassium", "A")], flagged
    assert "value_comparator" in flagged[0]
    # The fields that were there are all still there.
    _patch(_seed_hud81())
    r = crp(json.loads(D.get_blood_test_results()))
    assert {"biomarker_name", "biomarker_category", "value", "unit", "reference_low",
            "reference_high", "flag", "test_date", "unresolved"} <= set(r), r


def _seed_hud95():
    """The HUD-81 fixture plus a calcium the lab marked critical low, and the
    'A' potassium marked critical too."""
    conn = _seed_hud81()
    conn.execute("INSERT INTO blood_test_results VALUES "
                 "(9,2,'Calcium','Electrolytes',6.4,'mg/dL',8.7,10.2,'L','calcium','Calcium',NULL,NULL,1)")
    conn.execute("UPDATE blood_test_results SET flag_critical = 1 WHERE id = 8")
    return conn


def test_critical_is_exposed_and_counted():
    """HUD-95: every result tool says `critical`, a boolean; the summary
    counts critical results (also counted under their H, L or A)."""
    _patch(_seed_hud95())
    out = json.loads(D.get_blood_test_summary())
    assert out["critical_count"] == 2, out
    assert (out["high_count"], out["low_count"], out["abnormal_count"]) == (1, 2, 1), out
    _patch(_seed())
    assert json.loads(D.get_blood_test_summary())["critical_count"] == 0
    _patch(_seed_hud95())
    rows = json.loads(D.get_blood_test_results())
    crit = {r["biomarker_name"]: r["critical"] for r in rows}
    assert crit["Calcium"] is True and crit["Potassium"] is True and crit["RDW"] is False, crit
    assert all(type(r["critical"]) is bool for r in rows), rows
    _patch(_seed_hud95())
    flagged = json.loads(D.get_flagged_blood_results())
    assert {r["biomarker_name"] for r in flagged if r["critical"]} == {"Calcium", "Potassium"}, flagged
    _patch(_seed_hud95())
    latest = json.loads(D.get_latest_blood_test())
    rows = [r for rs in latest["results_by_category"].values() for r in rs]
    assert all(type(r["critical"]) is bool for r in rows) and any(r["critical"] for r in rows), rows
    _patch(_seed_hud95())
    trend = json.loads(D.get_biomarker_trend("Calcium"))
    assert [r["critical"] for r in trend] == [True], trend
    _patch(_seed_hud81())  # NULL reads as false
    assert not any(r["critical"] for r in json.loads(D.get_blood_test_results()))


def test_get_database_stats():
    _patch(_seed())
    out = json.loads(D.get_database_stats())
    assert out["blood_test_reports"] == 2
    assert out["blood_test_biomarkers"] == 3   # distinct: RDW, Albumin, Glucose (Random)
    assert out["blood_test_flagged"] == 2


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  ok   {t.__name__}")
        except Exception as e:
            failed += 1
            print(f"  FAIL {t.__name__}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
