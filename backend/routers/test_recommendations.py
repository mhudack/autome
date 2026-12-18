#!/usr/bin/env python3
"""Books, movies and TV recommendations without a database (HUD-392).

  validation   the pure rules in backend/services/recommendations.py
  routes       /api/recommendations maps the service's refusals to 400/404/409,
               passes a PATCH only the fields it carried, and needs sign-in
  MCP          the four tools are registered, described and discoverable
  logs         no log line carries a title

The real table, the upsert, completed_at and ownership run against Postgres in
backend/services/test_recommendations_pg.py.

    .venv/bin/python backend/routers/test_recommendations.py
"""

from __future__ import annotations

import logging
import os
import sys
import types
from contextlib import contextmanager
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

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:300]}"))
    if not cond:
        failures.append(name)


def refused(fn, *a, **k):
    from backend.services import recommendations as R
    try:
        fn(*a, **k)
    except R.Invalid as e:
        return e.detail
    return None


def test_validation():
    from backend.services import recommendations as R
    ok = R.clean_new("book", "  Dune   ", " Frank Herbert ", 1965, " fits ", None, None)
    check("trims, collapses a title's spaces, keeps the rest", ok == {
        "media_type": "book", "title": "Dune", "creator": "Frank Herbert", "year": 1965,
        "why": "fits", "where_to_watch": None, "recommended_by": None}, ok)
    check("media_type is case-folded", R.clean_new("TV", "x")["media_type"] == "tv")
    check("year may be absent, blank or a digit string",
          R.clean_new("tv", "x")["year"] is None and R.clean_new("tv", "x", year="")["year"] is None
          and R.clean_new("tv", "x", year="1999")["year"] == 1999)
    check("blank optional text is None", R.clean_new("tv", "x", creator="  ")["creator"] is None)
    for label, args in {
        "unknown media_type": ("podcast", "x"),
        "missing media_type": (None, "x"),
        "missing title": ("book", None),
        "blank title": ("book", "   "),
        "long title": ("book", "x" * 301),
        "huge title": ("book", "x" * 5000),
        "title not text": ("book", 5),
        "NUL in title": ("book", "a\x00b"),
        "lone surrogate": ("book", "a\ud800b"),
        "year too early": ("book", "x", None, 999),
        "year too late": ("book", "x", None, 2201),
        "year bool": ("book", "x", None, True),
        "year text": ("book", "x", None, "soon"),
        "year float": ("book", "x", None, 1999.5),
        "long why": ("book", "x", None, None, "w" * 1001),
        "long creator": ("book", "x", "c" * 301),
    }.items():
        check(f"refuses {label}", refused(R.clean_new, *args) is not None)
    check("a title of exactly 300 is fine", R.clean_new("book", "x" * 300)["title"] == "x" * 300)

    c = R.clean_changes({"status": "done", "rating": "loved", "notes": " n ", "year": None})
    check("clean_changes keeps only the keys given", c == {"status": "done", "rating": "loved",
                                                           "notes": "n", "year": None}, c)
    check("rating null clears", R.clean_changes({"rating": None}) == {"rating": None})
    check("recommended_by blank restores the default",
          R.clean_changes({"recommended_by": " "}) == {"recommended_by": "Claude"})
    check("notes up to 4000", R.clean_changes({"notes": "n" * 4000})["notes"] == "n" * 4000)
    for label, ch in {
        "no fields": {}, "unknown field": {"user_id": 2}, "bad status": {"status": "paused"},
        "bad rating": {"rating": "great"}, "null status": {"status": None},
        "null title": {"title": None}, "long notes": {"notes": "n" * 4001},
        "id in the body": {"id": 3},
    }.items():
        check(f"update refuses {label}", refused(R.clean_changes, ch) is not None)
    check("ids: whole numbers only",
          R.clean_id(4) == 4 and R.clean_id("5") == 5
          and all(refused(R.clean_id, v) for v in (True, 0, -1, 1.5, "x", None, 2**40, "\u00b2", "\u0663",
                                                    "12345678901", "")))
    check("year: ASCII digits only", refused(R.clean_year, "\u0661\u0669\u0668\u0664") is not None
          and R.clean_year("1984") == 1984)
    check("error text never quotes the input",
          "SECRETTITLE" not in (refused(R.clean_new, "podcast", "SECRETTITLE") or "")
          and "SECRETTITLE" not in (refused(R.clean_new, "book", "SECRETTITLE" * 100) or ""))


class _FakeConn:
    def commit(self):
        pass


