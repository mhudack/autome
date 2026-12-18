#!/usr/bin/env python3
"""m156's ClinVar views, run for real on SQLite (spec §2.1, §4.6).

The migration's two CREATE MATERIALIZED VIEW statements are captured and
replayed as plain views over a small fixture:

  * a `0/0` row whose ALT is a pathogenic ClinVar allele is not a finding,
    and neither is a `./.` row; a heterozygous, homozygous-alt or
    hemizygous call is;
  * a chip call is 'array' when ClinVar's highest AF is >= 0.1%,
    'array_unconfirmed' below that or with no AF on record, and a WGS call
    is 'sequenced'.

    .venv/bin/python backend/migrations/test_m156_clinvar_carried_allele.py
"""

from __future__ import annotations

import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))

from backend.migrations import m156_clinvar_carried_allele as M  # noqa: E402


class Capture:
    def __init__(self):
        self.sql: list[str] = []

    def execute(self, sql, params=None):
        self.sql.append(sql)

        class R:
            def fetchone(self_inner):
                return {"n": 0}
        return R()

    def commit(self):
        pass


def _greatest(*xs):
    xs = [x for x in xs if x is not None]
    return max(xs) if xs else None


def build() -> sqlite3.Connection:
    cap = Capture()
    M.migrate(cap)
    views = [s for s in cap.sql if "CREATE MATERIALIZED VIEW" in s]
    assert len(views) == 2, "both views are rebuilt"
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.create_function("GREATEST", -1, _greatest)
    db.executescript("""
        CREATE TABLE variants (id INTEGER PRIMARY KEY, user_id INTEGER, chrom TEXT, pos INTEGER, rsid TEXT,
            ref TEXT, alt TEXT, genotype TEXT, zygosity TEXT, assay TEXT DEFAULT 'wgs');
        CREATE TABLE clinvar_annotations (rsid TEXT, chrom TEXT, pos INTEGER, ref TEXT, alt TEXT,
            clinical_significance TEXT, review_status TEXT, review_stars INTEGER, conflict_summary TEXT,
            last_evaluated TEXT, variation_id INTEGER, gene_symbol TEXT, phenotype_list TEXT,
            evidence_tier TEXT, tier_rule TEXT, af_exac REAL, af_tgp REAL, af_esp REAL);
    """)
    for v in views:
        db.execute(re.sub(r"CREATE MATERIALIZED VIEW", "CREATE VIEW", v))
    rows = [
        # user, chrom, pos, ref, alt, genotype, zygosity, assay
        (1, "chr17", 100, "G", "A", "0/0", "homozygous_ref", "wgs"),
        (1, "chr17", 101, "G", "A", "./.", "missing", "wgs"),
        (1, "chr17", 102, "G", "A", "0/1", "heterozygous", "wgs"),
        (1, "chr17", 103, "G", "A", "1/1", "homozygous_alt", "wgs"),
        (1, "chrX", 104, "G", "A", "1", "hemizygous", "wgs"),
        (2, "chr17", 102, "G", "A", "0/1", "heterozygous", "array"),   # AF 0.0005 → unconfirmed
        (2, "chr17", 103, "G", "A", "0/1", "heterozygous", "array"),   # AF 0.002 → array
        (2, "chr17", 105, "G", "A", "0/1", "heterozygous", "array"),   # no AF → unconfirmed
        (2, "chr17", 100, "G", "A", "0/0", "homozygous_ref", "array"),
    ]
    db.executemany("INSERT INTO variants (user_id, chrom, pos, ref, alt, genotype, zygosity, assay) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
    afs = {100: None, 101: None, 102: 0.0005, 103: 0.002, 104: None, 105: None}
    for pos, af in afs.items():
        chrom = "chrX" if pos == 104 else "chr17"
        db.execute("INSERT INTO clinvar_annotations (chrom, pos, ref, alt, clinical_significance, review_stars, "
                   "af_exac, af_tgp) VALUES (?, ?, 'G', 'A', 'Pathogenic', 2, ?, NULL)", (chrom, pos, af))
    return db


def test_reference_and_missing_rows_are_not_findings():
    db = build()
    for view in ("user_clinvar_variants", "genome_clinvar_hits"):
        got = sorted((r["user_id"], r["pos"]) for r in db.execute(f"SELECT user_id, pos FROM {view}"))
        assert got == [(1, 102), (1, 103), (1, 104), (2, 102), (2, 103), (2, 105)], (view, got)


def test_array_frequency_gate():
    db = build()
    got = {(r["user_id"], r["pos"]): r["confirmation"]
           for r in db.execute("SELECT user_id, pos, confirmation FROM genome_clinvar_hits")}
    assert got[(1, 102)] == "sequenced" and got[(1, 104)] == "sequenced"
    assert got[(2, 102)] == "array_unconfirmed", "below 0.1%"
    assert got[(2, 103)] == "array", "at or above 0.1%"
    assert got[(2, 105)] == "array_unconfirmed", "no frequency on record is unconfirmed"
    from backend.services.clinvar_rules import ARRAY_MIN_AF
    assert M.ARRAY_MIN_AF == ARRAY_MIN_AF


def _run() -> int:
    tests = sorted((n, f) for n, f in globals().items() if n.startswith("test_") and callable(f))
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"  ok   {name}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"  FAIL {name}: {type(e).__name__}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
