#!/usr/bin/env python3
"""HUD-333: opposing findings on one biomarker are reconciled with the lab.

The iron case from the Oct 19 user-testing session: a strong finding that
says too much iron is absorbed, a preliminary one that says iron runs low,
and a ferritin that matches the second. Synthetic data throughout.

    .venv/bin/python backend/services/test_insight_reconcile.py
"""
import datetime
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from backend.services import insight_reconcile as R  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}{'' if cond else f' {detail}'}")
    if not cond:
        failures.append(name)


def db(ferritin=None, user="u1", extra=()):
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE blood_test_reports (id INTEGER PRIMARY KEY, user_id TEXT, test_date TEXT)")
    c.execute("""CREATE TABLE blood_test_results (id INTEGER PRIMARY KEY, report_id INTEGER, canonical_id TEXT,
                 biomarker_name TEXT, value REAL, unit TEXT, reference_low REAL, reference_high REAL,
                 flag TEXT, unresolved TEXT, value_comparator TEXT)""")
    recent = (datetime.date.today() - datetime.timedelta(days=40)).isoformat()
    old = (datetime.date.today() - datetime.timedelta(days=1500)).isoformat()
    c.execute("INSERT INTO blood_test_reports VALUES (1, ?, ?)", [user, recent])
    c.execute("INSERT INTO blood_test_reports VALUES (3, ?, ?)", [user, old])
    c.execute("INSERT INTO blood_test_reports VALUES (2, 'other', ?)", [recent])
    rows = list(extra)
    if ferritin is not None:
        rows.append(("ferritin", "Ferritin", ferritin, "ug/L", 30, 300, None))
    for cid, name, v, unit, lo, hi, flag in rows:
        c.execute("INSERT INTO blood_test_results (report_id, canonical_id, biomarker_name, value, unit, "
                  "reference_low, reference_high, flag) VALUES (1,?,?,?,?,?,?,?)", [cid, name, v, unit, lo, hi, flag])
    # Someone else's very different ferritin must never be read.
    c.execute("INSERT INTO blood_test_results (report_id, canonical_id, biomarker_name, value, unit, "
              "reference_low, reference_high) VALUES (2,'ferritin','Ferritin',900,'ug/L',30,300)")
    return c


def put(c, cid, value, lo, hi, flag=None, report=1, comparator=None, unresolved=None):
    c.execute("INSERT INTO blood_test_results (report_id, canonical_id, biomarker_name, value, unit, "
              "reference_low, reference_high, flag, value_comparator, unresolved) VALUES (?,?,?,?,?,?,?,?,?,?)",
              [report, cid, "printed " + cid, value, "u", lo, hi, flag, comparator, unresolved])


HIGH = {"id": 1, "title": "You absorb more iron than most people", "verdict": "Iron overload risk",
        "summary": "Your HFE result means you absorb too much iron.", "confidence": "established", "evidence_tier": "T1"}
LOW = {"id": 2, "title": "Your iron may run low", "verdict": "Possible iron deficiency",
       "summary": "A variant linked to low ferritin.", "confidence": "preliminary", "evidence_tier": "T3"}
OTHER = {"id": 3, "title": "Caffeine metabolism", "verdict": "Fast", "summary": "You clear caffeine quickly.",
         "confidence": "likely", "evidence_tier": "T2"}


