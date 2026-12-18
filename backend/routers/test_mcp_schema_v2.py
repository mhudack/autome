#!/usr/bin/env python3
"""Contract tests for the redesigned v2 MCP schema (backend/mcp/).

Pins:
  - Tool count, compact tools/list payload size, and zero $defs/$ref/anyOf.
  - 100% MCP 2025 annotations coverage on tools/list.
  - 100% field parity between Pydantic models, inputSchema, and remote_server.py.
  - Uniform parameter naming (no legacy date/window param drift).
  - initialize returns version 2.0.0 and instructions.
  - Validation errors and "Error: ..." tool strings emit isError: true.
  - Omitted vs explicit null handling on partial-update tools.

    .venv/bin/python backend/routers/test_mcp_schema_v2.py
"""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
ROOT = os.path.dirname(os.path.dirname(_HERE))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "mcp_server"))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.mcp_tools import (  # noqa: E402
    GLP1_TOOLS,
    GRATITUDE_TOOLS,
    HABITS_TOOLS,
    MCP_INSTRUCTIONS,
    MIKE_ONLY_TOOLS,
    PRIVATE_TOOLS,
    RECOMMENDATION_TOOLS,
    SET_EDIT_TOOLS,
    TOOL_DESCRIPTIONS,
    TOOL_SPECS,
    TOOLS,
    WIKI_WRITE_TOOLS,
)
from backend.routers import mcp as M  # noqa: E402
from backend.services import activation as ACT  # noqa: E402
from backend.services import disclosure as DISC  # noqa: E402

failures: list[str] = []


def check(name: str, cond: bool, detail="") -> None:
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name}: {detail}")
        failures.append(name)


def _walk_keys(obj) -> set[str]:
    keys: set[str] = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            keys.add(k)
            if k == "properties" and isinstance(v, dict):
                for prop_schema in v.values():
                    keys |= _walk_keys(prop_schema)
            else:
                keys |= _walk_keys(v)
    elif isinstance(obj, list):
        for item in obj:
            keys |= _walk_keys(item)
    return keys


def test_tool_budget_and_payload_size():
    check("40 domain-oriented tools registered", len(TOOLS) == 40, len(TOOLS))
    check("TOOLS, TOOL_DESCRIPTIONS, TOOL_SPECS have identical keys",
          set(TOOLS) == set(TOOL_DESCRIPTIONS) == set(TOOL_SPECS))
    payload = json.dumps(
        [{"name": n, **d} for n, d in TOOL_DESCRIPTIONS.items()],
        separators=(",", ":"),
    )
    check("compact tools/list JSON is under 46 KB", len(payload) < 46_000, len(payload))


def test_flat_schemas_and_field_parity():
    legacy_params = {
        "day", "target_date", "test_date", "doc_date", "local_date",
        "effective_date", "start1", "end1", "start2", "end2", "months",
    }
    for name, spec in TOOL_SPECS.items():
        schema = TOOL_DESCRIPTIONS[name]["inputSchema"]
        model_fields = set(spec.args_model.model_fields)
        schema_props = set(schema.get("properties", {}))
        check(f"{name}: inputSchema properties match Pydantic model fields",
              model_fields == schema_props, (model_fields ^ schema_props))
        all_keys = _walk_keys(schema)
        check(f"{name}: flat JSON Schema (no $defs/$ref/anyOf)",
              not ({"$defs", "$ref", "anyOf"} & all_keys), all_keys & {"$defs", "$ref", "anyOf"})
        bad_legacy = schema_props & legacy_params
        check(f"{name}: no legacy date/window parameter names", not bad_legacy, bad_legacy)


