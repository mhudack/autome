"""
Migration 125: an audit view of the rsID decoys.

For each variant the person carries, every ClinVar pathogenic or likely
pathogenic entry that shares its rsID but is a different allele. These are
exactly the rows the old rsID join reported as findings and the allele
join excludes. Keep these records for auditing only.
"""

MIGRATION_VERSION = 125


def migrate(conn) -> None:
    conn.execute("DROP VIEW IF EXISTS user_clinvar_rsid_decoys")
    conn.execute("""
        CREATE VIEW user_clinvar_rsid_decoys AS
        SELECT v.user_id,
               v.id AS variant_id,
               v.rsid,
               v.chrom,
               v.pos,
               v.ref  AS carried_ref,
               v.alt  AS carried_alt,
               v.genotype,
               v.zygosity,
               c.ref  AS decoy_ref,
               c.alt  AS decoy_alt,
               c.clinical_significance AS decoy_significance,
               c.review_status AS decoy_review_status,
               c.review_stars  AS decoy_review_stars,
               c.gene_symbol,
               c.variation_id,
               own.clinical_significance AS carried_significance,
               own.review_stars AS carried_review_stars
        FROM variants v
        JOIN clinvar_annotations c
          ON c.rsid = v.rsid
         AND NOT (c.chrom = v.chrom AND c.pos = v.pos AND c.ref = v.ref AND c.alt = v.alt)
        LEFT JOIN clinvar_annotations own
          ON own.chrom = v.chrom AND own.pos = v.pos AND own.ref = v.ref AND own.alt = v.alt
        WHERE v.rsid IS NOT NULL
          AND (c.clinical_significance LIKE 'Pathogenic%' OR c.clinical_significance LIKE 'Likely pathogenic%')
          AND c.clinical_significance NOT LIKE '%Conflicting%'
    """)
    conn.commit()
    print("  user_clinvar_rsid_decoys ready")
    print(f"  Migration {MIGRATION_VERSION} complete")
