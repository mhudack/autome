"""
Migration 128: columns for the September 2026 genetics audit fixes.
Nullable, added empty; the importers fill them on their next run.

  * gwas_associations.study_key — a stable key (pubmed id, rsID, trait,
    risk allele) that survives a re-import, which the serial id does not.
    gwas_associations.interaction — the row came from an `rs1 x rs2`
    interaction entry. effect_type ('or' | 'beta') and effect_direction
    ('increase' | 'decrease') — parsed from the `95% CI (TEXT)` column;
    87% of `or_beta` values are betas and were being read as odds ratios.
    Filled by `import-gwas --force`.
  * user_allele_matches.source_key — the source's own key (study_key,
    PharmGKB clinical annotation id, SNPedia rsID) beside the serial
    source_id the joins use, so a row left over from before a re-import
    is detectable. Filled by the next allele-match refresh.
  * clinvar_annotations.gene_symbols — the whole `;`-joined GENEINFO list;
    gene_symbol becomes the first symbol alone, which is what the gene
    page compares with equality. Filled by the next ClinVar rebuild,
    which also creates the partial unique index on (chrom, pos, ref, alt)
    that guards its dedupe (not created here: it is a 4M-row index build
    and would fail the boot if the live table still had a duplicate).
  * genotype_annotations.checked_at — when a genotype page was last
    looked for, so a miss is retried after 30 days rather than never or
    every run.

The GWAS and PharmGKB tables are created by their importers, not at boot,
so those ALTERs are IF EXISTS.
"""

MIGRATION_VERSION = 128


def migrate(conn) -> None:
    conn.execute("ALTER TABLE IF EXISTS gwas_associations ADD COLUMN IF NOT EXISTS study_key TEXT")
    conn.execute("ALTER TABLE IF EXISTS gwas_associations ADD COLUMN IF NOT EXISTS interaction BOOLEAN")
    conn.execute("ALTER TABLE IF EXISTS gwas_associations ADD COLUMN IF NOT EXISTS effect_type TEXT")
    conn.execute("ALTER TABLE IF EXISTS gwas_associations ADD COLUMN IF NOT EXISTS effect_direction TEXT")
    conn.execute("ALTER TABLE IF EXISTS user_allele_matches ADD COLUMN IF NOT EXISTS source_key TEXT")
    conn.execute("ALTER TABLE IF EXISTS clinvar_annotations ADD COLUMN IF NOT EXISTS gene_symbols TEXT")
    conn.execute("ALTER TABLE IF EXISTS genotype_annotations ADD COLUMN IF NOT EXISTS checked_at TIMESTAMPTZ")
    conn.commit()
    print("  gwas effect columns, allele-match source_key, clinvar gene_symbols, genotype checked_at ready")
    print(f"  Migration {MIGRATION_VERSION} complete")
