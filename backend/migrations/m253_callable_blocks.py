"""
Migration 253: Genome-wide callable reference block ranges per user (HUD-507).

  user_callable_blocks  Coalesced, non-overlapping GRCh38 intervals from a
                        `.genome` bundle's `callable_regions.parquet`
                        (chrom, start_pos, end_pos, min_depth, gq, call_status,
                        filter, source).

Why ranges instead of point rows alone:
  HUD-321 stored gVCF block verdicts in `user_locus_depth` only at a fixed
  assertion-site list, so arbitrary WGS site lookups (e.g. PNPLA3 rs738409)
  returned `not_determined` even inside a 40x PASS reference block.
  Coalescing contiguous same-verdict DRAGEN blocks collapses ~91M raw blocks
  to ~3-5M disjoint intervals keyed on `(user_id, chrom, start_pos)`: a single
  B-tree PK answers any point lookup with `start_pos <= pos ORDER BY start_pos
  DESC LIMIT 1` (checked against `end_pos >= pos`) without GiST index bloat.

Per person: carries `user_id`, registered in `_SQL_OWNED_TABLES`, APOE-gated
in `disclosure.SQL_GATED` (range overlap), and deleted/exported with the
account (`account_data.BY_USER_ID`).
"""

MIGRATION_VERSION = 253


def migrate(conn) -> None:
    conn.execute("SET LOCAL lock_timeout = '10s'")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS user_callable_blocks (
            user_id      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            chrom        TEXT NOT NULL,
            start_pos    INTEGER NOT NULL,
            end_pos      INTEGER NOT NULL,
            min_depth    INTEGER NOT NULL,
            gq           INTEGER,
            call_status  TEXT NOT NULL CHECK (call_status IN ('hom_ref', 'no_call')),
            filter       TEXT NOT NULL,
            source       TEXT NOT NULL DEFAULT 'bundle:gvcf_block',
            imported_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (user_id, chrom, start_pos),
            CHECK (end_pos >= start_pos)
        )
    """)
    # Clean up any pre-existing contradictory bundle no_call depth rows where a
    # called variant row already exists at the same site (HUD-507, e.g. rs738407).
    conn.execute("""
        DELETE FROM user_locus_depth d
        WHERE d.call_status = 'no_call'
          AND EXISTS (
              SELECT 1 FROM variants v
              WHERE v.user_id = d.user_id AND v.chrom = d.chrom AND v.pos = d.pos
                AND COALESCE(v.genotype, '') NOT IN ('', './.', '.', './')
                AND LOWER(COALESCE(v.zygosity, '')) NOT IN ('nocall', 'missing')
          )
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
