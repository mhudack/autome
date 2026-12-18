#!/usr/bin/env python3
"""The jsonb `?` operator is mangled by the DB wrapper (HUD-398).

`backend/database.py` rewrites every `?` in a query to `%s` (SQLite-style placeholders), so
`properties->'order' ? %s` reached Postgres as `properties->'order' %s %s` and wiki rename died with
an IndexError. Use `jsonb_exists(col, key)` (or `jsonb_exists_any` / `jsonb_exists_all`) instead.
This scans backend/ and mcp_server/ for the operator after a `->` / `->>` path or a column.
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# `->'k' ? %s` and `->>'k' ? 'x'`: a key-exists test after a path. (`?|` and `?&` are mostly regexes
# in this codebase, so they are not scanned; use jsonb_exists_any / jsonb_exists_all for those too.)
BAD = re.compile(r"""->>?\s*'[^']*'\s*\?\s*(?:%s|'|\(|:)""")


def offenders(text: str) -> list[str]:
    return [m.group(0) for m in BAD.finditer(text)]


def _run() -> int:
    bad = []
    for sub in ("backend", "mcp_server"):
        for p in sorted((ROOT / sub).rglob("*.py")):
            if p.name.startswith("test_") or ".venv" in p.parts or "node_modules" in p.parts:
                continue
            for hit in offenders(p.read_text(errors="replace")):
                bad.append(f"{p.relative_to(ROOT)}: {hit!r}")
    # The pattern has to see the shape that broke.
    assert offenders("WHERE properties->'order' ? %s"), "pattern is blind to the HUD-398 shape"
    assert not offenders("WHERE jsonb_exists(properties->'order', %s)"), "pattern flags jsonb_exists"
    if bad:
        print("FAIL: jsonb `?` operator in SQL; use jsonb_exists():")
        print("\n".join("  " + b for b in bad))
        return 1
    print("ok  no jsonb `?` operator in backend/ or mcp_server/ SQL")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