def test_annotations_and_gates():
    required_hints = {"readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"}
    for name, spec in TOOL_SPECS.items():
        ann = TOOL_DESCRIPTIONS[name].get("annotations")
        check(f"{name}: has complete boolean annotations",
              isinstance(ann, dict) and set(ann) == required_hints
              and all(isinstance(v, bool) for v in ann.values()), ann)
        check(f"{name}: readOnlyHint matches spec", ann["readOnlyHint"] is spec.read_only, ann)
        if spec.read_only:
            check(f"{name}: read-only tool is never destructive", ann["destructiveHint"] is False, ann)

    check("MIKE_ONLY_TOOLS", MIKE_ONLY_TOOLS == frozenset({"get_location"}))
    check("GLP1_TOOLS", GLP1_TOOLS == frozenset({"get_glp1", "log_glp1"}))
    check("GRATITUDE_TOOLS", GRATITUDE_TOOLS == frozenset({"get_gratitude"}))
    check("PRIVATE_TOOLS == GLP1 | GRATITUDE", PRIVATE_TOOLS == (GLP1_TOOLS | GRATITUDE_TOOLS))
    check("HABITS_TOOLS", HABITS_TOOLS == frozenset({"get_habits"}))
    check("SET_EDIT_TOOLS", SET_EDIT_TOOLS == frozenset({"update_workout_sets", "manage_planned_workout"}))
    check("WIKI_WRITE_TOOLS", WIKI_WRITE_TOOLS == frozenset({"update_wiki"}))
    check("RECOMMENDATION_TOOLS", RECOMMENDATION_TOOLS == frozenset({"get_recommendations", "manage_recommendation"}))


def test_remote_server_parity():
    import remote_server as R

    remote_tools = {t.name: t for t in asyncio.run(R.mcp.list_tools())}
    check("remote_server exposes the exact same 40 tool names",
          set(remote_tools) == set(TOOL_SPECS), set(remote_tools) ^ set(TOOL_SPECS))
    check("remote_server FastMCP carries instructions",
          bool(getattr(R.mcp, "instructions", None)), getattr(R.mcp, "instructions", None))
    for name, spec in TOOL_SPECS.items():
        fn = getattr(R, name)
        fn_params = set(inspect.signature(fn).parameters)
        schema_params = set(TOOL_DESCRIPTIONS[name]["inputSchema"]["properties"])
        check(f"remote_server.{name}: parameter parity",
              fn_params == schema_params, (fn_params ^ schema_params))
        rt_ann = remote_tools[name].annotations.model_dump() if remote_tools[name].annotations else {}
        check(f"remote_server.{name}: annotations parity",
              {k: rt_ann.get(k) for k in spec.annotations} == spec.annotations, (rt_ann, spec.annotations))


def test_clearable_nullability_and_strict_extras():
    for tool_name, expected_nullable in (
        ("update_food", ("calories", "time")),
        ("update_workout", ("duration_minutes", "notes", "start_time")),
        ("update_workout_sets", ("rpe", "notes", "weight_kg")),
        ("manage_supplement", ("brand", "dose_amount", "notes")),
        ("manage_recommendation", ("rating", "notes", "year")),
    ):
        props = TOOL_DESCRIPTIONS[tool_name]["inputSchema"]["properties"]
        for field in expected_nullable:
            t = props[field].get("type")
            check(f"{tool_name}.{field}: published inputSchema allows null",
                  isinstance(t, list) and "null" in t, props[field])
    check("manage_recommendation.rating enum includes null",
          None in TOOL_DESCRIPTIONS["manage_recommendation"]["inputSchema"]["properties"]["rating"]["enum"])

    # Unknown/legacy arguments are rejected (extra='forbid') without echoing caller values.
    bad_extra = asyncio.run(M.handle_request(
        {"jsonrpc": "2.0", "id": 10, "method": "tools/call",
         "params": {"name": "manage_supplement",
                    "arguments": {"action": "update_dose", "supplement_id": 1, "effective_date": "CANARY-DATE"}}},
        "u@x.test", 1,
    ))
    txt = bad_extra["result"]["content"][0]["text"]
    check("extra='forbid' rejects legacy params without echoing input",
          bad_extra["result"].get("isError") is True and "effective_date" in txt and "CANARY-DATE" not in txt,
          bad_extra)


