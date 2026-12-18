#!/usr/bin/env python3
"""m190 (HUD-109), offline: what it asks the database to do, in order.

The real-Postgres half (orphans gone, the key validated and cascading, a
deleted variant taking its matches with it) runs in CI's `rls` job,
backend/services/test_sql_reader_rls.py::_hud109_checks.

    .venv/bin/python backend/migrations/test_m190_apoe_provenance_orphans.py
"""

from __future__ import annotations

import os
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from backend.migrations import m190_apoe_provenance_orphans as M  # noqa: E402

_fails: list[str] = []


def check(name: str, ok: bool, detail=None) -> None:
    print(f"  {'ok  ' if ok else 'FAIL'} {name}" + ("" if ok or detail is None else f": {detail!r}"))
    if not ok:
        _fails.append(name)


class Rec:
    def __init__(self, has_fk=False):
        self.sql: list[str] = []
        self.commits = 0
        self.has_fk = has_fk

    def execute(self, sql, params=None):
        self.sql.append(" ".join(sql.split()))
        one = (1,) if ("pg_constraint" in sql and self.has_fk) else None
        return types.SimpleNamespace(fetchone=lambda: one, rowcount=3)

    def commit(self):
        self.commits += 1


def test_statements():
    r = Rec()
    M.migrate(r)
    sql = r.sql
    check("version 190", M.MIGRATION_VERSION == 190)
    for t in ("dna_insights", "health_actions", "life_insights"):
        check(f"{t} gains the provenance column, nullable, idempotently",
              f"ALTER TABLE IF EXISTS {t} ADD COLUMN IF NOT EXISTS apoe_disclosure_at_generation TEXT" in sql)
    i_idx = next(i for i, s in enumerate(sql) if "idx_uam_variant" in s)
    i_del = next(i for i, s in enumerate(sql) if s.startswith("DELETE FROM user_allele_matches"))
    i_add = next(i for i, s in enumerate(sql) if "ADD CONSTRAINT user_allele_matches_variant_id_fkey" in s)
    i_val = next(i for i, s in enumerate(sql) if "VALIDATE CONSTRAINT user_allele_matches_variant_id_fkey" in s)
    check("index on variant_id, then orphans deleted, then the key NOT VALID, then validated",
          i_idx < i_del < i_add < i_val)
    check("the orphan test is 'no such variant'", "NOT EXISTS (SELECT 1 FROM variants v WHERE v.id = m.variant_id)"
          in sql[i_del])
    check("the key cascades and references variants(id)",
          "REFERENCES variants(id) ON DELETE CASCADE NOT VALID" in sql[i_add])
    check("nothing is regenerated or rewritten in the insight tables",
          not any(s.startswith(("UPDATE dna_insights", "UPDATE health_actions", "UPDATE life_insights",
                                "DELETE FROM dna_insights", "DELETE FROM health_actions",
                                "DELETE FROM life_insights")) for s in sql))
    upd = [s for s in sql if s.startswith("UPDATE")]
    check("the one UPDATE takes the counts out of genome job lines, and only those",
          len(upd) == 1 and upd[0].startswith("UPDATE upload_jobs")
          and "job_type IN ('vcf', 'genome', 'array')" in upd[0]
          and "'[0-9][0-9,]* variants', 'variants'" in upd[0] and "'loading [0-9][0-9,]* calls'" in upd[0], upd)
    check("every transaction sets its lock timeout first",
          sql[0] == M.LOCK_TIMEOUT and sum(1 for s in sql if s == M.LOCK_TIMEOUT) >= 4)
    check("QC reports gain apoe_excluded",
          any("genome_qc_reports ADD COLUMN IF NOT EXISTS apoe_excluded" in s for s in sql))
    r2 = Rec(has_fk=True)
    M.migrate(r2)
    check("rerun with the key present: no second ADD CONSTRAINT", not any("ADD CONSTRAINT" in s for s in r2.sql))


def _run() -> int:
    test_statements()
    print(f"\n{'all passed' if not _fails else f'{len(_fails)} failed'}")
    return 1 if _fails else 0


if __name__ == "__main__":
    sys.exit(_run())
