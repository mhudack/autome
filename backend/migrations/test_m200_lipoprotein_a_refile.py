#!/usr/bin/env python3
"""m200 (HUD-122), on an in-memory SQLite copy of the tables it reads:
apo(a) results filed as ApoA1 are re-filed as Lp(a) in the unit the lab
printed; Alderley's "Apolipoprotein A" (ApoA1, g/L) is left alone.

    .venv/bin/python backend/migrations/test_m200_lipoprotein_a_refile.py
"""

from __future__ import annotations

import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from backend.migrations import m200_lipoprotein_a_refile as M  # noqa: E402

_fails: list[str] = []


def check(name: str, ok: bool, detail=None) -> None:
    print(f"  {'ok  ' if ok else 'FAIL'} {name}" + ("" if ok or detail is None else f": {detail!r}"))
    if not ok:
        _fails.append(name)


def _db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE biomarker_registry (canonical_id TEXT PRIMARY KEY, display_name TEXT,
            loinc_code TEXT, canonical_unit TEXT, category TEXT);
        CREATE TABLE biomarker_aliases (raw_name TEXT PRIMARY KEY, canonical_id TEXT, match_type TEXT,
            notes TEXT);
        CREATE TABLE biomarker_review_queue (raw_name TEXT PRIMARY KEY, seen_count INTEGER DEFAULT 1,
            status TEXT, suggested_canonical_id TEXT);
        CREATE TABLE blood_test_results (id INTEGER PRIMARY KEY, biomarker_name TEXT,
            biomarker_category TEXT, value REAL, unit TEXT, reference_low REAL, reference_high REAL,
            canonical_id TEXT, original_name TEXT, original_unit TEXT, original_value REAL,
            unresolved TEXT, unit_inferred BOOLEAN);
    """)
    rows = [
        # Synthetic ApoA1 control should retain its units and value.
        (49, "Apolipoprotein A1", "Lipids", 1.50, "g/L", 1.0, 2.0, "apolipoprotein_a1",
         "Apolipoprotein A", "g/L", 1.50, None, 0),
        # apo(a) in mg/dL, converted as ApoA1 (x0.01) under the old mapping.
        (50, "Apolipoprotein A1", "Lipids", 0.42, "g/L", None, 0.3, "apolipoprotein_a1",
         "Apolipoprotein (a)", "mg/dL", 42.0, None, 0),
        # apo(a) in nmol/L: no conversion, but the wrong analyte.
        (51, "Apolipoprotein A1", "Lipids", 120.0, "nmol/L", None, 75.0, "apolipoprotein_a1",
         "Apo(a)", "nmol/L", 120.0, None, 0),
        # Lp(a) never resolved.
        (52, "Lp(a)", "Other", 88.0, "nmol/L", None, 75.0, None, None, None, None, None, 0),
        # Lp(a) with no unit: stays unresolved.
        (53, "Lp(a)", "Other", 30.0, None, None, None, None, None, None, None, None, 0),
        # Stored as printed: never touched.
        (54, "Apolipoprotein (a)", "Other", 9.0, "mg/dL", None, None, "apolipoprotein_a1",
         "Apolipoprotein (a)", "mg/dL", 9.0, "no_unit", 0),
        # Inferred unit: left alone.
        (55, "Apolipoprotein A1", "Lipids", 0.2, "g/L", None, None, "apolipoprotein_a1",
         "Apolipoprotein (a)", None, 20.0, None, 1),
    ]
    conn.executemany("INSERT INTO blood_test_results VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    conn.execute("INSERT INTO biomarker_aliases VALUES ('apolipoprotein ( a )', 'apolipoprotein_a1', "
                 "'normalized', NULL)")
    conn.execute("INSERT INTO biomarker_aliases VALUES ('apo a', 'apolipoprotein_a1', 'normalized', NULL)")
    conn.execute("INSERT INTO biomarker_aliases VALUES ('apo(a)', 'apolipoprotein_a1', 'manual', NULL)")
    conn.execute("INSERT INTO biomarker_aliases VALUES ('lp(a) cholesterol', 'apolipoprotein_a1', 'manual', NULL)")
    conn.execute("INSERT INTO biomarker_review_queue VALUES ('lipoprotein (a)', 2, 'pending', NULL)")
    conn.commit()
    return conn


def _row(conn, i):
    return dict(conn.execute("SELECT * FROM blood_test_results WHERE id = ?", (i,)).fetchone())


def test_refile():
    conn = _db()
    M.migrate(conn)
    check("version 200", M.MIGRATION_VERSION == 200)
    r = _row(conn, 49)
    check("Alderley ApoA1 untouched", (r["canonical_id"], r["value"], r["unit"]) == ("apolipoprotein_a1", 1.50, "g/L"), r)
    r = _row(conn, 50)
    check("apo(a) mg/dL back in mg/dL as Lp(a) mass",
          (r["canonical_id"], r["value"], r["unit"], r["biomarker_name"]) ==
          ("lipoprotein_a_mass", 42.0, "mg/dL", "Lipoprotein(a) mass"), r)
    check("its range comes back with it", r["reference_high"] is not None and abs(r["reference_high"] - 30.0) < 1e-6, r)
    r = _row(conn, 51)
    check("apo(a) nmol/L is Lp(a)", (r["canonical_id"], r["value"], r["unit"], r["reference_high"]) ==
          ("lipoprotein_a", 120.0, "nmol/L", 75.0), r)
    r = _row(conn, 52)
    check("unresolved Lp(a) resolves", (r["canonical_id"], r["biomarker_name"], r["biomarker_category"],
                                        r["original_name"]) == ("lipoprotein_a", "Lipoprotein(a)", "Lipids", "Lp(a)"), r)
    check("Lp(a) with no unit stays unresolved", _row(conn, 53)["canonical_id"] is None)
    check("stored-as-printed row untouched", _row(conn, 54)["canonical_id"] == "apolipoprotein_a1")
    check("inferred-unit row untouched", _row(conn, 55)["value"] == 0.2)
    alias = lambda n: conn.execute("SELECT canonical_id FROM biomarker_aliases WHERE raw_name = ?", (n,)).fetchone()[0]  # noqa: E731
    check("learned apo(a) alias repointed", alias("apolipoprotein ( a )") == "lipoprotein_a")
    check("learned ApoA1 alias kept", alias("apo a") == "apolipoprotein_a1")
    check("manual apo(a) alias repointed", alias("apo(a)") == "lipoprotein_a")
    check("Lp(a) cholesterol alias not made Lp(a)", alias("lp(a) cholesterol") == "apolipoprotein_a1")
    check("seeded Lp(a) alias", alias("lp(a)") == "lipoprotein_a")
    q = conn.execute("SELECT status, suggested_canonical_id FROM biomarker_review_queue").fetchone()
    check("review queue cleared", tuple(q) == ("approved", "lipoprotein_a"), tuple(q))

    before = [dict(x) for x in conn.execute("SELECT * FROM blood_test_results ORDER BY id")]
    M.migrate(conn)
    after = [dict(x) for x in conn.execute("SELECT * FROM blood_test_results ORDER BY id")]
    check("idempotent", before == after)


def _run() -> int:
    try:
        test_refile()
    except Exception as e:  # an error is a failure, not a skip
        _fails.append(f"test_refile raised {type(e).__name__}: {e}")
        print(f"  FAIL {_fails[-1]}")
    print(f"\n{'FAILED: ' + ', '.join(_fails) if _fails else 'all passed'}")
    return 1 if _fails else 0


if __name__ == "__main__":
    sys.exit(_run())
