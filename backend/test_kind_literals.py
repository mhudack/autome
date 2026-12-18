#!/usr/bin/env python3
"""No code treats "not an agent" as "a person" (HUD-259).

`users.kind` is 'person', 'agent' or 'team' (m201, m212). A check written as
`kind <> 'agent'` or `kind == "agent"` is right for two of the three and
silently admits the third: the team principal would be mailed, given a Claude
home, counted in cost sweeps. Code that means "a person" says
`kind = 'person'` (or `!= "person"` to refuse the rest).

This scans every non-test Python file under backend/, scripts/ and
mcp_server/ for a comparison of kind with 'agent', and fails on any file not
on ALLOWED. The allowed files are the ones whose job is agents themselves:
they look agents up on purpose, with the same join an agent-only query needs.
Adding a file here is a decision to make in review.

Pure. `python backend/test_kind_literals.py`.
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

ALLOWED: set[str] = set()
PATTERN = re.compile(
    r"kind\W{0,6}(?:=|<>|!=|==|IN)\W{0,3}\(?['\"]agent['\"]"
    r"|['\"]kind['\"]\]?\)?\s*(?:==|!=)\s*['\"]agent|kind\s*(?:==|!=)\s*['\"]agent")

failures = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


def test_no_agent_literal_outside_the_agent_code():
    hits = {}
    for top in ("backend", "scripts", "mcp_server"):
        for path in (ROOT / top).rglob("*.py"):
            rel = path.relative_to(ROOT).as_posix()
            name = path.name
            if name.startswith("test_") or "/migrations/" in rel or "/.venv/" in rel \
                    or "node_modules" in rel or rel in ALLOWED:
                continue
            for n, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
                if PATTERN.search(line) and not line.lstrip().startswith("#"):
                    hits.setdefault(rel, []).append(n)
    check("kind is compared with 'agent' only in the agent code", not hits,
          "; ".join(f"{f}:{','.join(map(str, ns))}" for f, ns in hits.items()))


def test_the_allowed_files_exist():
    missing = [f for f in ALLOWED if not (ROOT / f).exists()]
    check("every allowed file exists", not missing, missing)


def _run():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            fn()
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
