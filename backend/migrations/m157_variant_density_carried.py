"""
Migration 157: the density track counts variants, not rows (HUD-29, spec §2.2).

`variant_density_1mb` (m053, user_id since m103) bins every `variants` row.
A genotyping array writes a `0/0` row at every assayed reference site, so
the Genome karyotype would shade the chip's probe density as if it were
variant density, and a WGS file's own `0/0` and no-call rows inflate it the
same way. Rebuilt to count only calls that carry the ALT
(`zygosity IN ('heterozygous', 'homozygous_alt', 'hemizygous')`), with the
same columns and unique index, so `GET /api/genome/density` reads it
unchanged. Nothing in the database depends on the view.
"""

MIGRATION_VERSION = 157


def migrate(conn) -> None:
    print("  Rebuilding variant_density_1mb on carried alleles")
    conn.execute("DROP MATERIALIZED VIEW IF EXISTS variant_density_1mb")
    conn.execute("""
        CREATE MATERIALIZED VIEW variant_density_1mb AS
        SELECT user_id,
               chrom,
               (pos / 1000000) * 1000000 AS bin_start,
               COUNT(*)::int AS count
        FROM variants
        WHERE zygosity IN ('heterozygous', 'homozygous_alt', 'hemizygous')
        GROUP BY user_id, chrom, (pos / 1000000) * 1000000
    """)
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_variant_density_pk "
        "ON variant_density_1mb (user_id, chrom, bin_start)"
    )
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
