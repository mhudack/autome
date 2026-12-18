#!/usr/bin/env python3
"""Postgres 16 integration tests for HUD-529 genome & DB perf follow-ups:
  1. Fresh Postgres bootstrap with m259 completes with 0 failures & m259 is idempotent.
  2. idx_variants_zygosity and idx_variants_user are dropped; idx_ucv_user_variant_uniq
     and idx_gch_user_locus_uniq exist and are valid UNIQUE indexes.
  3. hh_admin.refresh_genome_views() runs CONCURRENTLY without blocking open SELECTs
     on all three materialized views, and falls back cleanly on an unpopulated matview.
  4. Single-pass gene_cache.refresh_user_gene_cache() populates user_gene_variants and
     user_gene_variant_counts with exact per-gene MAX(magnitude) semantics.
  5. Single-pass allele_matches.split_sites() and refresh_all_allele_matches() work
     identically on Postgres (for users in genome_sources and legacy variants-only users).

Run via `scripts/pg-suite.sh` (or manually with `HUD529_TEST_DATABASE_URL`).
Under `./scripts/test.sh` (`FULLDNA_TEST_SUITE=1` without PG URL), prints a
skip note and exits 0.
"""

from __future__ import annotations

import contextlib
import io
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

URL = os.environ.get("HUD529_TEST_DATABASE_URL", "").strip()
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs HUD529_TEST_DATABASE_URL; run in CI or scripts/pg-suite.sh")
        sys.exit(0)
    print("FAIL: set HUD529_TEST_DATABASE_URL to a local throwaway Postgres cluster")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_hud529_test"
APP_ROLE = "hh_hud529_owner"
APP_PASSWORD = "hh-hud529-owner"

FAILS: list[str] = []


