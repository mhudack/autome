#!/usr/bin/env python3
"""GLP-1 tracking's gates, with no database (HUD-140).

What the suite job can prove without Postgres (the rest is in
backend/services/test_glp1_pg.py, run in CI's rls job):

  criterion 1   off: every /api/glp1 route is 404 with FastAPI's own body
  G4            glp1.enabled takes only true or false; no analytics module
                is reached by the preference or GLP-1 routes
  G5            the MCP tools are absent from tools/list and refused on
                tools/call while off; each tool refuses again on its own
  G9            every log call in the GLP-1 code passes ids or error types only
  G10 / S1      no PostHog event at all for a GLP-1 tool call, answered or
                refused; never counted in $mcp_tool_count
  P3            every error carries a code
  G11 / 17      no email template, mail kind or push path knows about GLP-1
  criterion 11  no prompt text in the MCP tools

    .venv/bin/python backend/routers/test_glp1_gates.py
"""

from __future__ import annotations

import ast
import asyncio
import json
import os
import re
import sys
import types
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# Run as a script, this directory is sys.path[0], and its mcp.py would shadow
# the `mcp` package dna_server imports.
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "mcp_server"))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
try:
    import sentry_sdk  # noqa: F401
except ImportError:  # pragma: no cover
    sys.modules["sentry_sdk"] = types.ModuleType("sentry_sdk")

from fastapi import FastAPI, HTTPException  # noqa: E402
from fastapi.routing import APIRoute  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import backend.routers.glp1 as G  # noqa: E402
import backend.routers.mcp as M  # noqa: E402
import backend.services.analytics as A  # noqa: E402
from backend.auth.dependencies import User, require_auth  # noqa: E402
from backend.services.glp1 import rules as R  # noqa: E402
from backend.services.glp1 import store as S  # noqa: E402

failures: list[str] = []
SOMEONE = User(email="someone@example.com", name="Someone", picture="", user_id=7)
GLP1_TOOLS = ("get_glp1", "log_glp1")
DNA_GLP1_FUNCS = ("get_glp1_log", "log_glp1_dose", "log_glp1_symptom")


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:300]}"))
    if not cond:
        failures.append(name)


@contextmanager
def patched(obj, name, value):
    saved = getattr(obj, name)
    setattr(obj, name, value)
    try:
        yield
    finally:
        setattr(obj, name, saved)


class _Conn:
    def execute(self, *a, **k):
        raise AssertionError("no query should run while GLP-1 tracking is off")

    def commit(self):
        pass

    def rollback(self):
        pass


@contextmanager
def _fake_db():
    yield _Conn()


# ── REST: off is 404 everywhere ────────────────────────────────────────────

def test_every_route_is_404_while_off():
    app = FastAPI()
    app.include_router(G.router)
    app.dependency_overrides[require_auth] = lambda: SOMEONE
    client = TestClient(app, raise_server_exceptions=False)
    routes = [(m, r.path) for r in G.router.routes if isinstance(r, APIRoute) for m in r.methods]
    check("the router has the spec's routes", len(routes) >= 11, routes)
    for value in (False, None):
        with patched(G, "get_db_context", _fake_db), patched(S, "enabled", lambda c, u: value is True):
            for method, path in routes:
                url = path.replace("{regimen_id}", "1").replace("{dose_id}", "1").replace("{day}", "2026-10-01")
                r = client.request(method, url, json={})
                check(f"off ({value}): {method} {path} is 404 Not Found",
                      r.status_code == 404 and r.json() == {"detail": "Not Found"}, (r.status_code, r.text))
    # A failing preference read is off too.
    def boom(c, u):
        raise RuntimeError("db down")
    with patched(G, "get_db_context", _fake_db), patched(S, "enabled", boom):
        r = client.get("/api/glp1")
        check("a failed toggle read is 404, not a 500", r.status_code == 404, r.status_code)
    r = client.get("/api/glp1/nonexistent")
    check("the same body as a route that doesn't exist", r.status_code == 404)


