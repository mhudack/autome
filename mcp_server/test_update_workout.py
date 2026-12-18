#!/usr/bin/env python3
"""Editing a workout through the MCP tool.

The session-level fields: what it was called, when it happened, how long it
ran, and the note attached to it. Sets are deliberately out of scope — that is
a different shape of edit and the app already has a screen for it.

Three things here are easy to get wrong in ways nothing would notice:

  * `start_time` is stored as naive UTC with the wall-clock zone in its own
    column. Reading it back without attaching UTC first makes astimezone treat
    it as local and shifts every conversion by the offset — which is how a New
    York evening ends up filed on the following day.
  * `end_time` is derived from start plus duration. Change either half and
    forget the other and the session reads as starting at one time and ending
    relative to where it used to be.
  * a workout imported from Apple Health has its name, times and duration
    rewritten by the next sync. Accepting an edit to those would look like it
    worked and be undone silently.
"""

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

SERVER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dna_server.py")
ROUTER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "backend", "routers", "mcp.py")
REMOTE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "remote_server.py")

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def body():
    with open(SERVER) as fh:
        src = fh.read()
    start = src.index("def update_workout(")
    return src[start:src.index("\ndef ", start + 10)]


# ─── Registered everywhere it has to be ───────────────────────────────────

def test_registered_in_all_three_places():
    """The implementation, the HTTP router's name->function map and its
    schema, and the remote wrapper. Miss one and the tool exists but cannot be
    called, or is callable and undocumented."""
    from backend.routers import mcp as M
    with open(REMOTE) as fh:
        remote = fh.read()
    check("implemented", "def update_workout(" in open(SERVER).read())
    check("in the name->function map", "update_workout" in M.TOOLS and callable(M.TOOLS["update_workout"]))
    check("has an input schema", "update_workout" in M.TOOL_DESCRIPTIONS)
    check("exposed remotely", "def update_workout(" in remote)
    check("the remote forwards by name", 'call_remote_tool(\n        "update_workout"' in remote
          or 'call_remote_tool("update_workout"' in remote)


def test_the_schema_requires_an_id():
    from backend.routers import mcp as M
    schema = M.TOOL_DESCRIPTIONS["update_workout"]["inputSchema"]
    props = schema["properties"]
    check("workout_id is required", schema.get("required") == ["workout_id"], schema)
    check("nullable fields are declared nullable in published inputSchema",
          props["duration_minutes"]["type"] == ["number", "null"]
          and props["notes"]["type"] == ["string", "null"]
          and props["start_time"]["type"] == ["string", "null"],
          {k: props[k] for k in ("duration_minutes", "notes", "start_time")})


# ─── Tenancy ──────────────────────────────────────────────────────────────

def _sql_literals():
    """Every string literal in update_workout that names one of the tables.

    Read through ast rather than by regex over the source: two of these
    statements are written as adjacent literals across several lines and one is
    an f-string, and matching quote-to-quote splits them mid-statement. A
    fragment that ends before its WHERE clause reads as unscoped, and a test
    that cries wolf gets ignored.
    """
    import ast
    with open(SERVER) as fh:
        tree = ast.parse(fh.read())
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, ast.FunctionDef) and n.name == "update_workout")

    found = []

    def visit(node):
        if isinstance(node, ast.JoinedStr):
            found.append(ast.unparse(node))
            return  # its pieces are already covered by the whole
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            found.append(node.value)
            return
        for child in ast.iter_child_nodes(node):
            visit(child)

    visit(fn)
    return [t for t in found
            if "manual_workouts" in t or "manual_sets" in t]


def test_every_statement_is_scoped_to_the_caller():
    """Same rule as the rest of the server: an id-keyed read or write with no
    owner clause is one refactor away from returning somebody else's row."""
    statements = _sql_literals()
    for sql in statements:
        verb = sql.strip().split()[0].lstrip('f"\'').upper()
        table = "manual_sets" if "manual_sets" in sql else "manual_workouts"
        check(f"{verb} touching {table} is owner-scoped",
              "user_id = ?" in sql, repr(" ".join(sql.split())[:90]))
    check("found every statement", len(statements) >= 5,
          f"only {len(statements)} — the tool has more than that")


# ─── The behaviours that fail quietly ─────────────────────────────────────

def test_imported_workouts_refuse_the_overwritten_fields():
    b = body()
    check("healthkit is special-cased", 'source == "healthkit"' in b)
    check("the refusal names the fields", "_IMPORT_OVERWRITES" in b)
    check("and explains why", "sync" in b.lower() and "disappear" in b.lower(),
          "a bare refusal invites the caller to try again another way")

    with open(SERVER) as fh:
        src = fh.read()
    m = re.search(r"_IMPORT_OVERWRITES = \((.*?)\)", src, re.S)
    fields = set(re.findall(r'"(\w+)"', m.group(1)))
    # Exactly the columns routers/workouts.py rewrites on re-import, expressed
    # in this tool's argument names.
    check("name is protected", "name" in fields)
    check("duration is protected", "duration_minutes" in fields)
    check("the timing fields are protected",
          {"date", "start_time"} <= fields)
    check("notes is NOT protected — the importer does not touch it",
          "notes" not in fields)


def test_the_stored_instant_is_a_datetime_before_any_arithmetic():
    """The row hands `start_time` back as an ISO string.

    The moving branch reassigns it to a real datetime on its way through, so
    the only path that reached `started_utc + timedelta` still holding a string
    was a duration-only edit — and it raised there. Caught by calling the tool,
    not by reading it.
    """
    b = body()
    normalize = b.find("_parse_instant(started_utc)")
    arithmetic = b.find("started_utc + td(")
    check("it is parsed when it comes back as a string", normalize != -1)
    check("before end_time is derived from it", -1 < normalize < arithmetic,
          f"normalize at {normalize}, arithmetic at {arithmetic}")


def test_end_time_moves_with_either_half():
    b = body()
    check("end_time is recomputed when timing or duration changes",
          re.search(r'if moving or "duration_minutes" in supplied:', b) is not None,
          "otherwise a session ends relative to where it used to be")


def test_stored_timestamps_are_read_as_utc():
    b = body()
    check("a helper attaches UTC before converting",
          "replace(tzinfo=_timezone.utc).astimezone(" in b)
    check("it is used rather than a bare astimezone",
          b.count("_in_zone(") >= 3, f"{b.count('_in_zone(')} uses")


def test_duration_change_recomputes_calories():
    b = body()
    check("calories follow duration", "estimate_strength_calories" in b)
    check("computed from working sets only", "set_type = 'working'" in b)
    check("not recomputed for imported sessions", 'source != "healthkit"' in b,
          "the phone's own figure is better than an estimate from sets it has none of")


def test_an_empty_edit_is_refused():
    b = body()
    check("a call that changes nothing is an error",
          "nothing to change" in b,
          "silently succeeding tells the caller it worked")


def test_only_supplied_fields_are_touched():
    b = body()
    check("uses the _UNSET sentinel", "_UNSET" in b)
    check("filters to what was actually passed",
          "if v is not _UNSET" in b,
          "a default of None would read as 'clear this field'")


def _run():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            fn()
    print()
    if failures:
        print(f"\033[31m{len(failures)} failed\033[0m: {', '.join(failures)}")
        return 1
    print("\033[32mall passed\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
