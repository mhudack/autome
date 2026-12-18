"""
Migration 126: associations bound to the alleles the person carries.

Every source besides ClinVar — SNPedia, PharmGKB, the GWAS Catalog,
ClinGen — was joined to the genome on rsID alone, and an rsID names a
position. The GWAS risk allele was stored and never compared, so carrying
the protective allele read the same as carrying the risk one. SNPedia's
genotype page was fetched with forward-strand letters while a third of
its pages are minus-oriented, so the magnitude was lost there and, at A/T
and C/G sites, could come from the complementary genotype. PharmGKB's
per-genotype text was inside the download and filtered out.

Three additions, all cheap at startup (no backfill here; the pipeline
commands fill them):

  * snpedia_annotations gains the page's orientation, reference allele
    and genotype list, parsed from the page cache.
  * pharmgkb_alleles: the per-genotype rows of clinical_ann_alleles.tsv.
  * user_allele_matches: per person, per source, per variant — how the
    source's allele or genotype fits theirs (forward, complement, or
    ambiguous at an A/T or C/G site), how many copies of a risk allele
    they carry, and the genotype-specific text or magnitude that applies.
    Built by backend/services/allele_matches.py after every genome load.
"""

MIGRATION_VERSION = 126


def migrate(conn) -> None:
    conn.execute("ALTER TABLE snpedia_annotations ADD COLUMN IF NOT EXISTS orientation TEXT")
    conn.execute("ALTER TABLE snpedia_annotations ADD COLUMN IF NOT EXISTS reference_allele TEXT")
    conn.execute("ALTER TABLE snpedia_annotations ADD COLUMN IF NOT EXISTS genotypes TEXT")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS pharmgkb_alleles (
            id SERIAL PRIMARY KEY,
            clinical_annotation_id TEXT NOT NULL,
            genotype TEXT NOT NULL,
            annotation_text TEXT,
            allele_function TEXT
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_pharmgkb_alleles_ann ON pharmgkb_alleles(clinical_annotation_id)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS user_allele_matches (
            id SERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            source TEXT NOT NULL,
            variant_id INTEGER NOT NULL,
            source_id INTEGER NOT NULL,
            rsid TEXT,
            strand TEXT NOT NULL,
            copies SMALLINT,
            source_allele TEXT,
            user_genotype TEXT,
            source_genotype TEXT,
            magnitude REAL,
            repute TEXT,
            summary TEXT,
            annotation_text TEXT,
            refreshed_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_uam_user_source_variant ON user_allele_matches(user_id, source, variant_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_uam_user_source_id ON user_allele_matches(user_id, source, source_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_genotype_annotations_key ON genotype_annotations(rsid, genotype)")
    conn.commit()
    print("  snpedia orientation columns, pharmgkb_alleles, user_allele_matches ready")
    print(f"  Migration {MIGRATION_VERSION} complete")