def test_enabled_is_exactly_true():
    class Row(dict):
        pass

    class C:
        def __init__(self, v):
            self.v = v

        def execute(self, *a):
            v = self.v

            class Cur:
                def fetchone(self_inner):
                    return None if v is ... else Row(value=v)
            return Cur()

        def rollback(self):
            pass
    for v, want in ((True, True), ("true", True), (False, False), ("\"true\"", False), (1, False),
                    ("yes", False), (..., False), ({"on": True}, False)):
        check(f"glp1.enabled {v!r} reads as {want}", S.enabled(C(v), 7) is want)
    check("no user: off", S.enabled(C(True), None) is False)


# ── The preference (G4) ────────────────────────────────────────────────────

def test_preference_is_true_or_false_only():
    from backend.routers import preferences as P
    check("default is off", P.DEFAULTS["glp1.enabled"] is False)
    for bad in ("true", 1, 0, None, "on", [True], {"v": True}):
        try:
            P.set_preferences(P.PreferenceUpdate(values={"glp1.enabled": bad}), user=SOMEONE)
            check(f"glp1.enabled={bad!r} refused", False)
        except HTTPException as e:
            check(f"glp1.enabled={bad!r} refused with 400", e.status_code == 400 and "true or false" in e.detail)
        except Exception as e:  # noqa: BLE001 — reached the database: not refused
            check(f"glp1.enabled={bad!r} refused", False, repr(e))


def test_no_analytics_on_preference_or_glp1_paths():
    for rel in ("backend/routers/preferences.py", "backend/routers/glp1.py",
                "backend/services/glp1/store.py", "backend/services/glp1/rules.py",
                "backend/services/glp1/catalog.py"):
        src = (ROOT / rel).read_text()
        code = "\n".join(l.split("#")[0] for l in src.splitlines())
        check(f"{rel}: no analytics, funnel or capture call",
              not re.search(r"import[^\n]*\b(analytics|funnel)\b|\banalytics\.|\bfunnel\.|capture\(|track\(|posthog",
                            code, re.I))


# ── MCP (G5, G10) ──────────────────────────────────────────────────────────

def _async(v):
    async def f(*a, **k):
        return v
    return f


def _mcp(body, on: bool, events: list):
    with patched(M, "_glp1_on", _async(on)), patched(M, "_mike_only_on", _async(False)), \
            patched(A, "_enqueue", lambda ev, props, who: events.append((ev, props or {}))):
        return asyncio.run(M.handle_request(body, "someone@example.com", 7))


def test_mcp_tools_list_and_count():
    ev_off, ev_on = [], []
    off = _mcp({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, False, ev_off)
    on = _mcp({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, True, ev_on)
    names_off = {t["name"] for t in off["result"]["tools"]}
    names_on = {t["name"] for t in on["result"]["tools"]}
    check("off: no GLP-1 tool in tools/list", not names_off & set(GLP1_TOOLS))
    check("on: all GLP-1 tools listed", set(GLP1_TOOLS) <= names_on)
    count = lambda ev: [p["$mcp_tool_count"] for e, p in ev if e == "$mcp_tools_list"]  # noqa: E731
    check("$mcp_tool_count is the same on and off (GLP-1 tools never counted)",
          count(ev_off) == count(ev_on) == [len(names_off)], (count(ev_off), count(ev_on)))
    check("every GLP-1 tool has a description and schema",
          all(t in M.TOOL_DESCRIPTIONS and t in M.TOOLS for t in GLP1_TOOLS))


def test_mcp_call_refused_while_off():
    for tool in GLP1_TOOLS:
        events: list = []
        called = []
        with patched(M, "TOOLS", dict(M.TOOLS, **{tool: lambda **k: called.append(k) or "{}"})):
            out = _mcp({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                        "params": {"name": tool, "arguments": {"symptom": "nausea", "severity": 3}}}, False, events)
        check(f"off: {tool} is refused as an unknown tool, and not run",
              out.get("error", {}).get("code") == -32601 and not called, out)
        check(f"off: no PostHog event at all for the refused {tool} (review S1)", events == [], events)
    events = []
    _mcp({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "no_such_tool"}}, False, events)
    check("an unknown non-GLP-1 tool still sends $mcp_unknown_tool",
          [e for e, _ in events] == ["$mcp_unknown_tool"], events)


def test_mcp_call_sends_no_event():
    import backend.services.activation as ACT
    for tool in GLP1_TOOLS:
        for result in (json.dumps({"doses": [{"dose_mg": 2.4}]}), "Error: no such regimen"):
            events: list = []
            with patched(M, "TOOLS", dict(M.TOOLS, **{tool: lambda **k: result})), \
                    patched(ACT, "record_call", lambda *a, **k: None):
                out = _mcp({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                            "params": {"name": tool, "arguments": {"regimen_id": 4}}}, True, events)
            check(f"on: {tool} runs", "result" in out, out)
            check(f"on: no PostHog event at all for {tool} ({'error' if 'Error' in result else 'ok'}) (S1)",
                  events == [], events)
    events: list = []

    def boom(**k):
        raise RuntimeError("x")
    with patched(M, "TOOLS", dict(M.TOOLS, get_glp1=boom)), patched(ACT, "record_call", lambda *a, **k: None):
        _mcp({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "get_glp1"}}, True, events)
    check("on: no event when the tool fails either", events == [], events)
    # Other tools keep their names (the change is GLP-1 only).
    events = []
    with patched(M, "TOOLS", dict(M.TOOLS, get_nutrition=lambda **k: "{}")), \
            patched(ACT, "record_call", lambda *a, **k: None):
        _mcp({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "get_nutrition",
                                                                           "arguments": {}}}, True, events)
    check("other tools still report their own name",
          [p["$mcp_tool_name"] for e, p in events if e == "$mcp_tool_call"] == ["get_nutrition"])


