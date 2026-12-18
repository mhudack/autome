#!/usr/bin/env python3
"""/api/genome/pharmcat never lists APOE (HUD-367 step 3 review).

PharmCAT has no APOE today. The CPIC card on /dna and its phone report
picker list every gene the route returns, so the route drops an APOE row
the way doctor_summary.load_pgx does, in case a source ever adds one.

    .venv/bin/python backend/routers/test_pharmcat_apoe_guard.py
"""

import os
import sys
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.routers import genome as G  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}{'' if cond else f'  {detail}'}")
    if not cond:
        failures.append(name)


def row(id_, gene, diplotype, phenotype):
    return {"id": id_, "user_id": 7, "gene": gene, "diplotype": diplotype, "phenotype": phenotype,
            "status": "called", "assay": "wgs", "bundle_diplotype": None, "missing_positions": None,
            "generated_at": None, "input_source": "variants"}


def test_route_drops_an_apoe_row():
    rows = [row(1, "CYP2C19", "*1/*17", "Rapid Metabolizer"), row(2, "APOE", "FIXTURE/FIXTURE", "fixture"),
            row(3, "SLCO1B1", "*1/*1", "Normal Function")]

    class _Cur:
        def __init__(self, data):
            self.data = data

        def fetchall(self):
            return self.data

    class _Conn:
        def execute(self, sql, params=None):
            return _Cur([dict(r) for r in rows] if "pharmcat_diplotypes" in sql else [])

    @contextmanager
    def fake_ctx():
        yield _Conn()

    class _User:
        user_id = 7

    saved = (G.get_db_context, G._with_genome)
    G.get_db_context = fake_ctx
    G._with_genome = lambda d, uid: {"genome": None}
    try:
        out = G.get_pharmcat(user=_User())
    finally:
        G.get_db_context, G._with_genome = saved
    genes = [g["gene"] for g in out["genes"]]
    check("APOE is not listed", "APOE" not in genes, genes)
    check("the other genes are kept, in order", genes == ["CYP2C19", "SLCO1B1"], genes)
    check("no APOE text anywhere in the response", "FIXTURE/FIXTURE" not in repr(out))


def _run():
    test_route_drops_an_apoe_row()
    if failures:
        print(f"\n{len(failures)} failed")
        return 1
    print("\nall passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