def check(name: str, cond: bool, detail: object = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  ({detail})"))
    if not cond:
        FAILS.append(name)


def _app_url() -> str:
    d = parse_dsn(URL)
    return f"postgresql://{APP_ROLE}:{APP_PASSWORD}@{d.get('host', '127.0.0.1')}:{d.get('port', '5432')}/{TEST_DB}"


def _setup_cluster() -> None:
    d = parse_dsn(URL)
    if d.get("host", "") not in ("localhost", "127.0.0.1", "::1"):
        sys.exit("FAIL: test database URL must point to a local throwaway cluster")
    admin = psycopg2.connect(URL)
    admin.autocommit = True
    try:
        cur = admin.cursor()
        cur.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
        for role in (APP_ROLE, "hh_app", "hh_auth", "hh_ops", "hh_readers"):
            cur.execute(f"DROP ROLE IF EXISTS {role}")
        cur.execute(f"CREATE ROLE {APP_ROLE} LOGIN CREATEROLE PASSWORD %s", (APP_PASSWORD,))
        cur.execute(f"CREATE DATABASE {TEST_DB} OWNER {APP_ROLE}")
    finally:
        admin.close()


def _run() -> int:
    _setup_cluster()
    app_url = _app_url()
    os.environ["DATABASE_URL"] = app_url
    os.environ.setdefault("JWT_SECRET_KEY", "hud529-pg-test-secret")

    from backend import database
    from backend.migrations import m259_genome_perf_followups as M259
    from backend.services import allele_matches as AM
    from backend.services import gene_cache as GC
    from backend.services import genome_views as GV

    # 1. Fresh Postgres bootstrap with m259
    log_buf = io.StringIO()
    with contextlib.redirect_stdout(log_buf):
        database._get_pool()
    bad = [ln.strip() for ln in log_buf.getvalue().splitlines() if "failed" in ln.lower()]
    check("fresh Postgres bootstrap with m259 completes with 0 failures", not bad, bad)

    # 2. Verify indexes dropped / created and m259 idempotency
    with database.get_db_context() as conn:
        M259.migrate(conn)  # idempotent second run
        cur = conn._conn.cursor()
        cur.execute("SELECT to_regclass('public.idx_variants_zygosity'), to_regclass('public.idx_variants_user')")
        dropped = cur.fetchone()
        check("idx_variants_zygosity and idx_variants_user are dropped", dropped == (None, None), dropped)

        cur.execute("""
            SELECT c.relname, i.indisunique, i.indisvalid
            FROM pg_index i
            JOIN pg_class c ON c.oid = i.indexrelid
            WHERE c.relname IN ('idx_variant_density_pk', 'idx_ucv_user_variant_uniq', 'idx_gch_user_locus_uniq')
            ORDER BY c.relname
        """)
        uniq_rows = {r[0]: (r[1], r[2]) for r in cur.fetchall()}
        check("all three matviews have valid UNIQUE indexes for CONCURRENTLY refresh",
              uniq_rows == {
                  "idx_gch_user_locus_uniq": (True, True),
                  "idx_ucv_user_variant_uniq": (True, True),
                  "idx_variant_density_pk": (True, True),
              },
              uniq_rows)

        # Seed two users + variants + annotations for gene_cache, split_sites, and matview refresh
        cur.execute(
            "CREATE TABLE IF NOT EXISTS gwas_associations "
            "(id SERIAL PRIMARY KEY, rsid TEXT, risk_allele TEXT, study_key TEXT, trait TEXT)"
        )
        cur.execute(
            "CREATE TABLE IF NOT EXISTS pharmgkb_annotations "
            "(id SERIAL PRIMARY KEY, rsid TEXT, clinical_annotation_id TEXT)"
        )
        cur.execute(
            "CREATE TABLE IF NOT EXISTS pharmgkb_alleles "
            "(id SERIAL PRIMARY KEY, clinical_annotation_id TEXT, genotype TEXT, annotation_text TEXT)"
        )
        cur.execute("INSERT INTO users (id, email) VALUES (101, 'u101@hud529.test'), (102, 'u102@hud529.test')")
        cur.execute(
            "INSERT INTO genome_sources (user_id, kind, is_primary) VALUES (101, 'wgs_vcf', TRUE)"
        )
        cur.execute(
            "INSERT INTO snpedia_annotations (rsid, magnitude, gene) VALUES "
            "('rs100', 3.5, 'BRCA1, TP53'), ('rs200', 2.0, 'BRCA1')"
        )
        cur.execute(
            "INSERT INTO clinvar_annotations (rsid, chrom, pos, ref, alt, clinical_significance, "
            "review_status, review_stars, gene_symbol) VALUES "
            "('rs100', 'chr1', 1000, 'A', 'G', 'Pathogenic', 'criteria provided, single submitter', 1, 'BRCA2'), "
            "('rs300', 'chr1', 2000, 'C', 'T', 'Likely pathogenic', 'criteria provided, single submitter', 1, 'LDLR')"
        )
        cur.execute(
            "INSERT INTO variants (user_id, chrom, pos, rsid, ref, alt, genotype, zygosity) VALUES "
            "(101, 'chr1', 1000, 'rs100', 'A', 'G', '0/1', 'heterozygous'), "
            "(101, 'chr1', 1000, 'rs100', 'A', 'T', '0/1', 'heterozygous'), "
            "(101, 'chr1', 2000, 'rs300', 'C', 'T', '1/1', 'homozygous_alt'), "
            "(101, 'chr1', 3000, 'rs200', 'G', 'A', '0/0', 'homozygous_ref'), "
            "(102, 'chr2', 5000, 'rs999', 'G', 'A', '0/1', 'heterozygous')"
        )
        conn._conn.commit()

    # 3. Concurrent SELECT on all 3 matviews must NOT block hh_admin.refresh_genome_views()
    reader = psycopg2.connect(app_url)
    try:
        rcur = reader.cursor()
        for v in GV.GENOME_VIEWS:
            rcur.execute(f"SELECT count(*) FROM public.{v}")
            rcur.fetchone()
        res = GV.refresh_genome_views()
        check("refresh_genome_views succeeds while open SELECTs hold ACCESS SHARE on all 3 matviews",
              all(res[v] is not None for v in GV.GENOME_VIEWS), res)
    finally:
        reader.rollback()
        reader.close()

    # 4. Single-pass gene_cache preserves exact per-gene counts and MAX(magnitude)
    #    (rs100 has SNPedia gene='BRCA1, TP53' mag=3.5 and ClinVar gene='BRCA2' mag=NULL;
    #     rs200 is 0/0 homozygous_ref so MUST be excluded!)
    n_sym = GC.refresh_user_gene_cache(101)
    check("gene_cache wrote 4 carried symbols (BRCA1, TP53, BRCA2, LDLR)", n_sym == 4, n_sym)
    with database.get_db_context() as conn:
        counts = {
            r["symbol"]: (r["variant_count"], r["max_magnitude"])
            for r in conn.execute(
                "SELECT symbol, variant_count, max_magnitude FROM user_gene_variant_counts WHERE user_id = %s",
                (101,),
            ).fetchall()
        }
        check("gene_cache exact counts and cross-gene MAX(magnitude) preserved",
              counts == {
                  "BRCA1": (2, 3.5),
                  "TP53": (2, 3.5),
                  "BRCA2": (1, None),
                  "LDLR": (1, None),
              },
              counts)
        ugv_rows = conn.execute(
            "SELECT symbol, variant_id, rsid FROM user_gene_variants WHERE user_id = %s",
            (101,),
        ).fetchall()
        check("user_gene_variants populated in same single pass (6 symbol-variant pairs)",
              len(ugv_rows) == 6, len(ugv_rows))

        # 5. Single-pass split_sites() & refresh_all_allele_matches()
        sites_101 = AM.split_sites(conn, 101)
        check("Postgres single-pass split_sites finds (chr1, 1000) with 2 rows",
              list(sites_101.keys()) == [("chr1", 1000)] and len(sites_101[("chr1", 1000)]) == 2,
              sites_101)
        check("Postgres single-pass split_sites finds none for user 102",
              AM.split_sites(conn, 102) == {})

    all_res = AM.refresh_all_allele_matches(log=lambda _m: None)
    check("refresh_all_allele_matches covers both genome_sources user (101) and variants-only user (102)",
          set(all_res.keys()) == {101, 102}, all_res)

    database.close_pools()
    admin = psycopg2.connect(URL)
    admin.autocommit = True
    try:
        admin.cursor().execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    finally:
        admin.close()

    if FAILS:
        print(f"\n{len(FAILS)} failed: {FAILS}")
        return 1
    print("\nall passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
