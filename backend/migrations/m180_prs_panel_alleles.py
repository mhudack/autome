"""
Migration 180: PRS panel alleles as a known-allele source for chip strand
calls (HUD-71 §1).

prs_panel_alleles        one row per GRCh38 position whose union of PRS
                         panel alleles holds A and T, or C and G (only those
                         can confirm a homozygous call of the reference's
                         complement); the APOE region (chr19:44.8–45.0 Mb)
                         is never in it
prs_panel_allele_builds  which build of the vendored table is loaded: the
                         selection hash it was built from, the scores whose
                         files could not be read, the site count

Shared reference data, no user_id (the SQL tool's shared list; HUD-34's
registry: not personal). Tables only: the 4M-row load from the vendored,
SHA-256-pinned backend/data/pgs_catalog/panel_alleles.tsv.gz runs after
boot (services/panel_alleles.ensure_loaded, a startup background task), so
it can't hold the app past Fly's health-check grace period. Until it has
run, the strand rule uses ClinVar and PharmCAT only.
"""

# HUD-71 claims m180–m181 (Oct 10, 2026), after HUD-100's m178.
MIGRATION_VERSION = 180


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS prs_panel_alleles (
            chrom TEXT NOT NULL,
            pos INTEGER NOT NULL,
            alleles TEXT NOT NULL CHECK (alleles ~ '^[ACGT]{2,4}$'),
            n_scores SMALLINT NOT NULL,
            PRIMARY KEY (chrom, pos)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS prs_panel_allele_builds (
            selection_hash TEXT PRIMARY KEY,
            n_scores INT,
            scores_missing JSONB,
            n_sites INT,
            file_sha256 TEXT,
            loaded_at TIMESTAMPTZ
        )
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
