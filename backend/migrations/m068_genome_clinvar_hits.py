"""
Migration 068: materialise the ClinVar-pathogenic layer of the Genome page.

Precompute the allele intersection to avoid a full join on each page load.

The significance list is inlined below and must track PATHOGENIC_SIGNIFICANCE
in routers/genome.py — the same coupling `variant_density_1mb` has with its bin
width. Change one, change the other, and refresh.
"""

# 67 is the highest applied in prod; check the live max, not the highest file
# here — a version already in schema_migrations gets skipped in silence.
MIGRATION_VERSION = 68


def migrate(conn) -> None:
    print("  Building genome_clinvar_hits (joins 5M variants once, not per request)")
    conn.execute("DROP MATERIALIZED VIEW IF EXISTS genome_clinvar_hits")
    conn.execute("""
        CREATE MATERIALIZED VIEW genome_clinvar_hits AS
        SELECT v.user_email,
               v.rsid,
               v.chrom,
               v.pos,
               v.zygosity,
               c.clinical_significance,
               c.gene_symbol,
               c.phenotype_list
        FROM variants v
        JOIN clinvar_annotations c ON v.rsid = c.rsid
        WHERE c.clinical_significance IN (
            'Pathogenic', 'Likely pathogenic', 'Pathogenic/Likely pathogenic'
        )
          AND v.rsid IS NOT NULL
    """)
    # The endpoint reads by user and filters to the primary chromosomes.
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_genome_clinvar_hits_user "
        "ON genome_clinvar_hits (user_email, chrom)"
    )
    conn.commit()

    n = conn.execute("SELECT COUNT(*) AS n FROM genome_clinvar_hits").fetchone()["n"]
    print(f"  genome_clinvar_hits: {n} rows")
    print(f"  Migration {MIGRATION_VERSION} complete")