def test_routes_with_a_stand_in_service():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import backend.routers.recommendations as RT
    from backend.auth.dependencies import User, require_auth
    from backend.services import recommendations as R

    calls = []
    behaviour = {"raise": None}

    def fake(name):
        def f(conn, uid, *a, **k):
            calls.append((name, uid, a, k))
            if behaviour["raise"]:
                raise behaviour["raise"]
            return {"id": 1, "title": "t"} if name != "list_for" else []
        return f

    saved = {n: getattr(R, n) for n in ("add", "update", "delete", "list_for")}
    for n in saved:
        setattr(R, n, fake(n))
    orig_ctx = RT.get_db_context

    @contextmanager
    def ctx():
        yield _FakeConn()
    RT.get_db_context = ctx
    try:
        app = FastAPI()
        app.include_router(RT.router)
        client = TestClient(app, raise_server_exceptions=False)
        check("GET without sign-in is 401/403", client.get("/api/recommendations").status_code in (401, 403))
        check("POST without sign-in is 401/403",
              client.post("/api/recommendations", json={"media_type": "book", "title": "x"}).status_code in (401, 403))
        check("PATCH without sign-in is 401/403", client.patch("/api/recommendations/1", json={"notes": "a"}).status_code in (401, 403))
        check("DELETE without sign-in is 401/403", client.delete("/api/recommendations/1").status_code in (401, 403))
        check("nothing ran for the anonymous", calls == [], calls)

        app.dependency_overrides[require_auth] = lambda: User(email="a@r.test", name="A", picture="", user_id=77)
        r = client.get("/api/recommendations?media_type=book&include_dropped=false")
        check("GET: object with the list and a count", r.status_code == 200 and r.json() == {"recommendations": [], "count": 0}, r.text)
        check("GET passes the caller and filters",
              calls[-1] == ("list_for", 77, ("book", None, False, 500), {}), calls[-1])
        client.get("/api/recommendations")
        check("GET defaults: everything, dropped included", calls[-1][2] == (None, None, True, 500), calls[-1])
        check("GET limit above the cap is a 422", client.get("/api/recommendations?limit=9999").status_code == 422)

        r = client.post("/api/recommendations", json={"media_type": "movie", "title": "Heat", "year": 1995})
        check("POST adds as the caller", r.status_code == 200 and calls[-1][0] == "add" and calls[-1][1] == 77
              and calls[-1][3]["title"] == "Heat" and calls[-1][3]["year"] == 1995, calls[-1])
        check("POST can't set the owner, status or rating",
              set(calls[-1][3]) == {"media_type", "title", "creator", "year", "why", "where_to_watch", "recommended_by"})

        client.patch("/api/recommendations/9", json={"status": "done", "rating": None})
        check("PATCH carries exactly the fields sent (null included)",
              calls[-1] == ("update", 77, (9, {"status": "done", "rating": None}), {}), calls[-1])
        check("PATCH id must be an integer", client.patch("/api/recommendations/abc", json={"notes": "x"}).status_code == 422)

        behaviour["raise"] = R.Invalid("rating", "can only be set when status is done or dropped")
        r = client.patch("/api/recommendations/9", json={"rating": "loved"})
        check("Invalid is a 400 with the reason", r.status_code == 400 and "rating" in r.json()["detail"], r.text)
        r = client.post("/api/recommendations", json={"media_type": "x", "title": "t"})
        check("POST Invalid is a 400", r.status_code == 400)
        behaviour["raise"] = R.NotFound("x")
        check("PATCH of a missing or foreign id is a 404", client.patch("/api/recommendations/9", json={"notes": "a"}).status_code == 404)
        check("DELETE of a missing or foreign id is a 404", client.delete("/api/recommendations/9").status_code == 404)
        behaviour["raise"] = R.Conflict("another item already has that type, title and year")
        check("a rename onto another item is a 409", client.patch("/api/recommendations/9", json={"title": "z"}).status_code == 409)

        SECRET = "SECRETTITLE-xyz"
        records: list[str] = []

        class H(logging.Handler):
            def emit(self, rec):
                records.append(rec.getMessage())
        h = H()
        logging.getLogger().addHandler(h)
        behaviour["raise"] = RuntimeError(f"duplicate key ({SECRET})")
        try:
            r = client.post("/api/recommendations", json={"media_type": "book", "title": SECRET})
        finally:
            logging.getLogger().removeHandler(h)
        check("a database failure is a 500 that quotes nothing",
              r.status_code == 500 and SECRET not in r.text, r.text)
        check("no log line carries a title", not any(SECRET in m for m in records), records)
    finally:
        for n, f in saved.items():
            setattr(R, n, f)
        RT.get_db_context = orig_ctx