def test_mcp_tool_errors_carry_no_text():
    import logging
    records = []

    class H(logging.Handler):
        def emit(self, rec):
            records.append(rec.getMessage())
    h = H()
    M.logger.addHandler(h)
    try:
        def broken(**k):
            raise RuntimeError('new row violates check constraint DETAIL: Failing row contains (wegovy-note)')
        with patched(M, "TOOLS", dict(M.TOOLS, log_glp1=broken)):
            out = M._call_tool(9, "log_glp1", {"kind": "dose"}, "someone@example.com", 7)
    finally:
        M.logger.removeHandler(h)
    check("a GLP-1 tool's failure logs the error type only",
          records and not any("wegovy" in r or "Failing row" in r for r in records), records)
    check("…and tells the caller nothing from the row", "wegovy" not in json.dumps(out), out)


def test_each_tool_checks_the_toggle_itself():
    import dna_server as D

    def no_db():
        raise RuntimeError("down")
    with patched(D, "get_db", no_db), patched(D, "current_user_id", lambda: 7):
        for tool in DNA_GLP1_FUNCS:
            fn = getattr(D, tool)
            args = {"symptom": "nausea", "severity": 1} if tool == "log_glp1_symptom" else {}
            out = fn(**args)
            check(f"{tool} refuses on its own when the toggle can't be read",
                  isinstance(out, str) and out.startswith("Error: Unknown tool"), out)
    for tool in DNA_GLP1_FUNCS:
        src = re.sub(r'"""[\s\S]*?"""', "", __import__("inspect").getsource(getattr(D, tool)))
        check(f"{tool}: no safety prompt in the tool (criterion 11)",
              "PROMPT_" not in src and "prompts(" not in src)


# ── Error codes (review P3) ────────────────────────────────────────────────

