#!/usr/bin/env python3
"""HUD-401: lab results printed in words are stored as value NULL, with a
canonical id. Readers that take "the latest row for this marker" must not
let such a row stand in for the marker's last number: a urinalysis
"Glucose: Negative" uploaded after a serum glucose is not the latest glucose,
and a urine "Leukocytes: Negative" is not a white cell count.

    .venv/bin/python backend/services/test_qualitative_lab_readers.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from backend.services import dna_insights, gap_engine  # noqa: E402


class _Cur:
    def fetchall(self):
        return []

    def fetchone(self):
        return None


class _Conn:
    def __init__(self):
        self.sql: list[str] = []

    def execute(self, sql, params=()):
        self.sql.append(sql)
        return _Cur()


def _lab_queries(conn):
    return [q for q in conn.sql if "blood_test_results" in q]


def test_gap_engine_latest_needs_a_number():
    conn = _Conn()
    gap_engine._latest_by_canonical(conn, "u1", ["glucose"])
    qs = _lab_queries(conn)
    assert qs and all("b.value IS NOT NULL" in q for q in qs), qs


def test_phenotype_latest_lab_needs_a_number():
    conn = _Conn()
    try:
        dna_insights._gather_phenotype(conn, "u1")
    except Exception:
        pass  # the stub returns no rows; only the lab query matters
    qs = _lab_queries(conn)
    assert qs and all("res.value IS NOT NULL" in q for q in qs), qs


def _run() -> int:
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ok   {name}")
            except Exception as e:  # noqa: BLE001
                failed += 1
                print(f"  FAIL {name}: {type(e).__name__}: {e}")
    print(f"\n{'FAILED' if failed else 'all passed'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
