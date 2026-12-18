"""
Migration 037: materialise a per-user gene → variant_count cache.

The wiki [[gene:…]] autocomplete and resolver were computing this on
every keystroke by joining `variants` (millions of rows for a full
genome) against `snpedia_annotations` (comma-separated gene field
requiring `unnest(string_to_array(...))`) and `clinvar_annotations`,
then grouping. Each query took multiple seconds.

This table flattens that join once per user: a row per (user_email,
symbol) with the variant count and max SNPedia magnitude. The suggest
endpoint and resolver hit this cache with simple ILIKE / equality
predicates that the (user_email, symbol) primary key covers.

Refresh policy: rebuilt at the end of every variant upload (see
backend/services/dna_import.py); a manual refresh endpoint exists for
ad-hoc rebuilds. Backfill on apply populates the cache for every user
that already has variants — no resync needed.
"""

MIGRATION_VERSION = 37


def migrate(conn) -> None:
    print("  Creating user_gene_variant_counts cache table")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS user_gene_variant_counts (
            user_email TEXT NOT NULL,
            symbol TEXT NOT NULL,
            variant_count INTEGER NOT NULL,
            max_magnitude REAL,
            refreshed_at TIMESTAMP NOT NULL DEFAULT NOW(),
            PRIMARY KEY (user_email, symbol)
        )
    """)
    # ILIKE prefix/substring searches hit a sequential scan within the
    # user's row slice — fine because each user has a few thousand
    # symbols at most. Add a btree on lower(symbol) for the "exact
    # match first" sort path used by suggest/resolve.
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_user_gene_counts_lower "
        "ON user_gene_variant_counts (user_email, lower(symbol))"
    )

    print("  Backfilling cache from existing variants + annotations")
    conn.execute("""
        INSERT INTO user_gene_variant_counts
            (user_email, symbol, variant_count, max_magnitude, refreshed_at)
        SELECT user_email, symbol,
               COUNT(DISTINCT variant_id) AS variant_count,
               MAX(magnitude) AS max_magnitude,
               NOW() AS refreshed_at
        FROM (
            SELECT v.user_email,
                   trim(unnest(string_to_array(s.gene, ','))) AS symbol,
                   v.id AS variant_id,
                   s.magnitude
            FROM variants v
            JOIN snpedia_annotations s ON v.rsid = s.rsid
            WHERE s.gene IS NOT NULL AND s.gene <> ''
            UNION ALL
            SELECT v.user_email,
                   c.gene_symbol AS symbol,
                   v.id AS variant_id,
                   NULL::real AS magnitude
            FROM variants v
            JOIN clinvar_annotations c ON v.rsid = c.rsid
            WHERE c.gene_symbol IS NOT NULL AND c.gene_symbol <> ''
        ) t
        WHERE symbol IS NOT NULL AND symbol <> ''
        GROUP BY user_email, symbol
        ON CONFLICT (user_email, symbol) DO UPDATE SET
            variant_count = EXCLUDED.variant_count,
            max_magnitude = EXCLUDED.max_magnitude,
            refreshed_at = NOW()
    """)

    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
