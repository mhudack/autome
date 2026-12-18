"""
Migration 070: handle a missing ClinVar rsID in positional matches.

SQL comparisons against NULL yield unknown. Use a NULL-safe comparison
to retain positional matches when the annotation has no identifier.
"""

# 69 is the highest applied in prod; check the live max, not the highest file
# here — a version already in schema_migrations gets skipped in silence.
MIGRATION_VERSION = 70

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
    print("  Rebuilding user_clinvar_variants with a NULL-safe rsid comparison")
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

        SELECT {COLUMNS},
               FALSE AS rsid_match,
               TRUE  AS allele_match
        FROM variants v
        JOIN clinvar_annotations c
          ON v.chrom = c.chrom AND v.pos = c.pos
         AND v.ref = c.ref AND v.alt = c.alt
        -- NULL-safe: a ClinVar row with no rsid still belongs here.
        WHERE v.rsid IS DISTINCT FROM c.rsid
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
    print(f"  Migration {MIGRATION_VERSION} complete")