def test_every_error_has_a_code():
    app = FastAPI()
    from backend.errors import CodedHTTPException, coded_error_response
    app.add_exception_handler(CodedHTTPException, coded_error_response)
    app.include_router(G.router)
    app.dependency_overrides[require_auth] = lambda: SOMEONE
    client = TestClient(app, raise_server_exceptions=False)

    def boom(*a, **k):
        raise RuntimeError("Failing row contains (wegovy-note)")
    with patched(G, "get_db_context", _fake_db), patched(S, "enabled", lambda c, u: True), \
            patched(G, "_today", lambda c, u: R.utc_today()), patched(G, "_default_tz", lambda c, u: "UTC"):
        for method, url, body in (("POST", "/api/glp1/regimens", [1, 2]), ("POST", "/api/glp1/doses", "x"),
                                  ("PUT", "/api/glp1/context", None), ("PATCH", "/api/glp1/doses/1", 5),
                                  ("PUT", "/api/glp1/symptoms/2026-10-01", ["nausea"])):
            r = client.request(method, url, json=body)
            check(f"{method} {url} with a non-object body: 400 invalid_body",
                  r.status_code == 400 and r.json().get("code") == "invalid_body", (r.status_code, r.text))
        with patched(S, "regimen", lambda *a, **k: (_ for _ in ()).throw(S.NotFound())), \
                patched(G, "_today", lambda c, u: R.utc_today()):
            for method, url in (("DELETE", "/api/glp1/regimens/abc"), ("POST", "/api/glp1/regimens/99999999999/end"),
                                ("DELETE", "/api/glp1/regimens/7")):
                r = client.request(method, url)
                check(f"{method} {url}: 404 not_found", r.status_code == 404
                      and r.json() == {"detail": "Not Found", "code": "not_found"}, (r.status_code, r.text))
        with patched(S, "overview", boom), patched(G, "_today", lambda c, u: R.utc_today()):
            r = client.get("/api/glp1")
            check("an unexpected failure: 500 save_failed, \"Couldn't save. Try again.\"",
                  r.status_code == 500 and r.json() == {"detail": "Couldn't save. Try again.", "code": "save_failed"}
                  and "wegovy" not in r.text, (r.status_code, r.text))
        r = client.get("/api/glp1/catalog", params={"q": "x" * 81})
        check("a long catalog query: 400 invalid_body", r.status_code == 400 and r.json()["code"] == "invalid_body")
        r = client.get("/api/glp1/series", params={"from": "nope"})
        check("a bad series date: 400 invalid_date", r.status_code == 400 and r.json()["code"] == "invalid_date",
              r.text)


# ── The reader policy (G3) ─────────────────────────────────────────────────

def test_reader_policy_needs_hh_pref_on():
    from backend.services import sql_reader as SR
    import dna_server as D
    L = D.reader_lists()
    check("the four GLP-1 tables are owned and pref-gated on glp1.enabled",
          {t: k for t, k in L["pref_gated"].items() if t in S.TABLES} == {t: "glp1.enabled" for t in S.TABLES} and set(S.TABLES) <= set(L["owned"]))
    check("nothing else is gated under glp1.enabled",
          {t for t, k in L["pref_gated"].items() if k == "glp1.enabled"} == set(S.TABLES))
    check("hh_pref_on is allowed, and is not hh_topic_shown",
          "hh_pref_on(pref text)" in SR.ALLOWED_FUNCTIONS and "hh_topic_shown" not in SR.PREF_BODY)
    check("its body is true only for exactly 'true'::jsonb, for the reader's own row",
          "p.value = 'true'::jsonb" in SR.PREF_BODY and "public.hh_reader_id()" in SR.PREF_BODY
          and SR.PREF_ROW[2] is False and SR.PREF_CONFIG == ["search_path=pg_catalog, public"])
    names = set(S.TABLES) | {"food_log", "user_preferences"}
    tables = {t: {"kind": "r", "has_owner": True, "rls": True, "force": False, "granted": True, "owner": "app"}
              for t in names}
    st = {"group": True, "me": "app", "function": SR.FUNCTION_ROW, "tables": tables, "policies": {},
          "reader_grants": [], "schema_create": [], "reader_functions": [], "topic_function": None,
          "pref_function": None, "columns": {}}
    pol, _ = SR.desired(st, names, {}, set(), {}, {}, L["pref_gated"])
    check("the policy is own rows AND the preference, once per query",
          pol["glp1_doses"] == "user_id = (SELECT public.hh_reader_id()) AND (SELECT public.hh_pref_on('glp1.enabled'))"
          and pol["food_log"] == SR.OWN_ROWS, pol.get("glp1_doses"))
    bad = SR.problems(st, pol, set())
    check("without hh_pref_on the reader is refused", any("hh_pref_on" in r for r in bad.get("<schema>", [])), bad)
    check("…and upkeep plans to create it", SR.plan(st, pol, set())["pref_function"] is True)
    st["pref_function"] = (SR.PREF_BODY, "s", True, SR.PREF_CONFIG, "sql")
    check("a SECURITY DEFINER hh_pref_on is refused",
          any("hh_pref_on" in r for r in SR.problems(st, pol, set()).get("<schema>", [])))
    st["pref_function"] = (SR.PREF_BODY, "s", False, None, "sql")
    check("an unpinned hh_pref_on is refused",
          any("hh_pref_on" in r for r in SR.problems(st, pol, set()).get("<schema>", [])))
    st["pref_function"] = SR.PREF_ROW
    check("as defined: no schema problem", "<schema>" not in SR.problems(st, pol, set()))
    log = []

    class Cur:
        def execute(self, q, p=None):
            log.append(q)
    SR._apply_schema(Cur(), {"group": False, "function": False, "pref_function": True})
    check("upkeep creates it pinned and not SECURITY DEFINER",
          log and "hh_pref_on(pref text)" in log[0] and "SET search_path = pg_catalog, public" in log[0]
          and "SECURITY DEFINER" not in log[0])
    try:
        SR.pref_using("x'); DROP TABLE users; --")
        check("a preference key can't inject SQL into a policy", False)
    except ValueError:
        check("a preference key can't inject SQL into a policy", True)


