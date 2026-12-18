"""
Migration 225: callability and call quality from `.genome` bundles (HUD-321).

A bundle carries the gVCF's reference-confidence blocks
(`callable_regions.parquet`), a source profile, and a confidence and origin
on every call. The importer read only the calls, so a bundle genome had no
depth on record at any absent site, and every "not carried" rested on the
5 kb neighborhood inference in site_calls.

  user_locus_depth   call_status   'hom_ref' or 'no_call', decided at import
                                   from the block that covers the site (a
                                   PASS 0/0 block at min depth >= 20 and GQ
                                   >= 20 is hom_ref; any other block is
                                   no_call). NULL on rows from samtools /
                                   mosdepth, which carry depth only.
                     gq            the block's GQ.
                     filter        the block's FILTER, or the reason the
                                   site is no_call ('non_ref', 'low_depth').
  variants           call_confidence, call_origin, allele_balance: the
                                   bundle's quality.call_confidence
                                   (high/medium/low), quality.origin
                                   (observed/imputed) and
                                   genotype.allele_balance. NULL from a VCF.
  genome_bundles     source_profile: the bundle's source_profile.json
                                   (allowlisted fields only).
  variant_call_low_quality(id)     true for a carried sequenced call too
                                   weak to report (DP < 10, GQ < 20,
                                   confidence 'low', imputed; HUD-322).
                                   PL/pgSQL so the planner never inlines
                                   it: written as a correlated subquery,
                                   the per-row cost estimate pushed the
                                   stats query past jit_above_cost and JIT
                                   compilation took about 4 s per request
                                   (EXPLAIN in test_bundle_depth_pg).

All nullable with no default, so adding them to `variants` is a catalog
change, not a rewrite. The partial index answers "does this person have
block data" (a row with a call_status) without scanning their depth rows.
"""

MIGRATION_VERSION = 225


def migrate(conn) -> None:
    conn.execute("SET LOCAL lock_timeout = '10s'")
    conn.execute("""
        ALTER TABLE variants
            ADD COLUMN IF NOT EXISTS call_confidence TEXT,
            ADD COLUMN IF NOT EXISTS call_origin TEXT,
            ADD COLUMN IF NOT EXISTS allele_balance REAL
    """)
    conn.execute("""
        ALTER TABLE user_locus_depth
            ADD COLUMN IF NOT EXISTS call_status TEXT,
            ADD COLUMN IF NOT EXISTS gq INTEGER,
            ADD COLUMN IF NOT EXISTS filter TEXT
    """)
    conn.execute("""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_constraint
                           WHERE conname = 'user_locus_depth_call_status_check') THEN
                ALTER TABLE user_locus_depth ADD CONSTRAINT user_locus_depth_call_status_check
                    CHECK (call_status IS NULL OR call_status IN ('hom_ref', 'no_call'));
            END IF;
        END $$
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_user_locus_depth_bundle
        ON user_locus_depth (user_id) WHERE call_status IS NOT NULL
    """)
    conn.execute("ALTER TABLE genome_bundles ADD COLUMN IF NOT EXISTS source_profile JSONB")
    conn.execute("""
        CREATE OR REPLACE FUNCTION variant_call_low_quality(vid INTEGER) RETURNS BOOLEAN
        LANGUAGE plpgsql STABLE PARALLEL SAFE COST 5
        SET search_path = public, pg_temp AS $$
        DECLARE low BOOLEAN;
        BEGIN
            SELECT (v.assay IS DISTINCT FROM 'array'
                    AND (v.depth < 10 OR v.genotype_quality < 20
                         OR v.call_confidence = 'low' OR v.call_origin = 'imputed'))
              INTO low
              FROM variants v
             WHERE v.id = vid
               AND v.zygosity IN ('heterozygous', 'homozygous_alt', 'hemizygous');
            RETURN COALESCE(low, FALSE);
        END $$
    """)
    # Not callable by the SQL tool's per-person reader roles: the reader
    # refuses to run while any app function in public is executable by
    # PUBLIC (sql_reader, HUD-94). The app role owns it and keeps EXECUTE.
    conn.execute("REVOKE EXECUTE ON FUNCTION variant_call_low_quality(INTEGER) FROM PUBLIC")
    conn.commit()
    print("  user_locus_depth call_status/gq/filter, variants call quality, "
          "genome_bundles.source_profile ready")
    print(f"  Migration {MIGRATION_VERSION} complete")
