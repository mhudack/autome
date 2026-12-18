#!/usr/bin/env python3
"""HUD-95, the upload side: a result the lab marked critical keeps that mark.

  * "HH", "Critical Low", "Panic" are critical beside their direction; a
    plain H, "Abnormal", "Alert" and a word that isn't a flag are not.
  * The rule parser's row["critical"] and the AI read's "critical" (only a
    JSON true) reach the insert as flag_critical.
  * A critical result with no direction and no range to give it one is 'A'.
  * critical_count and each result's `critical` are in the response, and
    flagged_count and abnormal_count are unchanged.
  * A critical H asks for the health action, as an 'A' does.

`python backend/routers/test_blood_test_hud95.py`. No database and no Claude:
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


def test_lab_flag_critical_words():
    f = up._lab_flag_critical
    for printed in ("HH", "LL", "AA", "CH", "CL", "*HH", "(LL)", "Critical", "CRIT", "Panic",
                    "Critical High", "PANIC-LOW", "H (Critical)", "Critical Abnormal"):
        check(f"critical: {printed!r}", f(printed) is True)
    for printed in ("H", "L", "A", "High", "*H", "(L)", "Abnormal", "Alert", "Alert High",
                    "Hemolyzed Critical", "Critical Hemolyzed", "", None, 3):
        check(f"not critical: {printed!r}", f(printed) is False)


def test_the_prompt_asks_for_the_lab_s_own_mark():
    p = up._VISION_BIOMARKER_PROMPT
    check("prompt: has a critical field", '"critical": true | false' in p)
    check("prompt: only when the report marks it", "ONLY if the report itself marks" in p)
    check("prompt: never inferred", "Never infer it from the value" in p)


def _by_name(conn):
    return {r["original_name"]: r for r in base._result_rows(conn)}


def test_rule_rows_carry_critical_to_the_insert():
    rows = base._rows(10)
    rows[9] = dict(rows[9], value=6.8, range_low=3.5, range_high=5.3, flag="H", critical=True)  # potassium HH
    rows[8] = dict(rows[8], value=150, range_low=135, range_high=145, flag="H")                 # sodium H
    rows[7] = dict(rows[7], value=5.0, flag="Critical")                                         # as printed, no range
    with base.harness(rows, layout="quest") as (conn, _):
        res = base.upload()
    by = _by_name(conn)
    check("rule: potassium flag_critical", by["Potassium"]["flag_critical"] is True, by["Potassium"])
    check("rule: potassium keeps H", by["Potassium"]["flag"] == "H")
    check("rule: sodium is not critical", by["Sodium"]["flag_critical"] is False)
    check("rule: a printed 'Critical' is critical A", (by["Glucose"]["flag"], by["Glucose"]["flag_critical"]) == ("A", True),
          by["Glucose"])
    check("rule: the rest are not critical",
          sum(1 for r in by.values() if r["flag_critical"]) == 2, [r["flag_critical"] for r in by.values()])
    check("response: critical_count", res.critical_count == 2, res.critical_count)
    check("response: flagged_count unchanged", res.flagged_count == 3, res.flagged_count)
    check("response: abnormal_count unchanged", res.abnormal_count == 1, res.abnormal_count)
    crit = {m.name: m.critical for m in res.results}
    check("response: each result says critical", crit.get("Potassium") is True and crit.get("Sodium") is False, crit)
    check("response: critical is in the dump", "critical" in res.model_dump()["results"][0]
          and "critical_count" in res.model_dump())


def test_ai_rows_carry_critical_only_as_json_true():
    ai = base._rows(10)
    ai[9] = dict(ai[9], value=6.8, range_low=3.5, range_high=5.3, flag="H", critical=True)
    ai[8] = dict(ai[8], value=150, range_low=135, range_high=145, flag="H", critical="true")
    ai[7] = dict(ai[7], value=5.0, flag=None, critical=1)
    ai[6] = dict(ai[6], value=120, flag=None, critical=True)   # critical, no flag, no range
    with base.harness([], ai) as (conn, _):
        res = base.upload()
    by = _by_name(conn)
    check("ai: true is critical", by["Potassium"]["flag_critical"] is True, by.get("Potassium"))
    check("ai: the string 'true' is not", by["Sodium"]["flag_critical"] is False)
    check("ai: 1 is not", by["Glucose"]["flag_critical"] is False)
    check("ai: critical with no flag is A", (by["Ferritin"]["flag"], by["Ferritin"]["flag_critical"]) == ("A", True),
          by.get("Ferritin"))
    check("ai: critical_count", res.critical_count == 2, res.critical_count)


def test_a_critical_h_asks_for_its_action():
    rows = base._rows(10)
    rows[9] = dict(rows[9], value=6.8, range_low=3.5, range_high=5.3, flag="H", critical=True)
    with base.harness(rows, layout="quest") as (conn, _):
        base.upload()
    reads = [(s, p) for s, p in conn.sql if "FROM blood_test_results" in s and "flag_critical IS TRUE" in s]
    check("action: a critical H is read for its action", len(reads) == 1 and reads[0][1] == (7, 42), reads)
    rows = base._rows(10)
    rows[9] = dict(rows[9], value=6.8, range_low=3.5, range_high=5.3, flag="H")
    with base.harness(rows, layout="quest") as (conn, _):
        res = base.upload()
    check("action: a plain H asks for none",
          not any("flag_critical IS TRUE" in s for s, _ in conn.sql) and res.critical_count == 0)


def test_read_endpoints_say_critical():
    """The report, results, latest and flagged endpoints send flag_critical
    as `critical`, a boolean; NULL and a database before m176 read false."""
    from backend.routers.blood_tests import _row, BloodTestResult
    check("row: true", _row({"id": 1, "flag": "H", "flag_critical": True}) == {"id": 1, "flag": "H", "critical": True})
    check("row: NULL is false", _row({"id": 1, "flag_critical": None})["critical"] is False)
    check("row: no column is false", _row({"id": 1})["critical"] is False)
    check("row: the column name isn't sent", "flag_critical" not in _row({"flag_critical": True}))
    check("results model: critical defaults false", BloodTestResult.model_fields["critical"].default is False)
    import inspect
    from backend.routers import blood_tests as bt
    for fn in (bt.get_blood_test_report, bt.get_all_results, bt.get_flagged_results, bt.get_latest_results):
        src = inspect.getsource(fn)
        check(f"{fn.__name__}: maps rows through _row", "_row(r)" in src and "dict(r) for r" not in src)
    check("summary: critical_count", "critical_count" in inspect.getsource(bt.get_blood_test_summary))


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
