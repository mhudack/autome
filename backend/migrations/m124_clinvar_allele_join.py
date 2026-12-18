"""
Migration 124: the ClinVar intersection matches on the allele, not the rsID.

Several alternate alleles can share an rsID and have different classifications.
An identifier-only join can attribute the wrong classification to a call.

Both views are rebuilt on (chrom, pos, ref, alt) only. `rsid_match` and
`allele_match` stay as columns so nothing that reads them breaks, but
`allele_match` is now always true and `rsid_match` is merely whether the
rsIDs also agree. The ClinVar side's own ref/alt, review status, stars and
last-evaluated date come along, so a consumer can gate on evidence and
show it.

Requires m123 (review_stars, conflict_summary, the allele index).
"""

MIGRATION_VERSION = 124

COLUMNS = """
    v.user_id,
    v.id   AS variant_id,
    v.rsid,
    v.chrom,
    v.pos,
    v.ref,
    v.alt,
    v.genotype,
    v.zygosity,
    c.clinical_significance,
    c.review_status,
    c.review_stars,
    c.conflict_summary,
    c.last_evaluated,
    c.variation_id,
    c.gene_symbol,
    c.phenotype_list,
    (v.rsid IS NOT NULL AND v.rsid = c.rsid) AS rsid_match,
    TRUE AS allele_match
"""


def migrate(conn) -> None:
    print("  Rebuilding user_clinvar_variants on the exact allele")
    conn.execute("DROP MATERIALIZED VIEW IF EXISTS user_clinvar_variants")
    conn.execute(f"""
        CREATE MATERIALIZED VIEW user_clinvar_variants AS
        SELECT {COLUMNS}
        FROM variants v
        JOIN clinvar_annotations c
          ON v.chrom = c.chrom AND v.pos = c.pos
         AND v.ref = c.ref AND v.alt = c.alt
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ucv_user ON user_clinvar_variants (user_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ucv_sig ON user_clinvar_variants (user_id, clinical_significance)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ucv_variant ON user_clinvar_variants (variant_id)")

    print("  Rebuilding genome_clinvar_hits on the exact allele")
    conn.execute("DROP MATERIALIZED VIEW IF EXISTS genome_clinvar_hits")
    conn.execute("""
        CREATE MATERIALIZED VIEW genome_clinvar_hits AS
        SELECT v.user_id, v.rsid, v.chrom, v.pos, v.ref, v.alt, v.zygosity,
               c.clinical_significance, c.review_status, c.review_stars,
               c.gene_symbol, c.phenotype_list
        FROM variants v
        JOIN clinvar_annotations c
          ON v.chrom = c.chrom AND v.pos = c.pos
         AND v.ref = c.ref AND v.alt = c.alt
        WHERE (c.clinical_significance LIKE 'Pathogenic%' OR c.clinical_significance LIKE 'Likely pathogenic%')
          AND c.clinical_significance NOT LIKE '%Conflicting%'
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_genome_clinvar_hits_user ON genome_clinvar_hits (user_id, chrom)")
    conn.commit()

    n = conn.execute("SELECT COUNT(*) AS n FROM user_clinvar_variants").fetchone()["n"]
    p = conn.execute("""
        SELECT COUNT(*) AS n FROM user_clinvar_variants
        WHERE (clinical_significance LIKE 'Pathogenic%' OR clinical_significance LIKE 'Likely pathogenic%')
          AND clinical_significance NOT LIKE '%Conflicting%'
          AND review_stars >= 1
    """).fetchone()["n"]
    print(f"  user_clinvar_variants: {n:,} rows; {p} pathogenic/likely pathogenic with criteria")
    print(f"  Migration {MIGRATION_VERSION} complete")
