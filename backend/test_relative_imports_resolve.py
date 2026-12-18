#!/usr/bin/env python3
"""Every first-party import in backend/ and pipeline/ names a module and a name that exist (HUD-491).

`backend/routers/supplements.py` imported `cap_buffered_timeout` from
`..utils.timeouts`, a module that was never there. The import sat inside the
route function, so the app started, every test that only imported the router
passed, and the two routes answered 500 in production until something called
them.

This reads the source, so an import inside a function, a branch or a `try` is
checked the same as one at the top of a file, without running anything.
Relative imports are checked, and absolute ones that start `backend.` or
`pipeline.` (`from backend.services import x`).
A name counts as present when the target module binds it at top level (def,
class, assignment, import) or is a package holding a submodule of that name.
A module that defines `__getattr__` or star-imports can supply names this
can't see, so only its existence is checked.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIRST_PARTY = ("backend", "pipeline")

failures: list[str] = []


def check(name, cond, detail=""):
    if not cond:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def module_file(parts: list[str]) -> Path | None:
    """The file for a dotted path under the repo root, or None."""
    base = ROOT.joinpath(*parts)
    if base.with_suffix(".py").is_file():
        return base.with_suffix(".py")
    if (base / "__init__.py").is_file():
        return base / "__init__.py"
    if base.is_dir():          # a namespace package: a directory with no __init__.py
        return base
    return None


_bindings: dict[Path, tuple[set[str], bool]] = {}


def bindings(path: Path) -> tuple[set[str], bool]:
    """(top-level names, whether more may exist than can be seen)."""
    if path in _bindings:
        return _bindings[path]
    names: set[str] = set()
    opaque = False
    if path.is_dir():
        _bindings[path] = (names, False)
        return _bindings[path]
    tree = ast.parse(path.read_text(), filename=str(path))

    def walk(body):
        nonlocal opaque
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(node.name)
                if node.name == "__getattr__":
                    opaque = True
            elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for t in targets:
                    for n in ast.walk(t):
                        if isinstance(n, ast.Name):
                            names.add(n.id)
            elif isinstance(node, ast.Import):
                for a in node.names:
                    names.add((a.asname or a.name).split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                for a in node.names:
                    if a.name == "*":
                        opaque = True
                    else:
                        names.add(a.asname or a.name)
            elif isinstance(node, (ast.If, ast.Try, ast.With, ast.For, ast.While)):
                for field in ("body", "orelse", "finalbody"):
                    walk(getattr(node, field, []) or [])
                for h in getattr(node, "handlers", []) or []:
                    walk(h.body)
            elif isinstance(node, ast.Global):
                names.update(node.names)
    walk(tree.body)
    # A name a function declares `global` and assigns exists once that runs.
    for node in ast.walk(tree):
        if isinstance(node, ast.Global):
            names.update(node.names)
    _bindings[path] = (names, opaque)
    return _bindings[path]


def problems(path: Path) -> list[str]:
    out = []
    rel = path.relative_to(ROOT)
    pkg = list(rel.parts[:-1])
    tree = ast.parse(path.read_text(), filename=str(path))
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        if node.level == 0:
            first = (node.module or "").split(".")[0]
            if first not in FIRST_PARTY:
                continue
            parts = node.module.split(".")
            dotted = node.module
            out.extend(_check_names(rel, node, parts, dotted))
            continue
        # pkg[0] is "backend", the top-level package: Python refuses a
        # relative import that climbs past it, whatever sits at the repo root.
        if node.level - 1 >= len(pkg):
            out.append(f"{rel}:{node.lineno}: relative import climbs above the top-level package")
            continue
        base = pkg[:len(pkg) - (node.level - 1)]
        parts = base + (node.module.split(".") if node.module else [])
        dotted = "." * node.level + (node.module or "")
        out.extend(_check_names(rel, node, parts, dotted))
    return out


def _check_names(rel, node, parts: list[str], dotted: str) -> list[str]:
    target = module_file(parts)
    if target is None:
        return [f"{rel}:{node.lineno}: `from {dotted} import …`: no module {'/'.join(parts)}"]
    names, opaque = bindings(target)
    out = []
    for a in node.names:
        if a.name == "*" or opaque or a.name in names:
            continue
        if module_file(parts + [a.name]) is not None:      # a submodule
            continue
        out.append(f"{rel}:{node.lineno}: `from {dotted} import {a.name}`: "
                   f"{target.relative_to(ROOT)} has no `{a.name}`")
    return out


def test_every_relative_import_resolves():
    files = sorted(p for d in FIRST_PARTY for p in (ROOT / d).rglob("*.py") if "__pycache__" not in p.parts)
    check("found the backend's and the pipeline's files", len(files) > 100, str(len(files)))
    found = [line for f in files for line in problems(f)]
    for line in found:
        print(f"  FAIL {line}")
    check("every first-party import in backend/ and pipeline/ names a module and a name that exist",
          not found, f"({len(found)})")
    print(f"  ok   {len(files)} files read")


def test_the_check_catches_what_it_is_for():
    import tempfile
    global ROOT
    saved = ROOT
    with tempfile.TemporaryDirectory() as tmp:
        ROOT = Path(tmp)
        try:
            (ROOT / "backend" / "routers").mkdir(parents=True)
            (ROOT / "backend" / "services").mkdir()
            (ROOT / "backend" / "services" / "chan.py").write_text(
                "def cap(x):\n    return x\ntry:\n    import fast\nexcept ImportError:\n    fast = None\n")
            (ROOT / "backend" / "services" / "lazy.py").write_text("def __getattr__(name):\n    return 1\n")
            (ROOT / "backend" / "routers" / "r.py").write_text(
                "def route():\n"
                "    from ..utils.timeouts import cap\n"        # no such module
                "    from ..services.chan import cap, fast\n"   # fine
                "    from ..services.chan import nope\n"        # no such name
                "    from ..services import chan\n"             # a submodule
                "    from ..services.lazy import anything\n"    # can't be seen; allowed
                "    from . import missing\n"                   # no such submodule
                "    from ... import backend\n"                 # above the top-level package
                "    from backend.services.chan import cap\n"   # absolute, fine
                "    from backend.utils.timeouts import cap\n"  # absolute, no such module
                "    from requests import get\n")               # third party: not ours to check
            got = problems(ROOT / "backend" / "routers" / "r.py")
        finally:
            ROOT = saved
            _bindings.clear()
    check("a function-level import of a module that isn't there is caught (the HUD-491 bug)",
          any(":2:" in g and "no module backend/utils/timeouts" in g for g in got), str(got))
    check("a name the module doesn't define is caught", any(":4:" in g and "no `nope`" in g for g in got), str(got))
    check("a submodule that isn't there is caught", any(":7:" in g and "missing" in g for g in got), str(got))
    check("an import that climbs above backend/ is caught, even if the name exists at the repo root",
          any(":8:" in g and "climbs above" in g for g in got), str(got))
    check("an absolute first-party import of a module that isn't there is caught",
          any(":10:" in g and "no module backend/utils/timeouts" in g for g in got), str(got))
    check("and nothing that resolves, or isn't ours, is reported", len(got) == 5, str(got))
    print("  ok   the check catches a missing module, a missing name and a missing submodule")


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
