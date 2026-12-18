"""
Migration 038: speed up /api/variants/by-gene by extending the cache
to remember per-gene rsids/variant_ids, plus a trigram GIN index on
wiki_blocks.content so the gene-page backlink regex stops doing a
full sequential scan.

The gene page was spending most of its load time on (a) joining
variants ⨝ snpedia_annotations ⨝ clinvar_annotations with a regex
`s.gene ~* (^|[,;\\s])SYMBOL($|[,;\\s])` predicate — the trigram
index on snpedia_annotations.gene helps but the regex still touches
many rows — and (b) the `content ~* '\\[\\[gene:SYMBOL\\]\\]'`
backlink scan with no index.

With this migration:
- /by-gene fetches the user's variant_ids + rsids for a gene with a
  PK-covered lookup on (user_email, lower(symbol)), then loads
  details by variant.id (PK) and downstream tables by rsid IN (list).
- Wiki backlinks `content ~* pattern` lands on a GIN trigram index.
"""

MIGRATION_VERSION = 38


def migrate(conn) -> None:
    print("  Creating user_gene_variants cache table")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS user_gene_variants (
            user_email TEXT NOT NULL,
            symbol TEXT NOT NULL,
            variant_id INTEGER NOT NULL,
            rsid TEXT,
            PRIMARY KEY (user_email, symbol, variant_id)
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_user_gene_variants_lookup "
        "ON user_gene_variants (user_email, lower(symbol))"
    )

    print("  Backfilling user_gene_variants from existing data")
    conn.execute("""
        INSERT INTO user_gene_variants (user_email, symbol, variant_id, rsid)
        SELECT user_email, symbol, variant_id, rsid
        FROM (
            SELECT v.user_email,
                   trim(unnest(string_to_array(s.gene, ','))) AS symbol,
                   v.id AS variant_id,
                   v.rsid
            FROM variants v
            JOIN snpedia_annotations s ON v.rsid = s.rsid
            WHERE s.gene IS NOT NULL AND s.gene <> ''
            UNION
            SELECT v.user_email,
                   c.gene_symbol AS symbol,
                   v.id AS variant_id,
                   v.rsid
            FROM variants v
            JOIN clinvar_annotations c ON v.rsid = c.rsid
            WHERE c.gene_symbol IS NOT NULL AND c.gene_symbol <> ''
        ) t
        WHERE symbol IS NOT NULL AND symbol <> ''
        ON CONFLICT (user_email, symbol, variant_id) DO NOTHING
    """)

    print("  Adding GIN trigram index on wiki_blocks.content for backlink regex")
    # pg_trgm was already enabled by m006_universal_search; the create is
    # idempotent.
    conn.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_wiki_blocks_content_trgm "
        "ON wiki_blocks USING GIN (content gin_trgm_ops)"
    )

    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
