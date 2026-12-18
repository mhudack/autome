"""
Migration 131: read depth per asserted locus, an explicit APOE call, and
depth on every insight.

The genome is a variants-only VCF, so "no row" was read as homozygous
reference everywhere the product says someone does not carry an allele.
Absence is now homozygous reference only when the aligned reads say the
site was covered:

  user_locus_depth      (user_id, chrom, pos) -> depth, from `samtools depth`
                        or mosdepth over the sites the product asserts
                        about (pipeline/depth.py exports them as a BED and
                        imports the result). Absent row + depth >= 20 is
                        hom_ref; < 20 is no_call; no depth row is
                        not_determined.
  user_apoe             the ε diplotype called from rs429358 and rs7412 as
                        a stored fact, with each site's genotype, depth and
                        the basis of the call (backend/services/apoe.py).
  dna_insights          min_depth / mean_depth over the variant calls an
                        insight cites.
  pharmcat_diplotypes   missing_positions (the PGx positions PharmCAT
                        filled as reference), missing_depth_ok (all of them
                        covered >= 20 reads) and missing_min_depth.

Schema only, cheap at startup.
"""

MIGRATION_VERSION = 131


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS user_locus_depth (
            user_id INTEGER NOT NULL,
            chrom TEXT NOT NULL,
            pos INTEGER NOT NULL,
            depth INTEGER NOT NULL,
            source TEXT,
            imported_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (user_id, chrom, pos)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS user_apoe (
            user_id INTEGER PRIMARY KEY,
            rs429358_genotype TEXT,
            rs429358_depth INTEGER,
            rs429358_basis TEXT,
            rs7412_genotype TEXT,
            rs7412_depth INTEGER,
            rs7412_basis TEXT,
            diplotype TEXT,
            status TEXT NOT NULL,
            note TEXT,
            called_at TIMESTAMPTZ
        )
    """)
    conn.execute("ALTER TABLE IF EXISTS dna_insights ADD COLUMN IF NOT EXISTS min_depth INTEGER")
    conn.execute("ALTER TABLE IF EXISTS dna_insights ADD COLUMN IF NOT EXISTS mean_depth REAL")
    conn.execute("ALTER TABLE IF EXISTS pharmcat_diplotypes ADD COLUMN IF NOT EXISTS missing_positions JSONB")
    conn.execute("ALTER TABLE IF EXISTS pharmcat_diplotypes ADD COLUMN IF NOT EXISTS missing_depth_ok BOOLEAN")
    conn.execute("ALTER TABLE IF EXISTS pharmcat_diplotypes ADD COLUMN IF NOT EXISTS missing_min_depth INTEGER")
    conn.commit()
    print("  user_locus_depth, user_apoe, dna_insights depth, pharmcat missing-position depth ready")
    print(f"  Migration {MIGRATION_VERSION} complete")
