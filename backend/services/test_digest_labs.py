#!/usr/bin/env python3
"""Lab facts and the retest reminder in the weekly digest (HUD-402), the
parts that need no database. `python backend/services/test_digest_labs.py`."""

from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.services import lab_retest as L  # noqa: E402
from backend.services import weekly_digest as W  # noqa: E402
from backend.services.biomarker_registry import REGISTRY  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:300]}"))
    if not cond:
        failures.append(name)


def refuses(facts) -> bool:
    try:
        W.check_facts(facts)
    except ValueError:
        return True
    return False


def test_intervals_name_real_markers():
    check("every interval is a registry id", all(k in REGISTRY for k in L.RETEST_DAYS),
          [k for k in L.RETEST_DAYS if k not in REGISTRY])
    check("no interval is for a non-blood marker", all(W.lab_name(k) for k in L.RETEST_DAYS))
    check("intervals are positive", all(isinstance(v, int) and v > 0 for v in L.RETEST_DAYS.values()))


def test_reminder_is_once_per_interval():
    hi = date(2026, 10, 25)
    fires = [n for n in range(0, 400) if L.reminder_due(hi - timedelta(days=n), 90, hi)]
    check("not before the interval", all(n >= 90 for n in fires), fires[:3])
    check("fires for draws 90-96 days back (the week it came due)", {90, 96} <= set(fires) and 97 not in fires)
    # Walking the weeks forward from one draw: exactly one reminder per interval.
    draw = date(2026, 1, 1)
    weeks = [draw + timedelta(days=7 * k) for k in range(60)]
    hits = [w for w in weeks if L.reminder_due(draw, 90, w)]
    check("once per interval over a year, not weekly", 4 <= len(hits) <= 5 and len(hits) < 8, hits)
    check("one week past due fires nothing else", not L.reminder_due(draw, 90, draw + timedelta(days=89)))


def test_check_facts_for_labs():
    ok = {"metric": "lab", "marker": "ldl_cholesterol", "value": 3.1, "month": 10, "day": 21, "unit": "mmol/L"}
    check("a lab fact passes", not refuses([ok]))
    check("the retest fact passes", not refuses([{"metric": "retest", "value": 1}]))
    for label, bad in (("a made-up marker", {**ok, "marker": "apoe_status"}),
                       ("a free-text marker", {**ok, "marker": "BRCA1 positive"}),
                       ("a non-blood registry id", {**ok, "marker": "systolic_bp"}),
                       ("an extra key", {**ok, "note": "high"}),
                       ("a text value", {**ok, "value": "high"}),
                       ("a bad month", {**ok, "month": 13}),
                       ("a unit with text in it", {**ok, "unit": "mmol/L <script>"}),
                       ("a retest count", {"metric": "retest", "value": 3}),
                       ("a retest naming a test", {"metric": "retest", "value": 1, "marker": "ldl_cholesterol"})):
        check(f"refused: {label}", refuses([bad]), bad)
    check("the same marker twice is refused", refuses([ok, dict(ok)]))
    many = [{**ok, "marker": m} for m in list(L.RETEST_DAYS)[:9]]
    check("more than 8 labs is refused", refuses(many))


def test_more_refusals_and_edges():
    ok = {"metric": "lab", "marker": "ldl_cholesterol", "value": 3.1, "month": 10, "day": 21}
    check("a unit with a trailing newline is refused", refuses([{**ok, "unit": "mg\n"}]))
    check("two retest facts are refused", refuses([{"metric": "retest", "value": 1}, {"metric": "retest", "value": 1}]))
    check("Lp(a) and TPO antibodies have no interval", not {"lipoprotein_a", "lipoprotein_a_mass", "tpo_antibodies"}
          & set(L.RETEST_DAYS))
    check("a tiny value keeps its digits", W.sentence({**ok, "value": 0.004}) == "LDL Cholesterol was 0.004, drawn Oct 21.",
          W.sentence({**ok, "value": 0.004}))
    h = W.blocks({"facts": [{"metric": "retest", "value": 1}]})["facts"]
    check("the retest line renders in text and HTML", "due for a retest" in h[0] and "due for a retest" in h[1], h)


def test_sentences_never_name_the_test_in_the_reminder():
    s = W.sentence({"metric": "retest", "value": 1})
    check("reminder wording", s == "A lab result is due for a retest.", s)
    lab = W.sentence({"metric": "lab", "marker": "ldl_cholesterol", "value": 3.1, "month": 10, "day": 21,
                      "unit": "mmol/L"})
    check("lab sentence: name, value, unit, US date", lab == "LDL Cholesterol was 3.10 mmol/L, drawn Oct 21.", lab)
    html = W.blocks({"facts": [{"metric": "lab", "marker": "hba1c", "value": 38, "month": 1, "day": 2}]})["facts"][1]
    check("blocks render a lab", "HbA1c" in html and "<script" not in html, html)


def _run():
    for name in [n for n in list(globals()) if n.startswith("test_")]:
        print(f"\n{name}")
        try:
            globals()[name]()
        except Exception as e:  # noqa: BLE001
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
