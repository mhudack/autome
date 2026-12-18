"""
Migration 069: materialise the whole variant ↔ ClinVar intersection.

Preserve both rsID and positional matching for existing consumers.
A positional match can exist even if one of the identifiers is missing.

This also supersedes m068's `genome_clinvar_hits`, which was the pathogenic
slice of the same join; the Genome page now filters this view instead, so the
join exists in one place.
"""

# 68 is the highest applied in prod; check the live max, not the highest file
# here — a version already in schema_migrations gets skipped in silence.
MIGRATION_VERSION = 69

COLUMNS = """
    v.user_email,
    v.id   AS variant_id,
    v.rsid,
    v.chrom,
    v.pos,
    v.genotype,
    v.zygosity,
    c.clinical_significance,
    c.gene_symbol,
    c.phenotype_list
"""


def migrate(conn) -> None:
    print("  Building user_clinvar_variants (one pass over 5M variants, not one per request)")
    conn.execute("DROP MATERIALIZED VIEW IF EXISTS user_clinvar_variants")
    conn.execute(f"""
        CREATE MATERIALIZED VIEW user_clinvar_variants AS
        SELECT {COLUMNS},
               TRUE AS rsid_match,
               (v.chrom = c.chrom AND v.pos = c.pos
                AND v.ref = c.ref AND v.alt = c.alt) AS allele_match
        FROM variants v
        JOIN clinvar_annotations c ON v.rsid = c.rsid
        WHERE v.rsid IS NOT NULL

        UNION

        -- Include positional matches omitted by the identifier join.
        SELECT {COLUMNS},
               FALSE AS rsid_match,
               TRUE  AS allele_match
        FROM variants v
        JOIN clinvar_annotations c
          ON v.chrom = c.chrom AND v.pos = c.pos
         AND v.ref = c.ref AND v.alt = c.alt
        WHERE v.rsid IS NULL OR v.rsid <> c.rsid
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_ucv_user ON user_clinvar_variants (user_email)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_ucv_sig ON user_clinvar_variants "
        "(user_email, clinical_significance)"
    )
    conn.commit()

    n = conn.execute("SELECT COUNT(*) AS n FROM user_clinvar_variants").fetchone()["n"]
    print(f"  user_clinvar_variants: {n} rows")

    # m068's view was the pathogenic slice of exactly this join.
    conn.execute("DROP MATERIALIZED VIEW IF EXISTS genome_clinvar_hits")
    conn.commit()
    print("  dropped genome_clinvar_hits (superseded)")
    print(f"  Migration {MIGRATION_VERSION} complete")
