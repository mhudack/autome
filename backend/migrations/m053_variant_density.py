"""
Migration 053: materialized view of variant density for the /genome view (#50).

Bins every variant into 1 Mb windows per user + chromosome so the genome
overview can render its density track without scanning the full ~5M-row
`variants` table on each request. The view is tiny (~3k rows/user) and is
refreshed after a WGS import (and on demand via POST /api/genome/refresh).
"""

MIGRATION_VERSION = 53


def migrate(conn) -> None:
    print("  Building variant_density_1mb materialized view")
    conn.execute("DROP MATERIALIZED VIEW IF EXISTS variant_density_1mb")
    conn.execute(
        """
        CREATE MATERIALIZED VIEW variant_density_1mb AS
        SELECT user_email,
               chrom,
               (pos / 1000000) * 1000000 AS bin_start,
               COUNT(*)::int AS count
        FROM variants
        GROUP BY user_email, chrom, (pos / 1000000) * 1000000
        """
    )
    # Unique index over the grouping keys both speeds lookups and lets a future
    # REFRESH ... CONCURRENTLY work without locking readers.
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_variant_density_pk "
        "ON variant_density_1mb (user_email, chrom, bin_start)"
    )
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
