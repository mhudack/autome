#!/usr/bin/env python3
"""HUD-81, the follow-ups from HUD-28's final clinical review, upload side.

  * The lab's flag is read word by word: "Hemolyzed" is no H, "Critical
    High" is H, and nothing gets a direction from its first letter.
  * The upload response counts 'A' apart (abnormal_count), and flagged_count
    still counts every flag.
  * An 'A' result asks for its health action after the results are stored;
    a failure there never loses the upload.
  * Plain "Urea" in mg/dL with no printed range is stored as printed.
  * A post-load glucose is tagged post_load, never fasting.

`python backend/routers/test_blood_test_hud81.py`. No database and no Claude:
the upload harness from test_blood_test_upload.
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.routers import test_blood_test_upload as base  # noqa: E402
from backend.routers import upload as up  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


# --- 7. the lab's flag, by whole words ------------------------------------------

def test_lab_flag_words():
    f = up._lab_flag
    for printed, want in (
        ("H", "H"), ("L", "L"), ("HH", "H"), ("LL", "L"), ("High", "H"), ("LOW", "L"),
        ("Hi", "H"), ("Lo", "L"), ("High*", "H"), ("*L", "L"), ("(H)", "H"), ("[L]", "L"),
        ("CH", "H"), ("CL", "L"), ("Critical High", "H"), ("CRITICAL-LOW", "L"),
        ("Panic High", "H"), ("Alert Low", "L"), ("H (Critical)", "H"), ("Abnormal High", "H"),
        ("A", "A"), ("AA", "A"), ("Abnormal", "A"), ("ABN", "A"), ("Critical", "A"),
        ("Panic", "A"), ("*A", "A"), ("(A)", "A"), ("Alert", "A"),
        # Both directions at once: flagged, no direction.
        ("H L", "A"),
    ):
        check(f"lab flag: {printed!r} is {want}", f(printed) == want, f(printed))
    for printed in ("C", "c", "Hemolyzed", "HEMOLYSED", "Lipemic", "Hold", "Late", "Normal", "N", "Hx",
                    "Hemolyzed High", "LH", "HIGHER", "", "  ", "*", None, 3):
        check(f"lab flag: {printed!r} is none", f(printed) is None, f(printed))


def test_flag_of_never_takes_a_direction_from_a_first_letter():
    f = up._flag_of
    check("flag_of: 'Hemolyzed' in range is None", f(3.0, 2.0, 5.0, "Hemolyzed") is None)
    check("flag_of: 'Lipemic' with no range is None", f(3.0, None, None, "Lipemic") is None)
    check("flag_of: 'Hemolyzed' outside the range still gets the range's H",
          f(6.0, 2.0, 5.0, "Hemolyzed") == "H")
    check("flag_of: 'Critical High' in range is the lab's H", f(3.0, 2.0, 5.0, "Critical High") == "H")
    check("flag_of: 'Critical' in range is A", f(3.0, 2.0, 5.0, "Critical") == "A")


# --- 5. abnormal_count ------------------------------------------------------------

def test_abnormal_is_counted_apart():
    rows = base._rows(10)
    rows[0] = dict(rows[0], value=4.0, range_low=3.0, range_high=5.0, flag="A")       # A, in range
    rows[1] = dict(rows[1], value=1.4, range_low=1.0, range_high=2.0, flag="Critical")  # A
    rows[4] = dict(rows[4], value=9.0, range_low=0.4, range_high=4.0)                 # H from the range
    with base.harness(rows, layout="quest") as (conn, _):
        res = base.upload()
    check("abnormal: two A", res.abnormal_count == 2, res.abnormal_count)
    check("abnormal: flagged_count still counts every flag", res.flagged_count == 3, res.flagged_count)
    check("abnormal: the field is in the response", "abnormal_count" in res.model_dump())
    with base.harness(base._rows(10), layout="quest") as (conn, _):
        res = base.upload()
    check("abnormal: none is 0", res.abnormal_count == 0 and res.flagged_count == 0,
          (res.abnormal_count, res.flagged_count))


# --- 2. the health action ----------------------------------------------------------

def _action_reads(conn):
    return [(s, p) for s, p in conn.sql if "FROM blood_test_results" in s and "b.flag = 'A'" in s]


def test_an_a_result_asks_for_its_action_after_the_commit():
    rows = base._rows(10)
    rows[0] = dict(rows[0], flag="Panic")
    with base.harness(rows, layout="quest") as (conn, _):
        base.upload()
    reads = _action_reads(conn)
    check("action: the report's A results are read", len(reads) == 1, reads)
    check("action: for this person and this report", reads and reads[0][1] == (7, 42), reads)
    stmts = [s for s, _ in conn.sql]
    last_result = max(i for i, s in enumerate(stmts) if s.startswith("INSERT INTO blood_test_results"))
    check("action: after the results are written",
          reads and stmts.index(reads[0][0]) > last_result)
    with base.harness(base._rows(10), layout="quest") as (conn, _):
        base.upload()
    check("action: nothing flagged A, nothing read", not _action_reads(conn))


def test_an_action_failure_never_loses_the_upload():
    from backend.services import blood_flag_actions as bfa
    saved = bfa.sync_actions

    def boom(*a, **k):
        raise RuntimeError("check constraint")
    bfa.sync_actions = boom
    try:
        rows = base._rows(10)
        rows[0] = dict(rows[0], flag="A")
        with base.harness(rows, layout="quest") as (conn, _):
            res = base.upload()
        check("action failure: the upload still returns", res.report_id == 42 and res.abnormal_count == 1)
        check("action failure: rolled back", ("ROLLBACK", ()) in conn.sql)
    finally:
        bfa.sync_actions = saved


# --- 4. plain urea ------------------------------------------------------------------

def test_plain_urea_in_mg_dl_with_no_range_is_stored_as_printed():
    rows = base._rows(9) + [dict(name="Urea", value=30.0, unit="mg/dL")]
    with base.harness(rows, layout="quest") as (conn, _):
        base.upload()
    urea = next(r for r in base._result_rows(conn) if r["original_name"] == "Urea")
    check("urea: unresolved", urea["unresolved"] == "unit ambiguous", urea)
    check("urea: as printed", (urea["value"], urea["unit"], urea["canonical_id"]) == (30.0, "mg/dL", None), urea)
    rows = base._rows(9) + [dict(name="Urea", value=30.0, unit="mg/dL", range_low=15.0, range_high=45.0)]
    with base.harness(rows, layout="quest") as (conn, _):
        base.upload()
    urea = next(r for r in base._result_rows(conn) if r["original_name"] == "Urea")
    check("urea: with a urea range, converted", urea["unresolved"] is None and abs(urea["value"] - 4.995) < 0.01, urea)


# --- 3. post-load glucose -------------------------------------------------------------

def test_post_load_glucose_is_tagged_post_load():
    rows = base._rows(8) + [dict(name="Glucose 2hr Post Fasting", value=7.2, unit="mmol/L"),
                            dict(name="Glucose, Fasting", value=5.0, unit="mmol/L")]
    with base.harness(rows, layout="quest") as (conn, _):
        base.upload()
    by = {r["original_name"]: r for r in base._result_rows(conn)}
    check("post-load: tagged post_load", by["Glucose 2hr Post Fasting"]["sample_condition"] == "post_load",
          by["Glucose 2hr Post Fasting"])
    check("post-load: the fasting draw stays fasting", by["Glucose, Fasting"]["sample_condition"] == "fasting")


# --- 7. rule rows get the caps ------------------------------------------------------

def test_rule_row_past_the_cap_never_reaches_the_insert():
    rows = base._rows(9) + [dict(name="Ferritin", value=1e308, unit="ug/L")]
    with base.harness(rows, layout="quest") as (conn, _):
        base.upload()
    values = [r["value"] for r in base._result_rows(conn)]
    check("cap: 1e308 not inserted", all(abs(v) <= 1e7 for v in values), values)
    rows = base._rows(9) + [dict(name="Glucose", value=900.0, unit="mmol/L")]
    with base.harness(rows, layout="quest") as (conn, _):
        base.upload()
    g = [r for r in base._result_rows(conn) if r["original_value"] == 900.0]
    check("cap: an implausible rule row is stored as printed",
          g and g[0]["canonical_id"] is None and g[0]["unresolved"] == "value outside plausible range", g)


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        try:
            t()
        except Exception as e:
            import traceback
            traceback.print_exc()
            check(t.__name__, False, f"{type(e).__name__}: {e}")
    print(f"\n{'FAILED: ' + ', '.join(failures) if failures else 'all passed'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
