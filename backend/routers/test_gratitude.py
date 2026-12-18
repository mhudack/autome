#!/usr/bin/env python3
"""Gratitude journal's API, preferences and MCP gating, with no database (HUD-320).

An in-memory stand-in answers the five statements backend/services/gratitude.py
runs. The real table, its CHECKs and its reader policy are held by
backend/test_fresh_database_bootstrap.py and backend/services/test_sql_reader_rls.py.

  off            every /api/gratitude route is 404 "Not Found"
  on             upsert, edit the same day (one row), history, validation
  isolation      one person never reads or overwrites another's day
  preferences    gratitude.enabled is a bool; gratitude.time is HH:MM
  diary          the diary day carries `gratitude` only while on
  MCP            tool absent from tools/list and refused on tools/call while off;
                 no analytics event for it
  logs           no log line carries item text

    .venv/bin/python backend/routers/test_gratitude.py
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import types
from contextlib import contextmanager
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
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

import backend.routers.diary as DI  # noqa: E402
import backend.routers.gratitude as R  # noqa: E402
import backend.routers.mcp as M  # noqa: E402
import backend.routers.preferences as P  # noqa: E402
import backend.services.analytics as A  # noqa: E402
from backend.auth.dependencies import User, require_auth  # noqa: E402
from backend.services import gratitude as G  # noqa: E402

failures: list[str] = []
TODAY = date(2026, 10, 19)
SECRET = "sentinel-line-xyzzy"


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


class _Cur:
    def __init__(self, rows):
        self.rows = rows

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return list(self.rows)


class FakeDB:
    """prefs: {(uid, key): value}; rows: {(uid, date): items}."""

    def __init__(self):
        self.prefs: dict = {}
        self.rows: dict = {}
        self.statements: list = []

    def execute(self, sql, params=()):
        sql = " ".join(sql.split())
        p = list(params)
        self.statements.append((sql, p))
        if "FROM user_preferences" in sql:
            v = self.prefs.get((p[0], p[1]))
            return _Cur([] if v is None else [{"value": v}])
        assert "user_id = ?" in sql or "VALUES (?, ?, ?::jsonb)" in sql, f"unscoped statement: {sql}"
        if sql.startswith("INSERT INTO gratitude_entries"):
            import json
            uid, day, items = p
            self.rows[(uid, day)] = json.loads(items)
            return _Cur([{"entry_date": day, "items": self.rows[(uid, day)]}])
        uid = p[0]
        mine = sorted(((d, i) for (u, d), i in self.rows.items() if u == uid), reverse=True)
        if "entry_date = ?" in sql:
            mine = [(d, i) for d, i in mine if d == p[1]]
        elif "BETWEEN" in sql:
            mine = [(d, i) for d, i in mine if p[1] <= d <= p[2]]
        elif "entry_date < ?" in sql:
            mine = [(d, i) for d, i in mine if d < p[1]][:p[2]]
        else:
            mine = mine[:p[1]]
        return _Cur([{"entry_date": d, "items": i} for d, i in mine])

    def commit(self):
        pass

    def rollback(self):
        pass


DB = FakeDB()
ONE = User(email="one@example.com", name="One", picture="", user_id=1)
TWO = User(email="two@example.com", name="Two", picture="", user_id=2)
CURRENT = [ONE]


@contextmanager
def _ctx():
    yield DB


def _client():
    app = FastAPI()
    app.include_router(R.router)
    app.dependency_overrides[require_auth] = lambda: CURRENT[0]
    return TestClient(app, raise_server_exceptions=False)


@contextmanager
def env(reset=True):
    if reset:
        DB.prefs.clear()
        DB.rows.clear()
    CURRENT[0] = ONE
    with patched(R, "get_db_context", _ctx), patched(R, "today_for", lambda c, u: TODAY):
        yield


def on(uid, val=True):
    DB.prefs[(uid, "gratitude.enabled")] = val


ITEMS = ["coffee", "a long walk", "  Taylor's laugh  "]


def test_every_route_is_404_while_off():
    client = _client()
    routes = [(m, r.path) for r in R.router.routes if isinstance(r, APIRoute) for m in r.methods]
    check("the router has today, history, get and put", len(routes) == 4, routes)
    for val in (None, False, 0, "yes", [True]):
        with env():
            if val is not None:
                on(1, val)
            DB.rows[(1, TODAY)] = ["x", "y", "z"]
            for method, path in routes:
                url = path.replace("{day}", "2026-10-19")
                r = client.request(method, url, json={"items": ITEMS})
                check(f"off ({val!r}): {method} {path} is 404 Not Found",
                      r.status_code == 404 and r.json() == {"detail": "Not Found"}, (r.status_code, r.text))
            check(f"off ({val!r}): nothing written", DB.rows == {(1, TODAY): ["x", "y", "z"]})


def test_upsert_edit_history():
    client = _client()
    with env():
        on(1)
        r = client.get("/api/gratitude/today")
        check("today before writing: entry null, default time",
              r.status_code == 200 and r.json() == {"date": "2026-10-19", "entry": None, "time": "21:00"}, r.text)
        DB.prefs[(1, "gratitude.time")] = "07:30"
        r = client.put("/api/gratitude/2026-10-19", json={"items": ["  quiet morning walk\nwith coffee  "]})
        check("PUT single-field multiline entry saves, trimmed", r.status_code == 200 and r.json() == {
            "date": "2026-10-19", "items": ["quiet morning walk\nwith coffee"]}, r.text)
        r = client.put("/api/gratitude/2026-10-19", json={"items": ["one", "two"]})
        check("PUT 2-item entry saves", r.status_code == 200 and r.json()["items"] == ["one", "two"], r.text)
        r = client.put("/api/gratitude/2026-10-19", json={"items": ITEMS})
        check("PUT legacy 3-item entry saves, trimmed", r.status_code == 200 and r.json() == {
            "date": "2026-10-19", "items": ["coffee", "a long walk", "Taylor's laugh"]}, r.text)
        r = client.put("/api/gratitude/2026-10-19", json={"items": ["", "second thought", ""]})
        check("PUT again the same day edits it", r.status_code == 200 and r.json()["items"] == ["", "second thought", ""])
        check("still one row for the day", len([k for k in DB.rows if k[0] == 1]) == 1, DB.rows)
        r = client.get("/api/gratitude/today")
        check("today now has the entry and the saved time",
              r.json() == {"date": "2026-10-19", "entry": {"date": "2026-10-19", "items": ["", "second thought", ""]},
                           "time": "07:30"}, r.text)
        client.put("/api/gratitude/2026-10-18", json={"items": ["a", "b", "c"]})
        client.put("/api/gratitude/2026-10-17", json={"items": ["d", "e", "f"]})
        r = client.get("/api/gratitude/2026-10-18")
        check("GET a day", r.json() == {"date": "2026-10-18", "items": ["a", "b", "c"]}, r.text)
        r = client.get("/api/gratitude/2026-09-01")
        check("GET an empty day is null", r.status_code == 200 and r.json() is None, r.text)
        r = client.get("/api/gratitude/history")
        check("history is newest first", [e["date"] for e in r.json()["entries"]]
              == ["2026-10-19", "2026-10-18", "2026-10-17"], r.text)
        r = client.get("/api/gratitude/history?limit=1")
        check("history limit", len(r.json()["entries"]) == 1)
        r = client.get("/api/gratitude/history?before=2026-10-18")
        check("history before is exclusive", [e["date"] for e in r.json()["entries"]] == ["2026-10-17"], r.text)
        check("history rejects a malformed before", client.get("/api/gratitude/history?before=soon").status_code == 400)
        check("history rejects limit 0", client.get("/api/gratitude/history?limit=0").status_code == 422)
        r = client.put("/api/gratitude/2026-10-20", json={"items": ["a", "", ""]})
        check("tomorrow (one day ahead) is allowed", r.status_code == 200, r.text)


def test_validation():
    client = _client()
    with env():
        on(1)
        cases = {
            "all blank": {"items": ["", "  ", "\n"]},
            "single blank": {"items": ["   \n\t  "]},
            "empty list": {"items": []},
            "four items": {"items": ["a", "b", "c", "d"]},
            "not strings": {"items": ["a", 2, "c"]},
            "single non-string": {"items": [123]},
            "item 0 over 2000": {"items": ["a" * 2001]},
            "item 1 over 2000": {"items": ["ok", "a" * 2001]},
            "item 2 over 2000": {"items": ["ok", "ok", "a" * 2001]},
            "item over 2000 after trim is fine only if trimmed": None,
            "no items": {},
            "items is a string": {"items": "abc"},
        }
        for name, body in cases.items():
            if body is None:
                r = client.put("/api/gratitude/2026-10-19", json={"items": ["  " + "a" * 2000 + "  "]})
                check("2000 characters after trimming is accepted", r.status_code == 200, r.text)
                continue
            r = client.put("/api/gratitude/2026-10-19", json=body)
            check(f"{name}: 400", r.status_code == 400, (r.status_code, r.text))
        r = client.put("/api/gratitude/2026-10-19", json={"items": ["a" * 2000]})
        check("exactly 2000 is accepted", r.status_code == 200)
        for day in ("yesterday", "2026-13-01", "2026-1-1", "20261019"):
            check(f"malformed date {day!r}: PUT 400",
                  client.put(f"/api/gratitude/{day}", json={"items": ["a", "", ""]}).status_code == 400)
            check(f"malformed date {day!r}: GET 400", client.get(f"/api/gratitude/{day}").status_code == 400)
        check("two days ahead: 400",
              client.put("/api/gratitude/2026-10-21", json={"items": ["a", "", ""]}).status_code == 400)
        check("a list body: 4xx", 400 <= client.put("/api/gratitude/2026-10-19", json=["a"]).status_code < 500)
        check("year 1999: 400", client.put("/api/gratitude/1999-01-01", json={"items": ["a", "", ""]}).status_code == 400)


def test_hostile_input():
    client = _client()
    with env():
        on(1)
        for name, item in (("NUL", "a\u0000b"), ("lone surrogate", "a\ud800b"), ("lone low surrogate", "\udfff"),
                           ("huge", "x" * 5_000_000), ("huge padding", " " * 100_000 + "a")):
            body = '{"items": ["%s", "", ""]}' % item.encode("unicode_escape").decode().replace("\\x00", "\\u0000") \
                if name != "huge" and name != "huge padding" else None
            if body is None:
                r = client.put("/api/gratitude/2026-10-19", json={"items": [item, "", ""]})
            else:
                r = client.put("/api/gratitude/2026-10-19", content=body, headers={"content-type": "application/json"})
            check(f"{name}: 400, never a 500", r.status_code in (400, 413), (r.status_code, r.text[:100]))
        for fn in ("clean_items",):
            for bad in ("a\x00", "\ud83d", "ok\udc00"):
                try:
                    G.clean_items([bad, "", ""])
                    check(f"clean_items refuses {bad!r}", False)
                except G.Invalid:
                    check(f"clean_items refuses {bad!r}", True)
        check("an emoji (a valid surrogate pair) is fine", G.clean_items(["\U0001F600", "", ""])[0] == "\U0001F600")
        check("nothing written by any of them", DB.rows == {})
        check("a null body is refused", client.put("/api/gratitude/2026-10-19", content="null",
                                                   headers={"content-type": "application/json"}).status_code in (400, 422))
        from backend.middleware.body_limit import BODY_LIMITS, BodyLimitMiddleware
        check("/api/gratitude/ is capped in BodyLimitMiddleware",
              BODY_LIMITS.get("/api/gratitude/") == R.MAX_BODY_BYTES)
        r_pad = client.put("/api/gratitude/2026-10-19", json={"items": ["ok"], "pad": "x" * 40_000})
        check("oversized padded body is refused at route level (413, never 200)",
              r_pad.status_code == 413, (r_pad.status_code, r_pad.text[:100]))
        app_with_mw = FastAPI()
        app_with_mw.add_middleware(BodyLimitMiddleware)
        app_with_mw.include_router(R.router)
        app_with_mw.dependency_overrides[require_auth] = lambda: CURRENT[0]
        r_mw = TestClient(app_with_mw, raise_server_exceptions=False).put(
            "/api/gratitude/2026-10-19", json={"items": ["ok"], "pad": "x" * 40_000})
        check("oversized padded body is refused by BodyLimitMiddleware with 413",
              r_mw.status_code == 413, (r_mw.status_code, r_mw.text[:100]))
        check("nothing written by oversized bodies", DB.rows == {})


def test_isolation():
    client = _client()
    with env():
        on(1)
        on(2)
        client.put("/api/gratitude/2026-10-19", json={"items": [SECRET, "", ""]})
        CURRENT[0] = TWO
        r = client.get("/api/gratitude/2026-10-19")
        check("person 2 does not see person 1's day", r.status_code == 200 and r.json() is None, r.text)
        check("person 2's history is empty", client.get("/api/gratitude/history").json() == {"entries": []})
        check("person 2's today is empty", client.get("/api/gratitude/today").json()["entry"] is None)
        client.put("/api/gratitude/2026-10-19", json={"items": ["theirs", "", ""]})
        check("person 2's write left person 1's row alone", DB.rows[(1, TODAY)] == [SECRET, "", ""], DB.rows)
        CURRENT[0] = ONE
        check("and person 1 reads their own", client.get("/api/gratitude/2026-10-19").json()["items"][0] == SECRET)
        # One person on, the other off.
        DB.prefs[(2, "gratitude.enabled")] = False
        CURRENT[0] = TWO
        check("person 2 off while person 1 is on: 404", client.get("/api/gratitude/today").status_code == 404)
    check("every statement the service ran names the owner",
          all("user_id" in s or "?::jsonb" in s for s, _ in DB.statements), [s for s, _ in DB.statements][:3])


def test_off_then_on_keeps_data():
    client = _client()
    with env():
        on(1)
        client.put("/api/gratitude/2026-10-19", json={"items": ["kept", "", ""]})
        on(1, False)
        check("off: 404", client.get("/api/gratitude/2026-10-19").status_code == 404)
        on(1, True)
        check("on again: the day is back", client.get("/api/gratitude/2026-10-19").json()["items"][0] == "kept")


def test_preferences():
    check("defaults", P.DEFAULTS["gratitude.enabled"] is False and P.DEFAULTS["gratitude.time"] == "21:00")
    check("gratitude.enabled is a boolean key", "gratitude.enabled" in P.BOOLEAN_KEYS)
    for bad in ("true", 1, 0, None, "on", [True]):
        try:
            P.set_preferences(P.PreferenceUpdate(values={"gratitude.enabled": bad}), user=ONE)
            check(f"gratitude.enabled={bad!r} refused", False)
        except HTTPException as e:
            check(f"gratitude.enabled={bad!r} refused with 400", e.status_code == 400)
        except Exception as e:  # noqa: BLE001 — reached the database
            check(f"gratitude.enabled={bad!r} refused", False, repr(e))
    for bad in ("24:00", "9:00", "12:60", "21:00:00", "noon", "", 2100, None, "21.00", "-1:00", "２１:００"):
        try:
            P.set_preferences(P.PreferenceUpdate(values={"gratitude.time": bad}), user=ONE)
            check(f"gratitude.time={bad!r} refused", False)
        except HTTPException as e:
            check(f"gratitude.time={bad!r} refused with 400", e.status_code == 400)
        except Exception as e:  # noqa: BLE001
            check(f"gratitude.time={bad!r} refused", False, repr(e))
    check("00:00 and 23:59 are valid", G.valid_time("00:00") and G.valid_time("23:59") and G.valid_time("21:00"))


def test_diary_carries_gratitude_only_while_on():
    with env():
        DB.rows[(1, TODAY)] = ["a", "b", "c"]
        on(1, False)
        check("off: the diary gets nothing", DI._gratitude(DB, 1, [TODAY]) == {})
        on(1)
        check("on: the day's three lines", DI._gratitude(DB, 1, [TODAY]) == {"2026-10-19": ["a", "b", "c"]})
        check("another person's on does not leak in", DI._gratitude(DB, 2, [TODAY]) == {})
    fields = DI.DiaryEntry.model_fields if hasattr(DI.DiaryEntry, "model_fields") else DI.DiaryEntry.__fields__
    check("DiaryEntry has an optional gratitude field", "gratitude" in fields)
    e = DI.DiaryEntry(entry_date="2026-10-19", content="x")
    check("it defaults to null", e.gratitude is None)


def test_daily_wiki_page_carries_gratitude_only_while_on():
    from backend.routers import wiki as W
    daily = {"is_daily": True, "title": TODAY.isoformat()}
    with env():
        DB.rows[(1, TODAY)] = ["a", "b", "c"]
        on(1, False)
        check("off: no gratitude on the daily page", W._gratitude_for_daily(DB, 1, daily) is None)
        on(1)
        check("on: the day's three lines", W._gratitude_for_daily(DB, 1, daily) == ["a", "b", "c"])
        check("a non-daily page gets none", W._gratitude_for_daily(DB, 1, {"is_daily": False, "title": "x"}) is None)
        check("another person gets none", W._gratitude_for_daily(DB, 2, daily) is None)


# ── MCP ────────────────────────────────────────────────────────────────────

def _async(v):
    async def f(*a, **k):
        return v
    return f


def _mcp(body, is_on: bool, events: list):
    with patched(M, "_gratitude_on", _async(is_on)), patched(M, "_glp1_on", _async(False)), \
            patched(M, "_mike_only_on", _async(False)), \
            patched(A, "_enqueue", lambda ev, props, who: events.append((ev, props or {}))):
        return asyncio.run(M.handle_request(body, "someone@example.com", 7))


def test_mcp_gating():
    ev_off, ev_on = [], []
    off = _mcp({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, False, ev_off)
    onn = _mcp({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, True, ev_on)
    names_off = {t["name"] for t in off["result"]["tools"]}
    names_on = {t["name"] for t in onn["result"]["tools"]}
    check("off: not in tools/list", "get_gratitude" not in names_off)
    check("on: listed", "get_gratitude" in names_on)
    check("it has a schema and a function", "get_gratitude" in M.TOOL_DESCRIPTIONS and "get_gratitude" in M.TOOLS)
    count = lambda ev: [p["$mcp_tool_count"] for e, p in ev if e == "$mcp_tools_list"]  # noqa: E731
    check("never counted in $mcp_tool_count", count(ev_off) == count(ev_on) == [len(names_off)], (count(ev_off), count(ev_on)))
    events: list = []
    called: list = []
    with patched(M, "TOOLS", dict(M.TOOLS, get_gratitude=lambda **k: called.append(k) or "{}")):
        out = _mcp({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                    "params": {"name": "get_gratitude", "arguments": {}}}, False, events)
    check("off: refused as an unknown tool and not run", out.get("error", {}).get("code") == -32601 and not called, out)
    check("off: no analytics event for the refused call", events == [], events)
    events = []
    with patched(M, "TOOLS", dict(M.TOOLS, get_gratitude=lambda **k: called.append(k) or "{}")):
        _mcp({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
              "params": {"name": "get_gratitude", "arguments": {}}}, True, events)
    check("on: runs, and sends no analytics event", called and events == [], (called, events))


def test_tool_refuses_itself_and_is_tenant_scoped():
    import dna_server as D
    seen = {}

    class Conn(FakeDB):
        def close(self):
            pass

    c = Conn()
    c.rows[(1, TODAY)] = ["mine", "", ""]
    c.rows[(2, TODAY)] = [SECRET, "", ""]
    uid = [1]
    with patched(D, "get_db", lambda: c), patched(D, "current_user_id", lambda: uid[0]), \
            patched(D, "_local_today", lambda: TODAY):
        out = D.get_gratitude_entries()
        check("the tool refuses by itself while off", out == "Error: Unknown tool: get_gratitude_entries", out)
        c.prefs[(1, "gratitude.enabled")] = True
        out = D.get_gratitude_entries()
        check("on: my day", "mine" in out and SECRET not in out, out)
        uid[0] = 2
        out = D.get_gratitude_entries()
        check("person 2 is still off: refused, and nothing of person 1's", SECRET not in out and "mine" not in out, out)
        c.prefs[(2, "gratitude.enabled")] = True
        out = D.get_gratitude_entries(start_date="2026-10-01", end_date="2026-10-19")
        check("person 2 on: only their own", SECRET in out and "mine" not in out, out)
        check("a malformed date is an error, not a crash", D.get_gratitude_entries(start_date="soon").startswith("Error"))
        check("an inverted range is an error",
              D.get_gratitude_entries(start_date="2026-10-19", end_date="2026-10-01").startswith("Error"))
        # The diary tools add the day's lines only while on.
        check("diary helper: person 2's own day", D._gratitude_for_days(c, ["2026-10-19"]) == {"2026-10-19": [SECRET, "", ""]})
        uid[0] = 1
        c.prefs[(1, "gratitude.enabled")] = False
        check("diary helper: off adds nothing", D._gratitude_for_days(c, ["2026-10-19"]) == {})
    check("the table is pref-gated for the SQL tool", D._SQL_PREF_GATED.get("gratitude_entries") == "gratitude.enabled"
          and "gratitude_entries" in D._SQL_OWNED_TABLES)


def test_no_item_text_in_logs_and_no_analytics():
    client = _client()
    records: list = []

    class H(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    h = H()
    logging.getLogger().addHandler(h)
    logging.getLogger().setLevel(logging.DEBUG)
    try:
        with env():
            on(1)

            def boom(*a, **k):
                raise RuntimeError(f"row refused: {SECRET}")
            with patched(G, "upsert", boom):
                r = client.put("/api/gratitude/2026-10-19", json={"items": [SECRET, "", ""]})
            check("a database error answers a bare 500", r.status_code == 500 and SECRET not in r.text, r.text)
            client.put("/api/gratitude/2026-10-19", json={"items": [SECRET, "", ""]})
            client.get("/api/gratitude/today")
    finally:
        logging.getLogger().removeHandler(h)
    check("no log line carries item text", not any(SECRET in m for m in records), records)
    for rel in ("backend/routers/gratitude.py", "backend/services/gratitude.py"):
        code = "\n".join(l.split("#")[0] for l in (ROOT / rel).read_text().splitlines())
        import re
        check(f"{rel}: no analytics, mail or push",
              not re.search(r"import[^\n]*\b(analytics|funnel)\b|\banalytics\.|capture\(|track\(|posthog|mail\.enqueue|send_push",
                            code, re.I))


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
