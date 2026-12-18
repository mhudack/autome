"""
Migration 254: GENCODE v46 MANE Select reference coordinates and AlphaGenome AVI
variant-impact cache (HUD-510).

  gencode_features       Shared global GRCh38 reference coordinates from
                         GENCODE v46 (protein-coding MANE Select transcripts,
                         plus longest-transcript fallback for protein-coding
                         genes without MANE Select): gene, transcript, exon
                         (with strand-aware canonical donor_pos / acceptor_pos),
                         cds, five_prime_utr, and three_prime_utr.
                         No user_id; shared read-only reference data
                         (_SQL_SHARED_TABLES), same category as
                         clinvar_annotations.

  alphagenome_avi_scores Shared carried reference cache of Google DeepMind
                         AlphaGenome Variant Impact (AVI) research predictions,
                         keyed on (chrom, pos, ref, alt), including negative
                         cache entries (found = FALSE). Strictly research-use
                         predicted molecular/functional impact — never a
                         clinical diagnosis.
                         No user_id; registered in _SQL_CARRIED_TABLES (RLS
                         restricts SQL readers to variants they carry) and
                         app_rls.APP_WRITES_SHARED (hh_app SELECT + INSERT
                         only, ON CONFLICT DO NOTHING), same category as
                         gnomad_frequencies.
"""

MIGRATION_VERSION = 254


def migrate(conn) -> None:
    conn.execute("SET LOCAL lock_timeout = '10s'")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS gencode_features (
            id              SERIAL PRIMARY KEY,
            chrom           TEXT NOT NULL,
            start_pos       INTEGER NOT NULL,
            end_pos         INTEGER NOT NULL,
            strand          TEXT,
            feature_type    TEXT NOT NULL,
            gene_symbol     TEXT,
            gene_id         TEXT,
            transcript_id   TEXT,
            exon_number     INTEGER,
            is_mane_select  BOOLEAN NOT NULL DEFAULT TRUE,
            donor_pos       INTEGER,
            acceptor_pos    INTEGER,
            CHECK (end_pos >= start_pos)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_gencode_features_chrom_span
            ON gencode_features (chrom, start_pos, end_pos)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_gencode_features_gene_upper
            ON gencode_features (upper(gene_symbol))
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_gencode_features_type_chrom
            ON gencode_features (feature_type, chrom, start_pos)
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS alphagenome_avi_scores (
            chrom                    TEXT NOT NULL,
            pos                      INTEGER NOT NULL,
            ref                      TEXT NOT NULL,
            alt                      TEXT NOT NULL,
            found                    BOOLEAN NOT NULL DEFAULT TRUE,
            avi_phred                DOUBLE PRECISION,
            avi_raw                  DOUBLE PRECISION,
            avi_quantile             DOUBLE PRECISION,
            top_percentile           DOUBLE PRECISION,
            top_modality             TEXT,
            top_feature_importance   DOUBLE PRECISION,
            feature_importances_json TEXT,
            track_info_json          TEXT,
            atlas_url                TEXT,
            model_version            TEXT,
            fetched_at               TEXT NOT NULL,
            PRIMARY KEY (chrom, pos, ref, alt)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_alphagenome_avi_phred
            ON alphagenome_avi_scores (avi_phred DESC)
            WHERE found = TRUE AND avi_phred IS NOT NULL
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