# ── Logs (G9) ──────────────────────────────────────────────────────────────

ALLOWED_LOG_ARGS = {"user_id", "user.user_id", 'row["id"]', "row['id']", "type(e).__name__", "tool_name"}


def test_no_log_records_that_someone_uses_glp1():
    """Review S2: no INFO (or DEBUG) line saying a person created a regimen,
    logged a dose or deleted their data. Errors only, by id and type."""
    for rel in ("backend/routers/glp1.py", "backend/services/glp1/store.py", "backend/services/glp1/rules.py"):
        src = (ROOT / rel).read_text()
        check(f"{rel}: no info or debug logging", not re.search(r"logger\.(info|debug)\(", src))


def test_logs_carry_ids_only():
    for rel in ("backend/routers/glp1.py", "backend/services/glp1/store.py", "backend/services/glp1/rules.py"):
        tree = ast.parse((ROOT / rel).read_text())
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                 and isinstance(n.func.value, ast.Name) and n.func.value.id == "logger"]
        for c in calls:
            args = [ast.unparse(a) for a in c.args[1:]]
            fmt = ast.unparse(c.args[0]) if c.args else ""
            check(f"{rel}:{c.lineno} logs ids only", all(a in ALLOWED_LOG_ARGS for a in args)
                  and not c.keywords and "{" not in fmt, (fmt, args))
        check(f"{rel}: no print()", not any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                                             and n.func.id == "print" for n in ast.walk(tree)))
    msgs = []
    for fn, a in ((R.regimen_input, ({"drug_id": "ozempic_inj", "dose_mg": 555, "custom_name": "x"},)),
                  (R.regimen_input, ({"drug_id": "secret-drug-name"},)),
                  (R.dose_input, ({"taken_at": "2026-01-01T00:00", "note": "n" * 600}, "injection", "UTC")),
                  (R.dose_input, ({"taken_at": "2026-01-01T00:00", "tz": "Secret/Zone"}, "injection", None))):
        try:
            fn(*a)
        except R.Invalid as e:
            msgs.append(e.detail)
    check("refusals never repeat the value refused",
          len(msgs) == 4 and not any(re.search(r"555|secret|nnnn|Secret", m) for m in msgs), msgs)


# ── Email and push (G11, criterion 17) ─────────────────────────────────────

def test_no_glp1_in_email_or_push():
    words = re.compile(r"glp|semaglutide|tirzepatide|ozempic|wegovy|mounjaro|zepbound|injection site", re.I)
    for p in sorted((ROOT / "backend/services/mail").rglob("*")):
        if p.is_file() and p.suffix in (".py", ".html", ".txt"):
            check(f"mail/{p.relative_to(ROOT / 'backend/services/mail')}: no GLP-1", not words.search(p.read_text()))
    for rel in ("backend/services/push.py", "backend/routers/push.py"):
        check(f"{rel}: no GLP-1", not words.search((ROOT / rel).read_text()))
    from backend.services.mail import kinds
    allowed = json.dumps({k: [sorted(v.context_keys), v.sample, v.values] for k, v in kinds.KINDS.items()},
                         default=str)
    check("no mail kind may be passed GLP-1 context (and the registry was read)",
          len(kinds.KINDS) >= 5 and not words.search(allowed), allowed[:200])
    for rel in ("backend/routers/glp1.py", "backend/services/glp1/store.py"):
        src = (ROOT / rel).read_text()
        check(f"{rel}: never enqueues mail or push", not re.search(r"mail\.enqueue|send_push|push\.", src))


def _run():
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            try:
                fn()
            except Exception as e:  # noqa: BLE001 — a crash is a failure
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