def test_defensive_jsonrpc_and_private_telemetry_suppression():
    # params=null must not crash with AttributeError
    null_params = asyncio.run(M.handle_request(
        {"jsonrpc": "2.0", "id": 11, "method": "initialize", "params": None}, "u@x.test", 1,
    ))
    check("initialize with params=null succeeds", "result" in null_params, null_params)

    # non-dict params / arguments return -32602 without leaking internals
    bad_params = asyncio.run(M.handle_request(
        {"jsonrpc": "2.0", "id": 12, "method": "tools/call", "params": ["bad"]}, "u@x.test", 1,
    ))
    check("non-dict params returns -32602", bad_params.get("error", {}).get("code") == -32602, bad_params)

    bad_args = asyncio.run(M.handle_request(
        {"jsonrpc": "2.0", "id": 13, "method": "tools/call",
         "params": {"name": "get_labs", "arguments": ["not-a-dict"]}},
        "u@x.test", 1,
    ))
    check("non-dict arguments returns -32602 without internal stack paths",
          bad_args.get("error", {}).get("code") == -32602 and "backend." not in json.dumps(bad_args), bad_args)

    # Retired private tool names must not emit PostHog $mcp_unknown_tool
    from backend.services import analytics, funnel
    events: list = []
    active_calls: list = []
    saved = (analytics.capture, funnel.note_active)
    analytics.capture = lambda *a, **k: events.append((a, k))
    funnel.note_active = lambda *a, **k: active_calls.append((a, k))
    try:
        for retired in ("get_glp1_log", "log_glp1_dose", "log_glp1_symptom", "get_gratitude_entries"):
            r = asyncio.run(M.handle_request(
                {"jsonrpc": "2.0", "id": 14, "method": "tools/call",
                 "params": {"name": retired, "arguments": {}}}, "u@x.test", 1,
            ))
            check(f"retired private tool {retired} returns -32601", r.get("error", {}).get("code") == -32601, r)
        check("retired private tools emit zero PostHog events", events == [], events)
        # Private tools in activation.record_call must never call funnel.note_active
        ACT.record_call(1, "get_glp1", {}, {"regimens": []})
        ACT.record_call(1, "get_gratitude", {}, {"entries": []})
        check("private tools never trigger funnel.note_active", active_calls == [], active_calls)
    finally:
        analytics.capture, funnel.note_active = saved


def test_initialize_and_is_error_protocol():
    init = asyncio.run(M.handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, "u@x.test", 1))
    res = init["result"]
    check("initialize reports server version 2.0.0",
          res["serverInfo"]["version"] == "2.0.0", res["serverInfo"])
    check("initialize includes MCP instructions",
          isinstance(res.get("instructions"), str) and res["instructions"] == MCP_INSTRUCTIONS and len(res["instructions"]) > 50,
          res.get("instructions"))

    bad = asyncio.run(M.handle_request(
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
         "params": {"name": "get_labs", "arguments": {"view": "not_a_view"}}},
        "u@x.test", 1,
    ))
    check("validation error returns isError=True",
          bad.get("result", {}).get("isError") is True
          and bad["result"]["content"][0]["text"].startswith("Error: Invalid arguments"),
          bad)

    missing_req = asyncio.run(M.handle_request(
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
         "params": {"name": "get_labs", "arguments": {"view": "trend"}}},
        "u@x.test", 1,
    ))
    check("handler Error: string returns isError=True",
          missing_req.get("result", {}).get("isError") is True
          and "biomarker is required" in missing_req["result"]["content"][0]["text"],
          missing_req)