def main():
    # The iron case: lab low, agrees with the weaker finding.
    cards = R.reconcile(db(ferritin=12), "u1", [HIGH, LOW, OTHER])
    check("one card for iron", len(cards) == 1 and cards[0]["topic"] == "iron", cards)
    c = cards[0]
    check("stronger finding first", c["findings"][0]["insight_id"] == 1 and c["findings"][0]["role"] == "stronger")
    check("weaker marked weaker", c["findings"][1]["role"] == "weaker")
    check("lab agrees with the low finding", c["lab_agrees_with"] == 2, c["lab_agrees_with"])
    check("explanation says so plainly", "the same direction as the low finding" in c["explanation"]
          and "weaker finding, not the stronger" in c["explanation"], c["explanation"])
    check("lab is the user's own, not another's", c["labs"][0]["value"] == 12, c["labs"])
    check("marker name is the canonical label, not the printed text", c["labs"][0]["marker"] == "Ferritin")
    check("a gene note and the ferritin caveat are said", "genetic tendency" in c["explanation"]
          and "inflammation" in c["explanation"], c["explanation"])
    check("out of range points to the doctor", "doctor" in (c["see_clinician"] or ""))
    check("ends with a next step", "repeat iron panel" in c["next_step"] and "settle" not in c["next_step"], c["next_step"])
    check("unrelated insight not in the card", 3 not in R.member_ids(cards))

    # Lab high: agrees with the stronger finding.
    c = R.reconcile(db(ferritin=450), "u1", [HIGH, LOW])[0]
    check("lab high agrees with high finding", c["lab_agrees_with"] == 1)
    check("no 'weaker' claim when lab matches the stronger", "weaker finding, not the stronger" not in c["explanation"])

    # In range: favors neither, says so.
    c = R.reconcile(db(ferritin=100), "u1", [HIGH, LOW])[0]
    check("in range agrees with neither", c["lab_agrees_with"] is None and "in range" in c["explanation"], c["explanation"])

    # No lab on file.
    c = R.reconcile(db(), "u1", [HIGH, LOW])[0]
    check("no lab says so", c["labs"] == [] and "no recent lab result on file" in c["explanation"], c["explanation"])
    check("no lab, still a next step", bool(c["next_step"]))

    # Markers that disagree among themselves: pick no side.
    conn = db(ferritin=12, extra=[("transferrin_saturation", "TSAT", 60, "%", 20, 45, None)])
    c = R.reconcile(conn, "u1", [HIGH, LOW])[0]
    check("conflicting decisive markers pick no side", c["lab_agrees_with"] is None, c)

    # Serum iron alone never picks a side (it swings with meals and the clock).
    conn = db(extra=[("iron", "Iron", 40, "umol/L", 10, 30, None)])
    c = R.reconcile(conn, "u1", [HIGH, LOW])[0]
    check("serum iron is shown but doesn't decide", c["lab_agrees_with"] is None and c["labs"][0]["decisive"] is False, c)

    # "<15" is not 15; unresolved rows and old results don't count.
    conn = db()
    put(conn, "ferritin", 15, 30, 300, comparator="<")
    put(conn, "ferritin", 12, 30, 300, unresolved="printed")
    put(conn, "ferritin", 12, 30, 300, report=3)
    check("comparator, unresolved and stale ferritin are ignored",
          R.reconcile(conn, "u1", [HIGH, LOW])[0]["labs"] == [])

    # The row-range fallback to the flag.
    conn = db()
    put(conn, "ferritin", 12, 30, 300, report=1)
    put(conn, "ferritin", 80, 30, 300, report=1)
    check("flag fallback when the row has no range",
          R.lab_status({"value": 5, "reference_low": None, "reference_high": None, "flag": "L"}) == "low"
          and R.lab_status({"value": 5, "flag": "weird"}) is None)

    # A critical flag sends the person to a doctor, not to a repeat test.
    conn = db(extra=[("ferritin", "Ferritin", 2, "ug/L", 30, 300, "critical low")])
    c = R.reconcile(conn, "u1", [HIGH, LOW])[0]
    check("critical flag says contact your doctor", "critical" in c["next_step"] and c["see_clinician"] is None, c)

    # Equal strength: neither outranks.
    eq = dict(LOW, confidence="established", evidence_tier="T1")
    c = R.reconcile(db(ferritin=12), "u1", [HIGH, eq])[0]
    check("equal strength ranks neither", {f["role"] for f in c["findings"]} == {"equal"}
          and "similar strength" in c["explanation"], c["explanation"])

    # Same direction, one-sided, or ambiguous findings make no card.
    check("same direction: no card", R.reconcile(db(), "u1", [HIGH, dict(HIGH, id=9)]) == [])
    check("one finding: no card", R.reconcile(db(), "u1", [HIGH]) == [])
    for text in ("You do not carry the hemochromatosis variants; iron absorption is normal.",
                 "Low risk of iron overload.", "Not a carrier of the iron overload variant."):
        check(f"negated: {text[:30]}", R.reconcile(db(), "u1", [dict(HIGH, title=text, verdict="", summary=text), LOW]) == [])
    check("bare 'hemochromatosis' is not a direction", R.finding_direction(
        {"title": "Hemochromatosis gene result", "verdict": "", "summary": ""}, R.TOPICS[0]) is None)
    both = dict(LOW, id=8, summary="Absorbs too much iron yet ferritin runs low.")
    check("a finding saying both ways is left alone", R.reconcile(db(), "u1", [HIGH, both]) == [])

    # The other topics, and wording that must not cross over.
    d_hi = {"id": 11, "title": "Higher vitamin D levels", "verdict": "", "summary": "", "confidence": "likely", "evidence_tier": "T2"}
    d_lo = {"id": 12, "title": "Lower vitamin D levels", "verdict": "", "summary": "", "confidence": "preliminary", "evidence_tier": "T3"}
    conn = db()
    put(conn, "vitamin_d", 30, 50, 125)
    c = R.reconcile(conn, "u1", [d_hi, d_lo])
    check("vitamin D card, lab low agrees with low", len(c) == 1 and c[0]["lab_agrees_with"] == 12, c)
    sun = dict(d_lo, title="Reduced vitamin D response to sunlight")
    check("'reduced vitamin D response' is not a level", R.reconcile(conn, "u1", [d_hi, sun]) == [])
    b_hi = dict(d_hi, id=21, title="Higher vitamin B12 levels")
    b_lo = dict(d_lo, id=22, title="Low vitamin B12 levels")
    conn = db()
    put(conn, "vitamin_b12", 100, 150, 700)
    c = R.reconcile(conn, "u1", [b_hi, b_lo])
    check("B12 card", len(c) == 1 and c[0]["lab_agrees_with"] == 22, c)
    l_hi = dict(d_hi, id=31, title="Higher LDL cholesterol")
    l_lo = dict(d_lo, id=32, title="Lower LDL cholesterol")
    conn = db()
    put(conn, "ldl_cholesterol", 5.0, None, 3.0)
    c = R.reconcile(conn, "u1", [l_hi, l_lo])
    check("LDL card, one-sided range, high agrees", len(c) == 1 and c[0]["lab_agrees_with"] == 31, c)
    hdl = dict(d_lo, id=33, title="Lower HDL cholesterol")
    check("HDL findings are not LDL", R.reconcile(db(), "u1", [l_hi, hdl]) == [])

    # Routes and tools carry it.
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    router = open(os.path.join(root, "backend/routers/insights.py")).read()
    check("insights API returns reconciliations", '"reconciliations": reconciliations' in router)
    # The MCP tools are exercised in mcp_server/test_insight_reconcile_tools.py.
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
