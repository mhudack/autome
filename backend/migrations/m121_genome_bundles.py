"""
Migration 121: a record of each imported .genome bundle.

The VCF path never recorded its import: `upload_jobs` keeps a filename and a
status string, the file itself is deleted at the end, and nothing says which
build, which pipeline, or which day the genotypes in `variants` came from. A
.genome bundle arrives with all of that in its manifest, plus pharmacogenomic
diplotypes, polygenic scores and a findings summary that have no home in the
schema. This table keeps them with the import they belong to.

One row per import, never updated; `variants` reflects only the newest, and
readers take the latest row by `imported_at`. The bundle's own annotation
columns are not copied anywhere — the app rebuilds its annotations from its
own corpora after every load, so a snapshot of someone else's would only be
a second answer to the same question.
"""

MIGRATION_VERSION = 121


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS genome_bundles (
            id SERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            filename TEXT,
            sha256 TEXT,
            schema_version TEXT NOT NULL,
            pipeline_version TEXT,
            genome_build TEXT NOT NULL,
            generated_at TIMESTAMPTZ,
            normalization TEXT,
            annotation_sources JSONB,
            consensus_definitions JSONB,
            variant_count INTEGER NOT NULL,
            pgx_calls JSONB,
            prs_scores JSONB,
            findings JSONB,
            manifest JSONB NOT NULL,
            imported_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_genome_bundles_user
        ON genome_bundles(user_id, imported_at DESC)
    """)
    conn.commit()

    row = conn.execute("""
        SELECT column_name FROM information_schema.columns
        WHERE table_name = 'genome_bundles' AND column_name = 'manifest'
    """).fetchone()
    if not row:
        raise RuntimeError("genome_bundles was not created")

    print("  genome_bundles ready")
    print(f"  Migration {MIGRATION_VERSION} complete")