def test_unset_vs_explicit_null_forwarding():
    import dna_server as D

    calls: list[tuple[str, dict]] = []
    saved = {}
    targets = (
        "update_food_log_entry",
        "update_workout",
        "update_set",
        "update_supplement_dose",
        "update_recommendation",
    )
    for fn_name in targets:
        saved[fn_name] = getattr(D, fn_name)
        setattr(D, fn_name, lambda _n=fn_name, **kw: calls.append((_n, kw)) or '{"ok": true}')
    try:
        TOOLS["update_food"](entry_id=10, calories=350, time=None)
        check("update_food forwards only calories and explicit time=None",
              calls[-1] == ("update_food_log_entry", {"entry_id": 10, "calories": 350.0, "time": None}), calls[-1])

        TOOLS["update_workout"](workout_id=20, notes=None)
        check("update_workout forwards only workout_id and explicit notes=None",
              calls[-1] == ("update_workout", {"workout_id": 20, "notes": None}), calls[-1])

        TOOLS["update_workout_sets"](action="update", set_id=30, reps=8, rpe=None)
        check("update_workout_sets forwards only reps and explicit rpe=None",
              calls[-1] == ("update_set", {"set_id": 30, "reps": 8, "rpe": None}), calls[-1])

        TOOLS["manage_supplement"](action="update_dose", supplement_id=40, dose_amount=500, brand=None)
        check("manage_supplement forwards only dose_amount and explicit brand=None",
              calls[-1] == ("update_supplement_dose",
                            {"supplement_id": 40, "effective_date": None, "dose_amount": 500.0, "brand": None}),
              calls[-1])

        TOOLS["manage_recommendation"](action="update", id=50, rating=None, status="queued")
        check("manage_recommendation forwards only status and explicit rating=None",
              calls[-1] == ("update_recommendation", {"id": 50, "status": "queued", "rating": None}), calls[-1])
    finally:
        for fn_name, orig in saved.items():
            setattr(D, fn_name, orig)