def test_mcp_tools_are_registered():
    import dna_server as D
    from backend.routers import mcp as M
    names = ("get_recommendations", "manage_recommendation")
    for n in names:
        check(f"{n}: in TOOLS and TOOL_DESCRIPTIONS",
              n in M.TOOLS and n in M.TOOL_DESCRIPTIONS and callable(M.TOOLS[n]))
        check(f"{n}: schema is an object", M.TOOL_DESCRIPTIONS[n]["inputSchema"]["type"] == "object")
    for fn_name in ("add_recommendation", "list_recommendations", "update_recommendation", "delete_recommendation"):
        check(f"{fn_name}: underlying dna_server function exists", callable(getattr(D, fn_name, None)))
    manage = M.TOOL_DESCRIPTIONS["manage_recommendation"]
    d = manage["description"].lower()
    check("manage tells Claude when to call it", "whenever" in d and "recommend" in d and "want to read or watch" in d)
    check("manage requires action", manage["inputSchema"]["required"] == ["action"])
    check("manage offers the media types",
          manage["inputSchema"]["properties"]["media_type"]["enum"] == ["book", "movie", "tv"])
    check("manage offers add/update/delete actions",
          manage["inputSchema"]["properties"]["action"]["enum"] == ["add", "update", "delete"])
    # Errors from the wrappers are text, not exceptions, and quote nothing.
    D.set_caller_email("a@r.test", 77)
    out = D.add_recommendation("podcast", "SECRETTITLE")
    check("a bad media_type is an 'Error:' string", out.startswith("Error: media_type") and "SECRETTITLE" not in out, out)
    check("a bad update is an 'Error:' string", D.update_recommendation(1).startswith("Error:"))


def test_remote_update_forwards_explicit_nulls():
    import asyncio
    import remote_server as RSV
    sent = []
    orig = RSV.call_remote_tool_content
    RSV.call_remote_tool_content = lambda name, **kw: sent.append((name, kw)) or "ok"
    try:
        RSV.manage_recommendation("update", id=5, rating=None, notes=None, status="queued")
        check("explicit None is forwarded as null, given values too, omitted ones not",
              sent[-1] == ("manage_recommendation", {"action": "update", "id": 5, "rating": None, "notes": None, "status": "queued"}), sent[-1])
        RSV.manage_recommendation("update", id=5, year=None)
        check("only the cleared field is forwarded", sent[-1][1] == {"action": "update", "id": 5, "year": None}, sent[-1])
        RSV.manage_recommendation("update", id=5)
        check("nothing else is forwarded when nothing is passed", sent[-1][1] == {"action": "update", "id": 5}, sent[-1])
        RSV.manage_recommendation("add", media_type="book", title="T")
        check("add still omits what it wasn't given", sent[-1][1] == {"action": "add", "media_type": "book", "title": "T"}, sent[-1])
    finally:
        RSV.call_remote_tool_content = orig
    tools = asyncio.run(RSV.mcp.list_tools())
    t = [x for x in tools if x.name == "manage_recommendation"]
    check("the proxy still lists manage_recommendation with a schema", len(t) == 1 and "id" in t[0].inputSchema["properties"])


def test_mcp_error_is_scrubbed():
    import asyncio
    from backend.routers import mcp as M
    check("the tools are in RECOMMENDATION_TOOLS", M.RECOMMENDATION_TOOLS == frozenset(
        {"get_recommendations", "manage_recommendation"}))
    SECRET = "SECRETTITLE-row"
    orig = M.TOOLS["manage_recommendation"]

    def boom(**kw):
        raise RuntimeError(f"insert failed, detail: ({SECRET})")
    M.TOOLS["manage_recommendation"] = boom
    records: list[str] = []

    class H(logging.Handler):
        def emit(self, rec):
            records.append(rec.getMessage() + (str(rec.exc_info) if rec.exc_info else ""))
    h = H()
    M.logger.addHandler(h)
    try:
        out = M._call_tool(1, "manage_recommendation", {"action": "add", "media_type": "book", "title": SECRET}, "a@r.test", 77)
    finally:
        M.logger.removeHandler(h)
        M.TOOLS["manage_recommendation"] = orig
    text = str(out)
    check("the caller gets a generic error with no row text", "error" in text.lower() and SECRET not in text, text)
    check("the log names the error class and no row text", records and not any(SECRET in r for r in records), records)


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
