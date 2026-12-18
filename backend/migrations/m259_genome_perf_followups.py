"""
Migration 259: Post-HUD-523 genome & database performance follow-ups (HUD-529).

1. Drops low-cardinality / redundant `variants` indexes:
   - `idx_variants_zygosity` (3 distinct values across 5M+ rows; slows COPY/inserts)
   - `idx_variants_user` (duplicate of `m103`'s `ix_variants_user_id` and `m258`'s
     composite `(user_id, chrom, pos)` / `(user_id, rsid)` indexes)
2. Ensures unique indexes on all three genome materialized views so
   `REFRESH MATERIALIZED VIEW CONCURRENTLY` never blocks concurrent readers:
   - `variant_density_1mb` already has `idx_variant_density_pk (user_id, chrom, bin_start)` (m157)
   - `user_clinvar_variants`: `idx_ucv_user_variant_uniq (user_id, variant_id)` (idempotent with m258)
   - `genome_clinvar_hits`: `idx_gch_user_locus_uniq (user_id, chrom, pos, ref, alt)`
     (pre-checked for uniqueness before building so an existing duplicate never leaves
     an INVALID index behind)
3. Updates `hh_admin.refresh_genome_views()` (SECURITY DEFINER, pinned search_path,
   fixed view list) to use `REFRESH MATERIALIZED VIEW CONCURRENTLY` whenever a view
   is populated and has a valid full-table unique index, falling back to non-concurrent
   refresh only when `NOT ispopulated` or no unique index exists.

All index DDL runs with `CONCURRENTLY` in autocommit mode on PostgreSQL so live
traffic is never blocked during deploy.
"""

from __future__ import annotations

MIGRATION_VERSION = 259

# Fixed list matching backend/services/genome_views.GENOME_VIEWS.
GENOME_VIEWS = ("variant_density_1mb", "user_clinvar_variants", "genome_clinvar_hits")

REFRESH_CONCURRENT_SQL = """
CREATE OR REPLACE FUNCTION hh_admin.refresh_genome_views()
RETURNS TABLE (view_name text, refreshed boolean, seconds double precision, error text)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
    v text;
    started timestamptz;
    is_pop boolean;
    has_uniq boolean;
BEGIN
    FOREACH v IN ARRAY ARRAY[__VIEWS__] LOOP
        started := pg_catalog.clock_timestamp();
        view_name := v;
        BEGIN
            SELECT c.relispopulated,
                   EXISTS (
                       SELECT 1 FROM pg_catalog.pg_index i
                       WHERE i.indrelid = c.oid
                         AND i.indisunique
                         AND i.indisvalid
                         AND i.indisready
                         AND i.indpred IS NULL
                         AND i.indexprs IS NULL
                   )
              INTO is_pop, has_uniq
              FROM pg_catalog.pg_class c
              JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
             WHERE n.nspname = 'public' AND c.relname = v AND c.relkind = 'm';
            IF FOUND THEN
                IF is_pop AND has_uniq THEN
                    EXECUTE pg_catalog.format('REFRESH MATERIALIZED VIEW CONCURRENTLY public.%I', v);
                ELSE
                    EXECUTE pg_catalog.format('REFRESH MATERIALIZED VIEW public.%I', v);
                END IF;
                refreshed := true;
                error := NULL;
            ELSE
                refreshed := true;
                error := 'absent';
            END IF;
        EXCEPTION WHEN OTHERS THEN
            refreshed := false;
            error := SQLSTATE;
        END;
        seconds := pg_catalog.date_part('epoch', pg_catalog.clock_timestamp() - started);
        RETURN NEXT;
    END LOOP;
END
$fn$
""".replace("__VIEWS__", ", ".join(f"'{v}'" for v in GENOME_VIEWS))

DROP_INDEXES = (
    "idx_variants_zygosity",
    "idx_variants_user",
)


def _table_exists(cur, regname: str) -> bool:
    cur.execute("SELECT to_regclass(%s)", (regname,))
    row = cur.fetchone()
    return bool(row and row[0] is not None)


def _index_exists(cur, idx_name: str) -> bool:
    cur.execute("SELECT to_regclass(%s)", (f"public.{idx_name}",))
    row = cur.fetchone()
    return bool(row and row[0] is not None)


def migrate(conn) -> None:
    raw = getattr(conn, "_conn", None)
    if raw is None or not hasattr(raw, "autocommit"):
        # Non-Postgres / fake connection fallback (tests)
        for idx in DROP_INDEXES:
            conn.execute(f"DROP INDEX IF EXISTS {idx}")
        conn.commit()
        return

    # Finish any open transaction before switching to autocommit for CONCURRENTLY DDL.
    raw.commit()
    prev_autocommit = raw.autocommit
    try:
        raw.autocommit = True
        cur = raw.cursor()

        # 1. Drop redundant / low-cardinality variants indexes concurrently.
        for idx in DROP_INDEXES:
            cur.execute(f'DROP INDEX CONCURRENTLY IF EXISTS public."{idx}"')

        # 2a. Ensure unique index on user_clinvar_variants (idempotent with m258).
        if _table_exists(cur, "public.user_clinvar_variants"):
            cur.execute(
                "CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS idx_ucv_user_variant_uniq "
                "ON public.user_clinvar_variants (user_id, variant_id)"
            )

        # 2b. Ensure unique index on genome_clinvar_hits (pre-checked so duplicates
        #     never leave an INVALID index behind).
        if _table_exists(cur, "public.genome_clinvar_hits") and not _index_exists(cur, "idx_gch_user_locus_uniq"):
            cur.execute(
                "SELECT 1 FROM public.genome_clinvar_hits "
                "GROUP BY user_id, chrom, pos, ref, alt HAVING COUNT(*) > 1 LIMIT 1"
            )
            if cur.fetchone() is None:
                cur.execute(
                    "CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS idx_gch_user_locus_uniq "
                    "ON public.genome_clinvar_hits (user_id, chrom, pos, ref, alt)"
                )
            else:
                print(
                    "  Migration 259: skipped idx_gch_user_locus_uniq "
                    "(duplicate (user_id, chrom, pos, ref, alt) rows present in genome_clinvar_hits)"
                )

        # 3. Update hh_admin.refresh_genome_views() to use CONCURRENTLY when ready.
        cur.execute("CREATE SCHEMA IF NOT EXISTS hh_admin")
        cur.execute(REFRESH_CONCURRENT_SQL)
        cur.execute("REVOKE ALL ON FUNCTION hh_admin.refresh_genome_views() FROM PUBLIC")
        for role in ("hh_app", "hh_ops"):
            cur.execute(
                "SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = %s",
                (role,),
            )
            if cur.fetchone() is not None:
                cur.execute(f"GRANT EXECUTE ON FUNCTION hh_admin.refresh_genome_views() TO {role}")
        cur.close()
    finally:
        raw.autocommit = prev_autocommit

    print(f"  Migration {MIGRATION_VERSION}: dropped redundant variant indexes, "
          "ensured matview unique indexes, enabled CONCURRENTLY refresh")