def test_workout_exercise_nested_schemas_and_set_preservation():
    import dna_server as D

    # Both log_workout and manage_planned_workout must publish 'exercise_name' as required
    # on exercises.items (never 'name', which previously caused workout_log.validate to drop sets).
    for tool_name in ("log_workout", "manage_planned_workout"):
        items = TOOL_DESCRIPTIONS[tool_name]["inputSchema"]["properties"]["exercises"]["items"]
        check(f"{tool_name}: exercises.items requires exercise_name",
              items.get("required") == ["exercise_name"] and "exercise_name" in items.get("properties", {}),
              items)
        check(f"{tool_name}: exercises.items does not advertise 'name'",
              "name" not in items.get("properties", {}), items)

    set_items = TOOL_DESCRIPTIONS["update_workout_sets"]["inputSchema"]["properties"]["sets"]["items"]
    check("update_workout_sets: sets.items exposes completed, weight_kg, reps, notes",
          {"completed", "weight_kg", "reps", "notes"} <= set(set_items.get("properties", {})), set_items)
    log_set_items = TOOL_DESCRIPTIONS["log_workout"]["inputSchema"]["properties"]["exercises"]["items"]["properties"]["sets"]["items"]
    check("log_workout: sets.items exposes set_type and notes",
          {"weight_kg", "reps", "set_type", "notes"} <= set(log_set_items.get("properties", {})), log_set_items)

    calls: list[tuple[str, dict]] = []
    saved = (D.log_workout, D.create_planned_workout, D.update_planned_workout, D.add_sets)
    D.log_workout = lambda **kw: calls.append(("log_workout", kw)) or '{"logged": true}'
    D.create_planned_workout = lambda **kw: calls.append(("create_planned_workout", kw)) or '{"saved": true}'
    D.update_planned_workout = lambda **kw: calls.append(("update_planned_workout", kw)) or '{"saved": true}'
    D.add_sets = lambda **kw: calls.append(("add_sets", kw)) or '{"updated": true}'
    try:
        # Canonical exercise_name preserves all sets and falsy values (0, False, [], {})
        TOOLS["log_workout"](
            name="Push",
            exercises=[
                {
                    "exercise_name": "Bench Press",
                    "new_exercise": False,
                    "sets": [{"weight_kg": 0, "reps": 0, "duration_seconds": 0}, {}],
                },
                {"exercise_name": "Pull Up", "sets": []},
            ],
        )
        check("log_workout forwards exercise_name, sets, and falsy values cleanly",
              calls[-1][1]["exercises"] == [
                  {
                      "exercise_name": "Bench Press",
                      "new_exercise": False,
                      "sets": [{"weight_kg": 0, "reps": 0, "duration_seconds": 0}, {}],
                  },
                  {"exercise_name": "Pull Up", "sets": []},
              ],
              calls[-1])

        # Legacy cached clients sending 'name' have it promoted to 'exercise_name' instead of dropping sets
        TOOLS["log_workout"](
            name="Push",
            exercises=[{"name": "Bench Press", "sets": [{"weight_kg": 80, "reps": 8}]}],
        )
        check("log_workout promotes legacy 'name' to 'exercise_name' without dropping sets",
              calls[-1][1]["exercises"] == [{"exercise_name": "Bench Press", "sets": [{"weight_kg": 80, "reps": 8}]}],
              calls[-1])

        # update_workout_sets(action='add') forwards per-set completed and falsy numeric values
        TOOLS["update_workout_sets"](
            action="add",
            workout_id=42,
            exercise_name="Bench Press",
            sets=[{"weight_kg": 0, "reps": 10, "completed": False, "notes": ""}],
        )
        check("update_workout_sets(add) forwards per-set completed and falsy fields",
              calls[-1] == ("add_sets", {
                  "workout_id": 42,
                  "exercise_name": "Bench Press",
                  "sets": [{"weight_kg": 0, "reps": 10, "completed": False, "notes": ""}],
                  "new_exercise": False,
                  "completed": None,
              }),
              calls[-1])

        TOOLS["manage_planned_workout"](
            action="create",
            name="Push Plan",
            exercises=[{"name": "Bench Press", "sets": [{"target_weight_kg": 80, "target_reps": 8}]}],
        )
        check("manage_planned_workout(create) promotes legacy 'name' to 'exercise_name'",
              calls[-1][1]["exercises"] == [
                  {"exercise_name": "Bench Press", "sets": [{"target_weight_kg": 80, "target_reps": 8}]}
              ],
              calls[-1])

        TOOLS["manage_planned_workout"](
            action="update",
            workout_id=9,
            name="Push Plan v2",
            exercises=[{"exercise_name": "Bench Press", "sets": [{"target_weight_kg": 85, "target_reps": 6}]}],
        )
        check("manage_planned_workout(update) forwards normalized exercises",
              calls[-1] == ("update_planned_workout", {
                  "workout_id": 9,
                  "name": "Push Plan v2",
                  "exercises": [{"exercise_name": "Bench Press", "sets": [{"target_weight_kg": 85, "target_reps": 6}]}],
                  "date": None,
                  "notes": None,
              }),
              calls[-1])

        # Booleans in numeric set fields are rejected rather than coerced to 1/0
        bad_bool = TOOLS["log_workout"](
            name="Push",
            exercises=[{"exercise_name": "Bench Press", "sets": [{"weight_kg": True, "reps": True}]}],
        )
        check("log_workout rejects booleans in numeric set fields",
              isinstance(bad_bool, str) and bad_bool.startswith("Error: Invalid arguments"), bad_bool)

        # Ambiguous dict with both 'name' and 'exercise_name' is refused
        bad = TOOLS["log_workout"](
            name="Push",
            exercises=[{"name": "A", "exercise_name": "B", "sets": [{"reps": 5}]}],
        )
        check("log_workout refuses ambiguous exercise with both name and exercise_name",
              isinstance(bad, str) and bad.startswith("Error: Invalid arguments"), bad)
    finally:
        D.log_workout, D.create_planned_workout, D.update_planned_workout, D.add_sets = saved


def test_activation_and_disclosure_coverage():
    classified = (
        {t for tools in ACT._SOURCE_TOOLS.values() for t in tools}
        | set(ACT.NOT_COUNTED)
        | {"get_biometrics", "compare_biometrics", "query_sql"}
    )
    check("every v2 tool is classified in activation",
          set(TOOLS) <= classified, set(TOOLS) - classified)
    check("every disclosure.TOOLS entry exists in v2 TOOLS",
          set(DISC.TOOLS) <= set(TOOLS), set(DISC.TOOLS) - set(TOOLS))


def _run() -> int:
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                failures.append(f"{name}: {e}")
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
