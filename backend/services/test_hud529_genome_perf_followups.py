#!/usr/bin/env python3
"""Unit tests for HUD-529 post-HUD-523 genome & database perf follow-ups:
  1. m259_genome_perf_followups.py & genome_store.VARIANT_INDEXES
  2. Single-pass gene_cache.refresh_user_gene_cache
  3. Single-pass allele_matches.SPLIT_SITES_SQL & refresh_all_allele_matches
  4. Genome & Labs Brief bounded TTL staleness hash cache & invalidation
  5. SECURITY.md & account_data.py cache registration/eviction

Run: `.venv/bin/python backend/services/test_hud529_genome_perf_followups.py`
"""

from __future__ import annotations

import inspect
import os
import sqlite3
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("JWT_SECRET_KEY", "hud529-unit-test-secret")

failures: list[str] = []


def check(name: str, cond: bool, detail: object = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  ({detail})"))
    if not cond:
        failures.append(name)


def test_m259_and_variant_indexes():
    from backend.migrations import m259_genome_perf_followups as M259
    from backend.services import genome_store as GS
    from backend.services import genome_views as GV

    check("m259 version == 259", M259.MIGRATION_VERSION == 259)
    check("m259 drops idx_variants_zygosity and idx_variants_user",
          set(M259.DROP_INDEXES) == {"idx_variants_zygosity", "idx_variants_user"},
          M259.DROP_INDEXES)
    check("m259 GENOME_VIEWS matches genome_views.GENOME_VIEWS",
          M259.GENOME_VIEWS == GV.GENOME_VIEWS,
          (M259.GENOME_VIEWS, GV.GENOME_VIEWS))

    sql = M259.REFRESH_CONCURRENT_SQL
    check("refresh_genome_views keeps SECURITY DEFINER", "SECURITY DEFINER" in sql)
    check("refresh_genome_views pins search_path", "SET search_path = pg_catalog, pg_temp" in sql)
    check("refresh_genome_views uses CONCURRENTLY", "REFRESH MATERIALIZED VIEW CONCURRENTLY public.%I" in sql)
    check("refresh_genome_views falls back when unpopulated or missing unique index",
          "relispopulated" in sql and "indisunique" in sql and "REFRESH MATERIALIZED VIEW public.%I" in sql)

    src = inspect.getsource(M259.migrate)
    check("m259 runs CONCURRENTLY in autocommit", "autocommit = True" in src and "CONCURRENTLY" in src)
    check("m259 ensures idx_ucv_user_variant_uniq", "idx_ucv_user_variant_uniq" in src)
    check("m259 ensures idx_gch_user_locus_uniq with duplicate pre-check",
          "idx_gch_user_locus_uniq" in src and "HAVING COUNT(*) > 1" in src)

    idx_names = [name for name, _ in GS.VARIANT_INDEXES]
    idx_sqls = dict(GS.VARIANT_INDEXES)
    check("VARIANT_INDEXES has idx_variants_user_chrom_pos",
          "idx_variants_user_chrom_pos" in idx_sqls and "(user_id, chrom, pos)" in idx_sqls["idx_variants_user_chrom_pos"],
          idx_names)
    check("VARIANT_INDEXES has partial idx_variants_user_rsid",
          "idx_variants_user_rsid" in idx_sqls
          and "(user_id, rsid) WHERE rsid IS NOT NULL" in idx_sqls["idx_variants_user_rsid"],
          idx_names)
    check("VARIANT_INDEXES excludes idx_variants_zygosity and duplicate idx_variants_user",
          "idx_variants_zygosity" not in idx_names and "idx_variants_user" not in idx_names,
          idx_names)


def test_gene_cache_single_pass():
    from backend.services import gene_cache as GC

    seen_sql: list[str] = []

    class FakeCursor:
        def fetchall(self):
            return [(1,), (2,)]

    class FakeConn:
        def execute(self, sql, params=None):
            seen_sql.append(sql)
            return FakeCursor()

        def commit(self):
            pass

    @contextmanager
    def fake_ctx():
        yield FakeConn()

    with patch.object(GC, "get_db_context", fake_ctx):
        n = GC.refresh_user_gene_cache(42)

    check("returns symbol count from RETURNING 1", n == 2, n)
    check("preserves HUD-523 SET LOCAL statement_timeout = '5min'",
          any("SET LOCAL statement_timeout = '5min'" in s for s in seen_sql), seen_sql)
    cte_stmts = [s for s in seen_sql if "WITH raw_hits AS MATERIALIZED" in s]
    check("populates both tables in a single writable CTE",
          len(cte_stmts) == 1
          and "INSERT INTO user_gene_variants" in cte_stmts[0]
          and "INSERT INTO user_gene_variant_counts" in cte_stmts[0],
          len(cte_stmts))
    check("single-pass CTE joins variants only twice total (SNPedia + ClinVar, not 4x)",
          cte_stmts and cte_stmts[0].count("FROM variants v") == 2,
          cte_stmts[0].count("FROM variants v") if cte_stmts else None)


def test_allele_matches_single_pass_split_sites_and_users():
    from backend.services import allele_matches as AM

    check("SPLIT_SITES_SQL uses single-pass window COUNT(*) OVER",
          "COUNT(*) OVER (PARTITION BY chrom, pos)" in AM.SPLIT_SITES_SQL
          and AM.SPLIT_SITES_SQL.upper().count("FROM VARIANTS") == 1,
          AM.SPLIT_SITES_SQL)

    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute(
        "CREATE TABLE variants (id INTEGER PRIMARY KEY, user_id INTEGER, chrom TEXT, pos INTEGER, "
        "ref TEXT, alt TEXT, genotype TEXT)"
    )
    db.executemany(
        "INSERT INTO variants VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            # User 1: single site + split multi-allelic site
            (1, 1, "chr1", 100, "A", "G", "0/1"),
            (2, 1, "chr1", 200, "C", "T", "0/1"),
            (3, 1, "chr1", 200, "C", "G", "0/1"),
            # User 2: single row at same (chr1, 100) must NOT make user 1 split
            (4, 2, "chr1", 100, "A", "T", "0/1"),
            # User 2: its own split site
            (5, 2, "chr2", 500, "G", "A", "0/1"),
            (6, 2, "chr2", 500, "G", "C", "0/1"),
        ],
    )
    s1 = AM.split_sites(db, 1)
    s2 = AM.split_sites(db, 2)
    check("user 1 split_sites returns only (chr1, 200) with both rows ordered by id",
          list(s1.keys()) == [("chr1", 200)] and [r["id"] for r in s1[("chr1", 200)]] == [2, 3],
          s1)
    check("user 2 split_sites returns only (chr2, 500) with both rows",
          list(s2.keys()) == [("chr2", 500)] and [r["id"] for r in s2[("chr2", 500)]] == [5, 6],
          s2)
    db.close()

    src_all = inspect.getsource(AM.refresh_all_allele_matches)
    check("refresh_all_allele_matches avoids SELECT DISTINCT user_id FROM variants",
          "SELECT DISTINCT user_id FROM variants" not in src_all and "FROM genome_sources" in src_all)
    src_ref = inspect.getsource(AM.refresh_allele_matches)
    check("refresh_allele_matches preserves HUD-523 statement_timeout = '10min'",
          "SET LOCAL statement_timeout = '10min'" in src_ref
          and "SET LOCAL idle_in_transaction_session_timeout = '10min'" in src_ref)


