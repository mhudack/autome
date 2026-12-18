"""Who owns a table, read from the one registry the MCP scoper uses.

`mcp_server/dna_server.py` lists every per-person table in
`_SQL_OWNED_TABLES` (the row carries `user_id`) or `_SQL_PARENT_OWNED` (owned
through a parent row). The kit reads those two literals out of the source
with `ast` — importing the server would pull in the MCP stack — so an
importer that writes a table nobody registered fails the owner check, and
registering it is the fix (tenancy T1).
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from pathlib import Path

from .bootstrap import ROOT

REGISTRY_FILE = ROOT / "mcp_server" / "dna_server.py"


@dataclass(frozen=True)
class Registry:
    owned: frozenset
    parent: dict = field(default_factory=dict)   # child -> (parent table, key column)

    def kind(self, table: str) -> str:
        if table in self.owned:
            return "owned"
        if table in self.parent:
            return "parent"
        return "unregistered"


def load_registry(path: Path = REGISTRY_FILE) -> Registry:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    owned, parent = None, None
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name == "_SQL_OWNED_TABLES":
                owned = ast.literal_eval(node.value)
            elif name == "_SQL_PARENT_OWNED":
                parent = ast.literal_eval(node.value)
    if owned is None or parent is None:
        raise RuntimeError(f"{path}: _SQL_OWNED_TABLES / _SQL_PARENT_OWNED not found as literals")
    return Registry(frozenset(owned), {k: tuple(v) for k, v in parent.items()})


def record_problems(records, user_id, registry: Registry) -> list[str]:
    """Every record names a registered table and, if directly owned, binds
    the importing person's id."""
    out = []
    for r in records:
        kind = registry.kind(r.table)
        if kind == "unregistered":
            out.append(f"record for table {r.table!r}, which is in neither _SQL_OWNED_TABLES nor "
                       f"_SQL_PARENT_OWNED (mcp_server/dna_server.py)")
        elif kind == "owned":
            uid = r.values.get("user_id")
            if uid is None or str(uid) != str(user_id):
                out.append(f"{r.table} record (line {r.source_line}) has user_id={uid!r}, "
                           f"importing user is {user_id}")
        if len(out) >= 5:
            out.append("…")
            break
    return out


def load_problems(db, before: dict, user_id, registry: Registry, temp_ok=True) -> list[str]:
    """What a load did, judged by effect: every row it inserted into an
    owned table is the importer's; nobody else's rows changed; nothing was
    written to an unregistered permanent table."""
    from .fakedb import norm
    out = []
    uid = norm(user_id)
    for w in db.writes:
        table = w.table
        t = db.working.get(table) or db.committed.get(table)
        if t is not None and t.temp and temp_ok:
            continue
        kind = registry.kind(table)
        if kind == "unregistered":
            out.append(f"{w.op} on {table!r}, which is not in the owned-table registry")
            continue
        if kind == "owned":
            for r in w.after:
                if norm(r.get("user_id")) != uid:
                    out.append(f"{w.op} into {table} wrote user_id={r.get('user_id')!r} "
                               f"(importing user {user_id})")
                    break
            for r in w.before:
                if norm(r.get("user_id")) != uid:
                    out.append(f"{w.op} on {table} touched user_id={r.get('user_id')!r}'s row "
                               f"(importing user {user_id})")
                    break
        elif kind == "parent":
            ptable, key = registry.parent[table]
            prow = {norm(r.get("id")): r for r in db.rows(ptable, committed=False)}
            for r in w.after + w.before:
                p = prow.get(norm(r.get(key)))
                if p is None or norm(p.get("user_id")) != uid:
                    out.append(f"{w.op} on {table} via {ptable}.{key}={r.get(key)!r}, "
                               f"not a row of user {user_id}")
                    break
    # Belt and braces: compare everyone else's committed rows directly.
    after = db.snapshot()
    for table, rows in before.items():
        if registry.kind(table) != "owned":
            continue
        a = sorted(_key(r) for r in rows if norm(r.get("user_id")) != uid)
        b = sorted(_key(r) for r in after.get(table, []) if norm(r.get("user_id")) != uid)
        if a != b:
            out.append(f"{table}: another person's rows changed during the load")
    return list(dict.fromkeys(out))


def _key(row):
    from .fakedb import norm
    return tuple(sorted((k, norm(v) or "") for k, v in row.items()))
