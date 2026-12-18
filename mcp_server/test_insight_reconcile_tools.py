#!/usr/bin/env python3
"""HUD-333: the MCP insight tools carry the reconciliation, scoped to the caller.

Alex has the iron pair and a low ferritin; Alice has the pair and no lab, and
APOE hidden, with a third finding that names APOE. Each gets only their own lab,
and an APOE finding never reaches a card or a search tag. Synthetic data.

    .venv/bin/python mcp_server/test_insight_reconcile_tools.py
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("JWT_SECRET_KEY", "test-secret")
os.environ.setdefault("FULLDNA_SQL_ALLOW_SQLITE", "1")

import test_mcp_tenancy as T  # noqa: E402


def _seed():
    conn = T._seed_dna()
    conn.executescript("""
        CREATE TABLE blood_test_reports (id INTEGER PRIMARY KEY, user_id INTEGER, test_date TEXT);
        CREATE TABLE blood_test_results (id INTEGER PRIMARY KEY, report_id INTEGER, canonical_id TEXT,
            biomarker_name TEXT, value REAL, unit TEXT, reference_low REAL, reference_high REAL,
            flag TEXT, unresolved TEXT, value_comparator TEXT);
    """)
    import datetime
    recent = (datetime.date.today() - datetime.timedelta(days=30)).isoformat()
    conn.execute("INSERT INTO blood_test_reports VALUES (1, 1, ?)", [recent])
    conn.execute("INSERT INTO blood_test_results (report_id, canonical_id, biomarker_name, value, unit, "
                 "reference_low, reference_high) VALUES (1,'ferritin','Ferritin (printed)',12,'ug/L',30,300)")
    ins = [
        (101, 1, 1, "heart-metabolic", "You absorb more iron than most", "Absorbs too much iron", "established",
         "b", None, "T1", "Your HFE result means you absorb too much iron."),
        (102, 1, 2, "nutrition-fitness", "Your iron may run low", "Low ferritin tendency", "preliminary",
         "b", None, "T3", "A variant linked to low ferritin."),
        (103, 1, 3, "traits", "Caffeine", "Fast", "likely", "b", None, "T2", "You clear caffeine quickly."),
        (201, 2, 1, "heart-metabolic", "You absorb more iron than most", "Absorbs too much iron", "established",
         "b", None, "T1", "Your HFE result means you absorb too much iron."),
        (202, 2, 2, "nutrition-fitness", "Your iron may run low", "Low ferritin tendency", "preliminary",
         "b", None, "T3", "A variant linked to low ferritin."),
        (203, 2, 3, "brain", "APOE ε4 and iron", "APOE ε4 carriers absorb extra iron", "likely",
         "b", None, "T2", "APOE ε4 carriers absorb more iron."),
    ]
    for r in ins:
        conn.execute("INSERT INTO dna_insights (id, user_id, rank, domain, title, verdict, confidence, body, "
                     "action, evidence_tier, summary) VALUES (?,?,?,?,?,?,?,?,?,?,?)", r)
    conn.commit()
    return conn


def _tool(name, args, caller):
    resp = T._call(name, args, caller)
    return json.loads(resp["result"]["content"][0]["text"])


def test_get_dna_insights_has_the_reconciled_iron_card():
    _seed()
    out = _tool("get_dna_insights", {}, T.ALICE)
    cards = out["reconciliations"]
    assert len(cards) == 1 and cards[0]["topic"] == "iron", cards
    c = cards[0]
    assert c["lab_agrees_with"] == 102 and c["findings"][0]["insight_id"] == 101, c
    assert c["labs"][0]["marker"] == "Ferritin" and c["labs"][0]["value"] == 12, c["labs"]
    assert "repeat iron panel" in c["next_step"], c
    ids = {i["id"] for i in out["insights"]}
    assert {101, 102} <= ids, "rows carry ids so a card can be matched to them"


def test_a_domain_filter_does_not_hide_half_a_pair():
    _seed()
    out = _tool("get_dna_insights", {"domain": "heart-metabolic"}, T.ALICE)
    assert len(out["insights"]) == 1 and len(out["reconciliations"]) == 1, out


def test_search_tags_each_side():
    _seed()
    rows = _tool("get_dna_insights", {"query": "iron"}, T.ALICE)
    tagged = {r["id"] for r in rows if r.get("reconciliation")}
    assert tagged == {101, 102}, rows
    assert all("Ferritin" in json.dumps(r["reconciliation"]["labs"]) for r in rows if r.get("reconciliation"))
    # Clinical safety line and opposing-finding metadata travel on search hits too.
    for r in rows:
        if r.get("reconciliation"):
            rec = r["reconciliation"]
            assert rec.get("see_clinician") and "doctor" in rec["see_clinician"], rec
            assert rec.get("lab_agrees_with") == 102, rec
            assert {f["insight_id"] for f in rec.get("findings") or []} == {101, 102}, rec


def test_brief_view_and_structured_query_reconcile_and_gate_apoe():
    _seed()
    brief = _tool("get_dna_insights", {"view": "brief"}, T.ALICE)
    assert brief["view"] == "brief", brief
    assert len(brief["reconciliations"]) == 1 and brief["reconciliations"][0]["topic"] == "iron", brief
    assert all("id" in i for i in brief["insights"]), brief["insights"]

    # Structured filter + query routes through dna_server.get_dna_insights, not search_dna_insights.
    scoped = _tool("get_dna_insights", {"query": "iron", "domain": "heart-metabolic"}, T.ALICE)
    assert len(scoped["insights"]) == 1 and scoped["insights"][0]["id"] == 101, scoped
    assert len(scoped["reconciliations"]) == 1 and scoped["reconciliations"][0]["topic"] == "iron", scoped

    # APOE short-circuits return empty insights without leaking reconciliations for hidden callers.
    apoe_brief = _tool("get_dna_insights", {"gene": "APOE", "view": "brief"}, T.BOB)
    assert apoe_brief.get("insights") == [] and "APOE" not in json.dumps(apoe_brief.get("reconciliations", [])), apoe_brief
    apoe_q = _tool("get_dna_insights", {"query": "APOE"}, T.BOB)
    assert isinstance(apoe_q, list) and all("reconciliation" not in r for r in apoe_q if isinstance(r, dict)), apoe_q


def test_escaped_unicode_apoe_in_sources_never_enters_reconciliations():
    """Regression: json.dumps() with ensure_ascii=True stores ε4 as \\u03b54 in
    the TEXT sources column; both get_dna_insights and search_dna_insights must
    decode JSON before drop_apoe_insights so the row cannot slip into a card."""
    conn = _seed()
    conn.execute("DELETE FROM dna_insights WHERE id = 201")
    conn.execute(
        "INSERT INTO dna_insights (id, user_id, rank, domain, title, verdict, confidence, body, "
        "action, evidence_tier, summary, sources) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (204, 2, 1, "heart-metabolic", "You absorb more iron than most", "Absorbs too much iron",
         "established", "b", None, "T1", "Your HFE result means you absorb too much iron.",
         json.dumps([{"detail": "ε4 effect"}], ensure_ascii=True)),
    )
    conn.commit()
    for args in ({}, {"view": "brief"}):
        out = _tool("get_dna_insights", args, T.BOB)
        ids = {f["insight_id"] for c in out["reconciliations"] for f in c["findings"]}
        assert 204 not in ids and out["reconciliations"] == [], (args, out["reconciliations"])
    rows = _tool("get_dna_insights", {"query": "iron"}, T.BOB)
    assert all(not r.get("reconciliation") for r in rows), rows


def test_each_caller_gets_only_their_own_lab_and_no_apoe():
    _seed()
    out = _tool("get_dna_insights", {}, T.BOB)
    text = json.dumps(out["reconciliations"])
    assert len(out["reconciliations"]) == 1, out["reconciliations"]
    c = out["reconciliations"][0]
    assert c["labs"] == [] and c["lab_agrees_with"] is None, "Alex's ferritin leaked: " + text
    assert {f["insight_id"] for f in c["findings"]} == {201, 202}, c
    assert 203 not in {f["insight_id"] for f in c["findings"]} and "APOE" not in text and "ε4" not in text, text
    rows = _tool("get_dna_insights", {"query": "iron"}, T.BOB)
    assert "APOE" not in json.dumps([r for r in rows if r.get("reconciliation")]), rows


def _run() -> int:
    tests = sorted((n, f) for n, f in globals().items() if n.startswith("test_") and callable(f))
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"  ok   {name}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            import traceback
            traceback.print_exc()
            print(f"  FAIL {name}: {type(e).__name__}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
