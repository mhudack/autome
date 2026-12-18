#!/usr/bin/env python3
"""Every MCP tool answers a call against the fixture genome without an
exception escaping, and every read tool's JSON carries data_version.

The fixture is the tenancy test's SQLite seed; tools that read tables it
does not have return an error string, which is a shape too — what this
guards against is an unhandled exception dropping the connection.

    .venv/bin/python mcp_server/test_tool_shapes.py
"""
from __future__ import annotations

import asyncio
import inspect
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import test_mcp_tenancy as T  # noqa: E402  (the fixture and the transport helper)
import dna_server as D  # noqa: E402
from backend.routers.mcp import TOOLS  # noqa: E402

# The setdefault above loses to CI's DATABASE_URL, and run_sql_query and the
# schema tools pick their path by it: these are contract tests on the SQLite
# fixture, so pin the path rather than inherit it (HUD-83).
D.DATABASE_URL = "sqlite:///:memory:"
# The SQLite path is a development opt-in, refused without it (HUD-101);
# scripts/test.sh sets it, and so does this file, so it runs on its own too.
os.environ["FULLDNA_SQL_ALLOW_SQLITE"] = "1"

READ = ("get_", "search_", "query_", "lookup_", "compare_")
DEFAULT_ARGS = {
    "lookup_variants": {"mode": "rsid", "rsid": "rs1"},
    "get_genetic_risk": {"kind": "pathogenic"},
    "get_pgx": {"view": "profile"},
    "get_dna_insights": {},
    "get_labs": {"view": "trend", "biomarker": "RDW"},
    "query_sql": {"action": "query", "sql": "SELECT 1 AS one"},
    "get_wiki": {"action": "get", "title": "x"},
    "get_medical_documents": {"document_id": 1},
    "get_workouts": {"workout_id": "1"},
    "get_workout_video": {"video_id": "00000000-0000-0000-0000-000000000001", "frames": 0},
    "search_foods": {"query": "apple"},
    "get_location": {"granularity": "day", "date": "2026-09-26"},
    "compare_biometrics": {"domain": "oura", "start_date_a": "2026-01-01", "end_date_a": "2026-01-07",
                           "start_date_b": "2026-01-08", "end_date_b": "2026-01-14"},
}
SKIP = {
    "log_food", "update_food", "set_food_goals",
    "log_workout", "update_workout", "update_workout_sets", "manage_planned_workout",
    "add_medical_document", "manage_supplement", "log_glp1",
    "update_wiki", "manage_recommendation", "send_feedback",
}   # writes


def _args_for(name: str, fn) -> dict:
    if name in DEFAULT_ARGS:
        return DEFAULT_ARGS[name]
    return {}


def test_every_tool_answers_and_read_tools_carry_data_version():
    T._seed_dna()
    T._clear_caller()
    failures = []
    stamped = 0
    for name, fn in sorted(TOOLS.items()):
        if name in SKIP:
            continue
        try:
            resp = T._call(name, _args_for(name, fn), T.ALICE)
        except Exception as e:  # noqa: BLE001
            failures.append(f"{name}: raised {type(e).__name__}: {e}")
            continue
        if "result" not in resp and "error" not in resp:
            failures.append(f"{name}: no result and no error in the JSON-RPC response")
            continue
        text = resp.get("result", {}).get("content", [{}])[0].get("text", "") if "result" in resp else ""
        if name.startswith(READ) and text.strip().startswith(("{", "[")):
            data = json.loads(text)
            rows = data if isinstance(data, list) else [data]
            if rows and all(isinstance(r, dict) for r in rows) and not all("data_version" in r for r in rows):
                failures.append(f"{name}: JSON without data_version")
            else:
                stamped += 1
    assert not failures, "\n".join(failures)
    # Also exercise consolidated sub-modes against the seeded DNA/food tables.
    for name, args in (
        ("lookup_variants", {"mode": "search", "query": "rs1"}),
        ("lookup_variants", {"mode": "traits"}),
        ("lookup_variants", {"mode": "high_magnitude"}),
        ("get_dna_insights", {"query": "caffeine"}),
        ("query_sql", {"action": "tables"}),
        ("query_sql", {"action": "describe", "table": "variants"}),
        ("get_nutrition", {"view": "log", "date": "2026-08-19"}),
    ):
        resp = T._call(name, args, T.ALICE)
        text = resp.get("result", {}).get("content", [{}])[0].get("text", "")
        data = json.loads(text)
        rows = data if isinstance(data, list) else [data]
        assert rows and all(isinstance(r, dict) and "data_version" in r for r in rows), (name, args)
        stamped += 1
    assert stamped >= 10, f"only {stamped} read tools/modes returned stamped JSON"


def test_search_matches_every_token():
    T._seed_dna()
    T._clear_caller()
    out = T._payload(T._call("get_dna_insights", {"query": "caffeine metabolism"}, T.ALICE))
    assert len(out) == 1 and out[0]["title"] == "Caffeine Metabolism"
    assert T._payload(T._call("get_dna_insights", {"query": "metabolism caffeine"}, T.ALICE))[0]["title"] == "Caffeine Metabolism"
    assert T._payload(T._call("get_dna_insights", {"query": "caffeine zebra"}, T.ALICE)) == []


def test_insights_tool_has_one_shape_and_schema_tools_work():
    T._seed_dna()
    T._clear_caller()
    out = T._payload(T._call("get_dna_insights", {}, T.ALICE))
    assert isinstance(out, dict) and isinstance(out["insights"], list) and out["count"] == len(out["insights"])
    assert "data_version" in out
    tables = T._payload(T._call("query_sql", {"action": "tables"}, T.ALICE))
    names = {t["table"] for t in tables["tables"]}
    assert "variants" in names and "clinvar_annotations" in names and "user_identities" not in names
    desc = T._payload(T._call("query_sql", {"action": "describe", "table": "variants"}, T.ALICE))
    assert any(c["name"] == "rsid" for c in desc["columns"]) and "allele-exact" in (desc["join_keys"] or "") or desc["join_keys"]
    refused = T._call("query_sql", {"action": "describe", "table": "user_identities"}, T.ALICE)["result"]["content"][0]["text"]
    assert refused.startswith("Error")


def _run() -> int:
    tests = sorted((n, f) for n, f in globals().items() if n.startswith("test_") and callable(f))
    failed = 0
    for name, fn in tests:
        try:
            fn(); print(f"  ok   {name}")
        except Exception as e:  # noqa: BLE001
            failed += 1; print(f"  FAIL {name}: {type(e).__name__}: {str(e)[:600]}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
