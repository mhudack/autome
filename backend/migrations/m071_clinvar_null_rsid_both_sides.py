"""
Migration 071: the other half of the NULL trap in user_clinvar_variants.

m070 swapped `v.rsid <> c.rsid` for `v.rsid IS DISTINCT FROM c.rsid`, which
fixed rows where the *ClinVar* side had no rsid. It missed the mirror case: a
variant with no rsid matching a ClinVar row with no rsid. There
`NULL IS DISTINCT FROM NULL` is FALSE, so the row failed the positional branch —
and it had already failed the rsid branch's `v.rsid IS NOT NULL`. It fell
through both.

Rather than reach for a third clever operator, the exclusion is now spelled out.
The positional branch must carry every positional match that the rsid branch
did *not* already take, and the rsid branch takes exactly:

    v.rsid IS NOT NULL AND v.rsid = c.rsid

so its complement is:

    v.rsid IS NULL OR c.rsid IS NULL OR v.rsid <> c.rsid

  v.rsid   c.rsid   branch
  ------   ------   ------------------------------------
  NULL     NULL     positional  (v.rsid IS NULL)
  NULL     'rs1'    positional  (v.rsid IS NULL)
  'rs1'    NULL     positional  (c.rsid IS NULL)
  'rs1'    'rs1'    rsid        (excluded here)
  'rs1'    'rs2'    positional  (v.rsid <> c.rsid)

"""

# 70 is the highest applied in prod; check the live max, not the highest file
# here — a version already in schema_migrations gets skipped in silence.
MIGRATION_VERSION = 71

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
    print("  Rebuilding user_clinvar_variants with the NULL cases spelled out")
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
        -- Everything the rsid branch above did not already take. Both sides
        -- can be NULL, and both cases belong here.
        WHERE v.rsid IS NULL OR c.rsid IS NULL OR v.rsid <> c.rsid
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