def test_genome_brief_staleness_hash_cache_and_invalidation():
    from backend.services import genome_brief as GB
    from backend.routers import genome_brief as GBR

    GB.invalidate_inputs_hash_cache()
    calls: list[tuple[int, bool]] = []

    def fake_collect(conn, uid, *, include_apoe):
        calls.append((int(uid), bool(include_apoe)))
        return {"user": int(uid), "apoe": bool(include_apoe), "n": len(calls)}

    with patch.object(GB, "collect_brief_context", side_effect=fake_collect):
        # 1. Cache miss then warm hit for (1, False)
        h1a = GB.get_cached_inputs_hash(None, 1, include_apoe=False)
        h1b = GB.get_cached_inputs_hash(None, 1, include_apoe=False)
        check("warm cache hit skips collect_brief_context", h1a == h1b and len(calls) == 1, calls)

        # 2. APOE=True is a separate cache entry (no cross-APOE bleed)
        h1_apoe = GB.get_cached_inputs_hash(None, 1, include_apoe=True)
        check("(1, True) misses separately from (1, False)", h1_apoe != h1a and len(calls) == 2, calls)

        # 3. User 2 is strictly isolated from user 1
        h2 = GB.get_cached_inputs_hash(None, 2, include_apoe=False)
        check("(2, False) misses separately from (1, False)", h2 != h1a and len(calls) == 3, calls)

        # 4. Cache stores ONLY (float, 64-char sha256 hex) — zero raw health data
        with GB._HASH_CACHE_LOCK:
            vals = list(GB._HASH_CACHE.values())
        check("cache stores only (expires_at, sha256_hex)",
              all(isinstance(exp, float) and isinstance(dig, str) and len(dig) == 64 for exp, dig in vals),
              vals)

        # 5. invalidate_inputs_hash_cache(1) evicts BOTH APOE states for user 1, keeps user 2
        GB.invalidate_inputs_hash_cache(1)
        h2_still = GB.get_cached_inputs_hash(None, 2, include_apoe=False)
        check("evicting user 1 preserves user 2's cached hash", h2_still == h2 and len(calls) == 3, calls)
        h1_after = GB.get_cached_inputs_hash(None, 1, include_apoe=False)
        check("evicting user 1 forces recompute on next read", h1_after != h1a and len(calls) == 4, calls)

        # 6. TTL expiry forces recompute
        with GB._HASH_CACHE_LOCK:
            GB._HASH_CACHE[(1, False)] = (time.monotonic() - 1.0, h1_after)
        h1_exp = GB.get_cached_inputs_hash(None, 1, include_apoe=False)
        check("expired TTL entry triggers recompute", h1_exp != h1_after and len(calls) == 5, calls)

    # 7. Bounded eviction respects HASH_CACHE_MAX_ENTRIES
    GB.invalidate_inputs_hash_cache()
    orig_max = GB.HASH_CACHE_MAX_ENTRIES
    GB.HASH_CACHE_MAX_ENTRIES = 8
    try:
        for i in range(20):
            GB._store_cached_inputs_hash(i, False, f"{i:064x}")
        with GB._HASH_CACHE_LOCK:
            sz = len(GB._HASH_CACHE)
        check("hash cache stays bounded at HASH_CACHE_MAX_ENTRIES", sz <= 8, sz)
    finally:
        GB.HASH_CACHE_MAX_ENTRIES = orig_max
        GB.invalidate_inputs_hash_cache()

    # 8. GET /api/genome/brief skips collect_brief_context when no ready brief exists
    u = SimpleNamespace(user_id=77)
    hash_calls = []
    with patch.object(GBR.DISC, "apoe_hidden", return_value=True), \
         patch.object(GBR, "get_stored_brief", return_value=None), \
         patch.object(GBR, "get_cached_inputs_hash", side_effect=lambda *a, **kw: hash_calls.append(1) or "x"), \
         patch.object(GBR, "is_agy_available", return_value=False), \
         patch.object(GBR, "can_generate_brief", return_value=False):
        out = GBR.get_genome_brief(user=u, conn=None)
    check("GET /api/genome/brief skips hash computation when status=none",
          out["status"] == "none" and out["stale"] is False and len(hash_calls) == 0,
          (out, hash_calls))

    # 9. account_data.py invalidates cache on deletion & SECURITY.md documents it
    acc_src = (ROOT / "backend/services/account_data.py").read_text()
    sec_src = (ROOT / "SECURITY.md").read_text()
    check("account_data.py invalidates genome_brief hash cache on deletion",
          "invalidate_inputs_hash_cache" in acc_src)
    check("SECURITY.md documents genome_brief _HASH_CACHE",
          "_HASH_CACHE" in sec_src and "backend/services/genome_brief.py" in sec_src)


def _run() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        print(t.__name__)
        try:
            t()
        except Exception as e:
            import traceback
            traceback.print_exc()
            failures.append(f"{t.__name__} raised {type(e).__name__}: {e}")
    if failures:
        print(f"\n{len(failures)} failed: {failures}")
        return 1
    print(f"\n{len(tests)}/{len(tests)} passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
