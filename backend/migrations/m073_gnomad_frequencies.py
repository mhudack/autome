"""
Migration 073: gnomAD allele-frequency cache.

Population frequency is the context line every variant reading needs — "1 in
14,000 people carry this" is a different sentence from "38% of Europeans do" —
and it's also a sanity filter: a "pathogenic" claim on a common variant is
usually an annotation error.

The gnomAD sites files are tens of GB per chromosome, far beyond this box, so
this is a *cache* filled from gnomAD's GraphQL API: seeded in bulk for the
variants the app actually shows (insights citations, ClinVar pathogenic,
SNPedia mag >= 2, PharmGKB, ClinGen), then fetch-on-view for the long tail.
Misses are cached too (found = FALSE) so an absent variant costs the API one
request ever, not one per view.
"""

# 72 is the live max; check schema_migrations, not the highest file here.
MIGRATION_VERSION = 73


def migrate(conn) -> None:
    print("  Creating gnomad_frequencies table...")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS gnomad_frequencies (
            id SERIAL PRIMARY KEY,
            rsid TEXT,
            chrom TEXT NOT NULL,
            pos INTEGER NOT NULL,
            ref TEXT NOT NULL,
            alt TEXT NOT NULL,
            found BOOLEAN NOT NULL DEFAULT FALSE,
            af DOUBLE PRECISION,          -- joint (exomes+genomes) global AF
            ac INTEGER,
            an INTEGER,
            nhomalt INTEGER,
            popmax_af DOUBLE PRECISION,   -- grpmax in v4 terms
            popmax_pop TEXT,
            source TEXT DEFAULT 'gnomad_r4',
            fetched_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (chrom, pos, ref, alt)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_gnomad_rsid ON gnomad_frequencies(rsid)
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
