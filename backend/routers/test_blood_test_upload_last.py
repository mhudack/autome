#!/usr/bin/env python3
"""HUD-28, the last backend round: the physician, security, PM and QA checks.

  * The AI read returns each value and name exactly as printed, so "<5 mg/L"
    keeps its comparator all the way to value_comparator.
  * The stored flag falls back to the lab's own, directionless 'A' included,
    and a censored value the range can't place keeps the lab's flag.
  * A partial rule parse (only unread lines wrong, coverage >= 90%) is stored
    when the AI read can't be used, with partial and dropped_count set.
  * Claude's availability is checked before rendering.
  * A busy refusal doesn't use up an hourly upload.
  * phenoage_missing names date_of_birth when that is what's missing.

`python backend/routers/test_blood_test_upload_last.py`. No database and no
Claude: the upload harness from test_blood_test_upload.
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.middleware import rate_limit  # noqa: E402
from backend.routers import test_blood_test_upload as base  # noqa: E402
from backend.routers import upload as up  # noqa: E402
from backend.services import pdf_sandbox as ps  # noqa: E402
from backend.services.claude_channel import ClaudeBusy  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


def _code(err):
    return getattr(err, "code", None)


# --- 1. censored values and names, as printed ----------------------------------

def test_prompt_asks_for_values_and_names_as_printed():
    p = up._VISION_BIOMARKER_PROMPT
    check("prompt: value is a string as printed", '"value": string' in p and '"value": number' not in p)
    check("prompt: comparators are kept", all(c in p for c in ('"<5"', "<", ">", "≤", "≥")))
    check("prompt: names verbatim", "verbatim" in p and "exactly as the report prints it" in p)
    for q in ("(Random)", "Fasting", "BUN", "Urea Nitrogen"):
        check(f"prompt: qualifier example {q!r}", q in p)
    check("prompt: never normalized or translated", "normalize" in p and "translate" in p)


def test_ai_censored_value_keeps_its_comparator():
    ai = base._rows(10) + [
        dict(name="C-Reactive Protein", value="<5", unit="mg/L", range_high=10.0),
        dict(name="eGFR", value=">90", unit="mL/min/1.73m2"),
        dict(name="Ferritin", value="≥ 2000", unit="ug/L"),
    ]
    with base.harness([], ai) as (conn, _):
        res = base.upload()
    rows = {r["original_name"]: r for r in base._result_rows(conn)}
    crp = rows.get("CRP") or rows.get("C-Reactive Protein")
    check("censored: '<5' stored as 5 with '<'",
          crp is not None and crp["value"] == 5.0 and crp["value_comparator"] == "<", crp)
    check("censored: '>90' stored with '>'", rows["eGFR"]["value_comparator"] == ">", rows["eGFR"])
    fer = [r for r in base._result_rows(conn) if r["canonical_id"] == "ferritin" and r["value"] == 2000.0]
    check("censored: '≥ 2000' stored with '>='", fer and fer[0]["value_comparator"] == ">=", fer)
    check("censored: a plain number has none",
          rows["Sodium"]["value_comparator"] is None, rows["Sodium"])
    check("censored: nothing dropped", res.dropped_count == 0, res.dropped_names)


def test_ai_name_qualifier_reaches_sample_condition():
    ai = base._rows(10) + [dict(name="Glucose Non-Fasting", value=6.1, unit="mmol/L"),
                           dict(name="Insulin, Fasting", value=6.0, unit="mIU/L")]
    with base.harness([], ai) as (conn, _):
        base.upload()
    rows = {r["original_name"]: r for r in base._result_rows(conn)}
    check("names: the non-fasting state is stored",
          rows["Glucose Non-Fasting"]["sample_condition"] == "non_fasting", rows["Glucose Non-Fasting"])
    check("names: insulin, fasting resolves to insulin, fasting",
          rows["Insulin, Fasting"]["canonical_id"] == "insulin"
          and rows["Insulin, Fasting"]["sample_condition"] == "fasting", rows["Insulin, Fasting"])


def test_plain_urea_with_a_bun_range_is_stored_as_bun():
    rows_in = base._rows(10) + [
        dict(name="Urea", value=14.0, unit="mg/dL", range_low=6.0, range_high=20.0),
    ]
    with base.harness([], rows_in) as (conn, _):
        base.upload()
    urea = next(r for r in base._result_rows(conn) if r["original_name"] == "Urea")
    check("urea: BUN-scale range converts at x0.357", abs(urea["value"] - 4.998) < 0.01, urea)
    check("urea: the range with it", abs(urea["reference_high"] - 7.14) < 0.01
          and abs(urea["reference_low"] - 2.142) < 0.01, urea)
    rows_in[-1] = dict(name="Urea", value=30.0, unit="mg/dL", range_low=15.0, range_high=45.0)
    with base.harness([], rows_in) as (conn, _):
        base.upload()
    urea = next(r for r in base._result_rows(conn) if r["original_name"] == "Urea")
    check("urea: urea-scale range converts at x0.1665", abs(urea["value"] - 4.995) < 0.01, urea)


# --- 2. flags ------------------------------------------------------------------

def test_flag_of():
    f = up._flag_of
    check("flag: the lab's H wins", f(1.0, 2.0, 5.0, "H") == "H")
    check("flag: range H", f(6.0, 2.0, 5.0, None) == "H")
    check("flag: range L", f(1.0, 2.0, 5.0, None) == "L")
    check("flag: in range, no lab flag", f(3.0, 2.0, 5.0, None) is None)
    check("flag: in range, the lab's A is kept", f(3.0, 2.0, 5.0, "A") == "A")
    check("flag: no range, the lab's A is kept", f(3.0, None, None, "A") == "A")
    for word in ("Abnormal", "CRITICAL", "Panic", "*A", "(A)", "AA"):
        check(f"flag: {word!r} is A", f(3.0, 2.0, 5.0, word) == "A", f(3.0, 2.0, 5.0, word))
    check("flag: 'HH' is H", f(3.0, 2.0, 5.0, "HH") == "H")
    check("flag: 'Low' is L", f(3.0, 2.0, 5.0, "Low") == "L")
    check("flag: a range direction beats the lab's A", f(6.0, 2.0, 5.0, "A") == "H")
    check("flag: unknown word in range is None", f(3.0, 2.0, 5.0, "N") is None)
    # Censored values.
    check("flag: '>2000' against a high of 3000 derives nothing", f(2000, None, 3000, None, ">") is None)
    check("flag: '>2000' against 3000 keeps the lab's A", f(2000, None, 3000, "A", ">") == "A")
    check("flag: '>2000' against 3000 keeps the lab's H", f(2000, None, 3000, "H", ">") == "H")
    check("flag: '>2000' against a high of 1000 is H", f(2000, None, 1000, None, ">") == "H")
    check("flag: '>3000' against a high of 3000 is H", f(3000, None, 3000, None, ">") == "H")
    check("flag: '>=3000' against a high of 3000 can't say", f(3000, None, 3000, None, ">=") is None)
    check("flag: '<5' against a low of 10 is L", f(5, 10, 40, None, "<") == "L")
    check("flag: '<5' against 3-10 can't say", f(5, 3, 10, None, "<") is None)
    check("flag: '<5' against 3-10 keeps the lab's L", f(5, 3, 10, "L", "<") == "L")
    check("flag: '<0.3' against 0-3 is in range", f(0.3, 0.0, 3.0, None, "<") is None)
    check("flag: '<10' against a high of 3 can't say", f(10, None, 3, None, "<") is None)
    check("flag: '>90' against a low of 60 is in range", f(90, 60, None, None, ">") is None)


def test_lab_a_flag_is_stored_and_listed():
    rows = base._rows(10)
    rows[0] = dict(rows[0], value=4.0, range_low=3.0, range_high=5.0, flag="A")
    rows[1] = dict(rows[1], value=1.4, range_low=1.0, range_high=2.0, flag="A")
    with base.harness(rows, layout="quest") as (conn, _):
        res = base.upload()
    stored = {r["original_name"]: r["flag"] for r in base._result_rows(conn)}
    check("flag: the lab's A in range is stored", stored["Total Cholesterol"] == "A", stored)
    check("flag: and shown", any(m.flag == "A" for m in res.results), [m.flag for m in res.results])
    check("flag: and counted", res.flagged_count == 2, res.flagged_count)


def test_censored_ai_value_does_not_derive_a_flag():
    ai = base._rows(10) + [dict(name="Ferritin", value=">2000", unit="ug/L", range_high=3000.0),
                           dict(name="Vitamin B12", value=">2000", unit="pg/mL",
                                range_low=200.0, range_high=1100.0)]
    with base.harness([], ai) as (conn, _):
        base.upload()
    rows = [r for r in base._result_rows(conn) if r["value_comparator"] == ">"]
    fer = next(r for r in rows if r["canonical_id"] == "ferritin")
    b12 = next(r for r in rows if r["canonical_id"] == "vitamin_b12")
    check("flag: '>2000' under a high of 3000 is not flagged", fer["flag"] is None, fer)
    check("flag: '>2000' over a high of 1100 is H", b12["flag"] == "H", b12)


# --- 3. partial reports ---------------------------------------------------------

def _many(n):
    rows = []
    while len(rows) < n:
        rows += base._rows(10)
    return rows[:n]


def test_partial_report_without_claude_is_stored():
    # 95 parsed, 10 unread: 90.5% coverage, and 10 > 9.5 makes the parse wrong.
    with base.harness(_many(95), base._rows(10), layout="quest", unparsed_rows=10,
                      claude_unavailable="ai_not_connected") as (conn, _):
        res = base.upload()
    check("partial: stored as rules", res.parser == "rules", res.parser)
    check("partial: flagged partial", res.partial is True)
    check("partial: the unread count is dropped_count", res.dropped_count == 10, res.dropped_count)
    check("partial: no names", res.dropped_names == [])
    check("partial: every parsed row stored", len(base._result_rows(conn)) == 95)
    check("partial: no render, no AI read", not conn.renders and not conn.vision_calls,
          (conn.renders, conn.vision_calls))


def test_partial_report_over_the_ai_page_cap_is_stored():
    cap = ps.PdfRefused("This PDF has 15 pages. Claude can read up to 10. Upload only the pages "
                        "with your results.", kind="too_many_pages_to_read", pages=15)
    with base.harness(_many(95), base._rows(10), layout="quest", unparsed_rows=10,
                      render_raises=cap) as (conn, _):
        res = base.upload()
    check("partial: a 15-page report over the cap is stored", res.partial and res.parser == "rules",
          (res.partial, res.parser))
    check("partial: dropped_count", res.dropped_count == 10, res.dropped_count)
    # The same PDF without coverage: refused with the page copy.
    with base.harness(_many(40), base._rows(10), layout="quest", unparsed_rows=10,
                      render_raises=cap) as (conn, _):
        err = base.upload_error()
    check("partial: 80% coverage over the cap is refused", _code(err) == "too_complex"
          and "Claude can read up to 10" in err.detail, err)
    check("partial: nothing stored", not conn.inserts("blood_test_reports"))


def test_partial_report_when_claude_is_busy_is_stored():
    with base.harness(_many(95), base._rows(10), layout="quest", unparsed_rows=10,
                      vision_raises=ClaudeBusy("busy")) as (conn, _):
        res = base.upload()
    check("partial: Claude busy, stored", res.partial and res.dropped_count == 10, res)
    with base.harness(_many(95), base._rows(10), layout="quest", unparsed_rows=10,
                      claude_unavailable="reader_unavailable") as (conn, _):
        res = base.upload()
    check("partial: reader unavailable, stored", res.partial and res.dropped_count == 10, res)


def test_low_coverage_without_claude_is_refused():
    # 40 parsed, 10 unread: 80%.
    with base.harness(_many(40), base._rows(10), layout="quest", unparsed_rows=10,
                      claude_unavailable="ai_not_connected") as (conn, _):
        err = base.upload_error()
    check("partial: 80% coverage is refused as now", _code(err) == "ai_not_connected"
          and err.status_code == 409, err)
    check("partial: nothing stored", not conn.inserts("blood_test_reports"))
    check("partial: told before any render", not conn.renders, conn.renders)


def test_another_problem_is_refused_whatever_the_coverage():
    # Thin and not corpus-checked, plus unread lines: not only unparsed.
    with base.harness(base._rows(5), base._rows(10), layout="alderley", unparsed_rows=3,
                      claude_unavailable="ai_not_connected") as (conn, _):
        err = base.upload_error()
    check("partial: a thin parse with unread lines is refused", _code(err) == "ai_not_connected", err)
    rows = [dict(r, name=r["name"] + " 310 U/L") for r in _many(95)]
    with base.harness(rows, base._rows(10), layout="quest", unparsed_rows=10,
                      claude_unavailable="ai_not_connected") as (conn, _):
        err = base.upload_error()
    check("partial: mangled names plus unread lines are refused", _code(err) == "ai_not_connected", err)
    check("partial: helper", not up._partial_parse_storable(["unparsed", "mangled"], 95, 10)
          and up._partial_parse_storable(["unparsed"], 90, 10)
          and not up._partial_parse_storable(["unparsed"], 89, 10)
          and not up._partial_parse_storable(["empty"], 0, 10))


def test_claude_connected_goes_to_the_ai_as_now():
    with base.harness(_many(95), _many(110), layout="quest", unparsed_rows=10) as (conn, _):
        res = base.upload()
    check("partial: with Claude and <= 10 pages, the AI reads it", conn.vision_calls and res.parser == "ai",
          (conn.vision_calls, res.parser))
    check("partial: not partial", res.partial is False)
    check("partial: status checked before the render", conn.status_calls == [base.FakeUser.user_id])


def test_no_claude_is_said_before_the_page_cap():
    cap = ps.PdfRefused("15 pages", kind="too_many_pages_to_read", pages=15)
    with base.harness([], base._rows(10), render_raises=cap,
                      claude_unavailable="ai_not_connected") as (conn, _):
        err = base.upload_error()
    check("order: not connected comes first", _code(err) == "ai_not_connected", err)
    check("order: nothing rendered", not conn.renders, conn.renders)


def test_a_normal_rules_upload_is_not_partial():
    with base.harness(base._rows(10), layout="quest") as (conn, _):
        res = base.upload()
    check("partial: default False", res.partial is False and res.dropped_count == 0)
    check("partial: no status check when the parse is fine", not conn.status_calls)


def test_an_accepted_parse_with_unread_lines_says_so():
    # 40 parsed, 2 unread passes the coverage check (2 <= max(2, 4)), so the
    # rules parse is stored as is; its 2 unread lines must still be reported.
    with base.harness(_many(40), layout="quest", unparsed_rows=2) as (conn, _):
        res = base.upload()
    check("unread: stored as rules", res.parser == "rules", res.parser)
    check("unread: reported", res.partial is True and res.dropped_count == 2,
          (res.partial, res.dropped_count))
    check("unread: no AI read", not conn.vision_calls)
    sql, params = conn.inserts("blood_test_reports")[0]
    # The fake connection answers every column probe, so m163 reads as present.
    check("unread: stored on the report (m163)", "unread_count" in sql and params[-1] == 2,
          (sql, params))


def test_status_check_maps_to_codes():
    from backend.services import claude_tenants as ct
    from backend.services import claude_extract as cx
    saved = (ct.status, cx._operator)
    try:
        ct.status = lambda uid: {"connected": False}
        cx._operator = lambda uid: False
        check("status: not connected", up._claude_unavailable_sync(7) == "ai_not_connected")
        cx._operator = lambda uid: True
        check("status: an operator without fallback is the server's problem",
              up._claude_unavailable_sync(7) == "reader_unavailable")
        ct.status = lambda uid: {"connected": True, "method": "shared"}
        check("status: connected", up._claude_unavailable_sync(7) is None)

        def down(uid):
            raise ct.TenantBrokerUnavailable("no socket")
        ct.status = down
        check("status: broker down", up._claude_unavailable_sync(7) == "reader_unavailable")

        def odd(uid):
            raise ValueError("bad json")
        ct.status = odd
        check("status: an odd failure lets the read decide", up._claude_unavailable_sync(7) is None)
    finally:
        ct.status, cx._operator = saved


# --- 4. busy before the hourly limit ----------------------------------------------

def test_busy_does_not_use_an_hourly_upload():
    key = (f"user:{base.FakeUser.user_id}", "/api/upload/blood-test")
    with base.harness([], base._rows(10)) as (conn, _):
        up._BLOOD_TEST_IN_FLIGHT.add(base.FakeUser.user_id)
        try:
            errs = [base.upload_error() for _ in range(15)]
        finally:
            up._BLOOD_TEST_IN_FLIGHT.discard(base.FakeUser.user_id)
        check("N3: every one is busy", all(_code(e) == "busy" for e in errs), [_code(e) for e in errs])
        check("N3: none counted against the hour", key not in rate_limit._counter._hits,
              rate_limit._counter._hits.get(key))
        res = base.upload()
    check("N3: the next upload goes through", res.biomarkers_count == 10)


# --- 5. phenoage_missing ---------------------------------------------------------

def test_phenoage_missing_names_date_of_birth():
    from backend.routers import phenoage as PA
    saved = PA.compute_and_store
    try:
        PA.compute_and_store = lambda conn, uid: {"available": False, "missing": [], "dob_missing": True}
        with base.harness(base._rows(10), layout="quest") as (conn, _):
            res = base.upload()
        check("phenoage: only the DOB missing", res.phenoage_missing == ["date_of_birth"], res.phenoage_missing)
        PA.compute_and_store = lambda conn, uid: {"available": False, "missing": ["albumin"],
                                                  "dob_missing": True}
        with base.harness(base._rows(10), layout="quest") as (conn, _):
            res = base.upload()
        check("phenoage: markers and the DOB", res.phenoage_missing == ["albumin", "date_of_birth"],
              res.phenoage_missing)
        PA.compute_and_store = lambda conn, uid: {"available": False, "missing": ["albumin"],
                                                  "dob_missing": False}
        with base.harness(base._rows(10), layout="quest") as (conn, _):
            res = base.upload()
        check("phenoage: DOB set, not named", res.phenoage_missing == ["albumin"], res.phenoage_missing)
    finally:
        PA.compute_and_store = saved
    # The gap engine is what says so: it reports dob_missing for PhenoAge.
    from backend.services import gap_engine
    check("phenoage: PhenoAge requires a DOB", gap_engine.FEATURE_PANELS["biological_age"].get("requires_dob"))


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
