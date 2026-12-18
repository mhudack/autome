#!/usr/bin/env python3
"""refresh_genome_views reads hh_admin.refresh_genome_views()'s rows (HUD-438 a2a).

`python backend/services/test_genome_views.py`. No database: the connection
is a fake answering the function's query. Pins (QA Q8): a view the function
didn't report is a failure (None), never a success; a row saying it failed is
None; a call that raises fails every view.
"""

import os
import sys
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend import database  # noqa: E402
from backend.services import genome_views as G  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows


def _fake(rows=None, raises=None, seen=None):
    class Conn:
        def execute(self, q, params=None):
            if seen is not None:
                seen.append(q)
            if raises:
                raise raises
            if q.startswith("SET LOCAL statement_timeout"):
                return _Rows([])
            assert "hh_admin.refresh_genome_views()" in q, q
            return _Rows(rows)

        def commit(self):
            pass

    @contextmanager
    def ctx():
        yield Conn()
    return ctx


def _run() -> int:
    real = database.get_db_context
    row = lambda v, ok=True, sec=1.0, err=None: {"view_name": v, "refreshed": ok, "seconds": sec, "error": err}
    try:
        seen = []
        database.get_db_context = _fake([row(v) for v in G.GENOME_VIEWS], seen=seen)
        r = G.refresh_genome_views()
        check("refresh_genome_views widens statement_timeout locally before refreshing",
              len(seen) == 2 and "SET LOCAL statement_timeout" in seen[0] and "refresh_genome_views()" in seen[1], seen)
        check("every view reported refreshed: every view has its seconds", all(r[v] == 1.0 for v in G.GENOME_VIEWS), r)
        database.get_db_context = _fake([row(v) for v in G.GENOME_VIEWS[:-1]])
        r = G.refresh_genome_views()
        check("a view the function didn't report is a failure (None), not a success (QA Q8)",
              r[G.GENOME_VIEWS[-1]] is None and all(r[v] is not None for v in G.GENOME_VIEWS[:-1]), r)
        database.get_db_context = _fake([row(v, ok=(v != G.GENOME_VIEWS[0]), err="55P03") for v in G.GENOME_VIEWS])
        r = G.refresh_genome_views()
        check("a row saying it failed is None", r[G.GENOME_VIEWS[0]] is None, r)
        database.get_db_context = _fake([])
        check("no rows at all: every view failed", all(v is None for v in G.refresh_genome_views().values()))
        database.get_db_context = _fake(raises=RuntimeError("down"))
        r = G.refresh_genome_views()
        check("a call that raises fails every view", set(r) == set(G.GENOME_VIEWS) and all(v is None for v in r.values()), r)
        database.get_db_context = _fake([row(v) for v in G.GENOME_VIEWS] + [row("someone_elses_view")])
        r = G.refresh_genome_views()
        check("a row for a view not on the list is ignored", set(r) == set(G.GENOME_VIEWS), r)
    finally:
        database.get_db_context = real
    print(f"\n{len(failures)} failed" if failures else "\nall passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
