#!/usr/bin/env python3
"""Every per-user table is registered with the SQL tool's tenancy guard.

`run_sql_query` refuses any table it cannot scope to a caller. That is
fail-closed and right — an unregistered table is never leaked. But refusing is
not a free default either: it means the tool cannot answer questions about data
that is sitting right there, and the failure surfaces as a confusing error long
after the table was written.

Which is exactly what happened. `workout_hr_samples` was created, populated,
and only discovered to be unregistered when a query came back refusing to read
it. Auditing the rest turned up eight more, several of them months old.

So the rule is enforced instead of remembered: a table created by a migration
that carries a `user_id` column belongs in `_SQL_OWNED_TABLES`, unless it is
listed here as deliberately excluded with a reason.

Tables WITHOUT a user_id are not checked. They are either shared reference data
(the biomarker registry, gnomad frequencies) or owned through a parent, and
`_SQL_PARENT_OWNED` covers the second case.
"""

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIGRATIONS = os.path.join(ROOT, "backend", "migrations")
SERVER = os.path.join(ROOT, "mcp_server", "dna_server.py")

# Per-user tables deliberately kept out of the SQL tool, with the reason.
EXCLUDED = {
    "oauth_tokens_new": "a migration's scratch table, dropped on completion",
}

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def created_tables():
    """table -> its CREATE body, across every migration."""
    out = {}
    for f in sorted(os.listdir(MIGRATIONS)):
        if not f.startswith("m") or not f.endswith(".py"):
            continue
        with open(os.path.join(MIGRATIONS, f)) as fh:
            text = fh.read()
        for m in re.finditer(
            r"CREATE TABLE IF NOT EXISTS\s+([a-z_0-9]+)\s*\((.*?)\n\s*\)", text, re.S
        ):
            out[m.group(1)] = m.group(2)
    return out


def registered():
    """(owned, parent-owned, denied) as the guard's source spells them.

    Denied counts as registered: a per-user table the tool refuses outright
    is a decision, not an omission. Before this read the deny list,
    `user_identities` had to sit in the owned list as well to satisfy it —
    and which of the two lists won was an accident of check order."""
    with open(SERVER) as fh:
        src = fh.read()
    denied_block = src[src.index("_SQL_DENIED_TABLES = {"):src.index("_SQL_SHARED_TABLES")]
    owned_block = src[src.index("_SQL_OWNED_TABLES = {"):src.index("_SQL_PARENT_OWNED")]
    parent_block = src[src.index("_SQL_PARENT_OWNED = {"):src.index("_SQL_TOKEN_RE")]
    denied = set(re.findall(r'"([a-z_0-9]+)"', denied_block))
    owned = set(re.findall(r'"([a-z_0-9]+)"', owned_block))
    parent = set(re.findall(r'"([a-z_0-9]+)":', parent_block))
    return owned, parent, denied


def test_the_registry_parses():
    owned, parent, denied = registered()
    check("found the owned table list", len(owned) > 50, f"{len(owned)}")
    check("found the parent-owned map", len(parent) >= 5, f"{len(parent)}")
    check("found the deny list", "oauth_tokens" in denied and "user_identities" in denied)


def test_every_per_user_table_is_registered():
    tables = created_tables()
    owned, parent, denied = registered()
    check("found the migrations", len(tables) > 40, f"{len(tables)}")

    unregistered = []
    for name, body in sorted(tables.items()):
        if not re.search(r"\buser_id\b", body):
            continue          # reference data, or owned via a parent
        if name in owned or name in parent or name in denied or name in EXCLUDED:
            continue
        unregistered.append(name)

    check("no per-user table is unregistered", not unregistered,
          "add to _SQL_OWNED_TABLES in dna_server.py — " + ", ".join(unregistered))


def test_exclusions_are_real_and_explained():
    """An exclusion for a table that no longer exists is a hole waiting for a
    future table to reuse the name."""
    tables = created_tables()
    for name, reason in EXCLUDED.items():
        check(f"excluded table {name} still exists", name in tables)
        check(f"excluded table {name} has a reason", bool(reason.strip()))


def test_registry_has_no_phantoms():
    """A registered table that no migration creates is either a typo or a
    leftover, and both mean the guard is protecting nothing."""
    tables = created_tables()
    owned, _, _ = registered()
    # Some tables predate the migration runner or are created inline; only
    # flag names that look like a typo of something that does exist.
    phantoms = [t for t in sorted(owned)
                if t not in tables and any(
                    t.replace("_", "") == real.replace("_", "") for real in tables)]
    check("no near-miss typos in the registry", not phantoms, ", ".join(phantoms))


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
