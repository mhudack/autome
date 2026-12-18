#!/usr/bin/env python3
"""No function uses a global name its module never binds (HUD-493).

`backend/database.py` `_ensure_policies_on_owner` used `Path` and `sys`; the
module imported neither. The NameError was raised inside a `try` that printed
one line and carried on, so the startup step that gives a new table its
row-level security policies never ran. Nothing failed until a migration added
a table (m248, Nov 27 2026): the boot gate found it unpoliced, refused to
start, and production was down for fourteen minutes.

A NameError is only raised when the line runs, and a broad `except` hides it
when it does. So this reads the source instead: Python's own `symtable` says
which names each scope takes from the module's globals, and each must be
bound somewhere in the module (assignment, import, def, class, or a `global`
statement in a function that assigns it) or be a builtin.

Covers the first-party Python: backend/, pipeline/, mcp_server/, scripts/.
A module with a star import, or that writes to `globals()`, can bind names
this can't see and is skipped; SKIPPED must only shrink.

It asks "is this name bound anywhere in the module", not "is it bound by the
time this line runs": a name bound only in a branch that isn't taken, or
deleted, still passes. If it flags a name you bind some way it can't see
(`exec`, `setattr` on the module), bind it plainly at module level too
(`name = None` before the dynamic binding) rather than adding a skip.
"""

from __future__ import annotations

import builtins
import symtable
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIRS = ("backend", "pipeline", "mcp_server", "scripts")
MODULE_NAMES = {"__file__", "__name__", "__doc__", "__package__", "__spec__", "__loader__",
                "__builtins__", "__path__", "__annotations__", "__debug__", "__class__"}
BUILTINS = set(dir(builtins)) | MODULE_NAMES
# Modules the check can't read (see `undefined`). By name, so a production
# module can't take the place of a test that stops being skipped.
SKIPPED = {
    "backend/routers/test_demo_units.py", "backend/routers/test_units_prefs.py",
    "backend/services/test_body_trend.py", "backend/services/test_digest_labs.py",
    "backend/services/test_glp1_pg.py", "backend/services/test_has_any_pg.py",
    "backend/services/test_lab_units.py", "backend/services/test_support_pg.py",
    "backend/services/test_units.py", "backend/services/test_weekly_digest_pg.py",
    "backend/test_no_undefined_names.py",
}

failures: list[str] = []


def check(name, cond, detail=""):
    if not cond:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def undefined(source: str, filename: str) -> list[tuple[str, int, str]] | None:
    """[(name, line of the scope, scope name)] or None when the module can
    bind names out of sight."""
    if "import *" in source or "globals()[" in source or "globals().update" in source:
        return None
    top = symtable.symtable(source, filename, "exec")

    bound = set()
    for s in top.get_symbols():
        if s.is_assigned() or s.is_imported() or s.is_namespace():
            bound.add(s.get_name())

    def scopes(table):
        for child in table.get_children():
            yield child
            yield from scopes(child)

    # `global x` in a function that assigns x binds it at module level.
    for t in scopes(top):
        for s in t.get_symbols():
            if s.is_declared_global() and s.is_assigned():
                bound.add(s.get_name())

    out = []
    for s in top.get_symbols():
        if s.is_referenced() and s.get_name() not in bound and s.get_name() not in BUILTINS:
            out.append((s.get_name(), 1, "<module>"))
    for t in scopes(top):
        for s in t.get_symbols():
            if s.is_global() and s.is_referenced() and s.get_name() not in bound and s.get_name() not in BUILTINS:
                out.append((s.get_name(), t.get_lineno(), t.get_name()))
    return sorted(set(out), key=lambda r: (r[1], r[0]))


def test_no_scope_uses_a_global_its_module_never_binds():
    files = sorted(p for d in DIRS for p in (ROOT / d).rglob("*.py")
                   if "__pycache__" not in p.parts and ".venv" not in p.parts and "node_modules" not in p.parts)
    check("found the first-party files", len(files) > 300, str(len(files)))
    found, skipped = [], []
    for f in files:
        rel = str(f.relative_to(ROOT))
        got = undefined(f.read_text(), rel)
        if got is None:
            skipped.append(rel)
            continue
        for name, line, scope in got:
            found.append(f"{rel}:{line}: `{name}` is used in {scope}() but never bound in the module")
    for line in found:
        print(f"  FAIL {line}")
    check("no scope uses a global name its module never binds", not found, f"({len(found)})")
    extra = sorted(set(skipped) - SKIPPED)
    check("no module is skipped that wasn't on Nov 27 2026: a skipped module is unchecked", not extra, str(extra))
    stale = sorted(SKIPPED - set(skipped))
    check("and SKIPPED lists nothing that is checked now (take it off the list)", not stale, str(stale))
    not_tests = [s for s in skipped if not Path(s).name.startswith("test_")]
    check("and only test files are skipped", not not_tests, str(not_tests))
    print(f"  ok   {len(files)} files read, {len(skipped)} skipped (star import or globals() writes)")


def test_the_check_catches_what_it_is_for():
    bug = (
        "import os\n"
        "def upkeep(conn):\n"
        "    try:\n"
        "        d = str(Path(__file__).parent)\n"      # Path: never imported
        "        if d not in sys.path:\n"               # sys: never imported
        "            sys.path.insert(0, d)\n"
        "        return os.getcwd(), len(d), helper(), LATER, cache\n"
        "    except Exception as e:\n"
        "        print(e)\n"
        "def helper():\n"
        "    global cache\n"
        "    cache = 1\n"
        "    return [x for x in range(3)]\n"
        "LATER = 2\n"
    )
    got = undefined(bug, "bug.py")
    check("the HUD-493 bug is caught: both names, in the function that uses them",
          got == [("Path", 2, "upkeep"), ("sys", 2, "upkeep")], str(got))
    fixed = "import sys\nfrom pathlib import Path\n" + bug
    check("and the fix clears it", undefined(fixed, "fixed.py") == [], str(undefined(fixed, "fixed.py")))
    check("a name used at module level and never bound is caught",
          undefined("x = nope + 1\n", "m.py") == [("nope", 1, "<module>")], str(undefined("x = nope + 1\n", "m.py")))
    check("a name bound only as a local of another function doesn't count",
          undefined("def a():\n    v = 1\ndef b():\n    return v\n", "m.py") == [("v", 3, "b")])
    check("a module with a star import is skipped, not guessed at",
          undefined("from os import *\ndef f():\n    return getcwd()\n", "m.py") is None)
    print("  ok   the check catches an unimported name in a function and at module level")


def _run() -> int:
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(name)
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                check(f"{name} raised", False, repr(e))
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
