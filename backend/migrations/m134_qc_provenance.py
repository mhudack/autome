"""
Migration 134: genotype QC on import, provenance on annotations, and the
hooks that make a re-import idempotent.

  genome_qc_reports          one report per genome load: sample name, caller
                             and reference from the VCF header, build,
                             counts by type, Ti/Tv, het/hom, call rate,
                             depth summary, sex check against the profile,
                             concordance with the previous genome, and a
                             status (pass / warn / fail) with the reasons.
                             A fail blocks the downstream stages.
  genome_concordance_sample  a fixed subsample of the previous genome's
                             calls, taken before it is deleted, so the
                             next load can be compared with it.
  genome_reads               the aligned reads (CRAM/BAM) registered for a
                             genome, with checksum — the depth, SV, repeat
                             and mtDNA stages read from them.
  annotation_runs            every import of an annotation source: source,
                             release, date, URL, checksum, build, rows.
  rsid_merges                dbSNP merged rsIDs (old -> current), so an
                             old catalog id still joins.
  upload_jobs.file_sha256    the same file twice is one job.
  dna_insights.annotation_set  the annotation-set hash an insight was
                             generated from.

Schema only, cheap at startup.
"""

MIGRATION_VERSION = 134


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS genome_qc_reports (
            id SERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            job_id TEXT,
            file_sha256 TEXT,
            sample_name TEXT,
            caller TEXT,
            caller_version TEXT,
            reference TEXT,
            build TEXT,
            platform TEXT,
            n_variants INTEGER,
            n_snv INTEGER,
            n_indel INTEGER,
            n_other INTEGER,
            titv DOUBLE PRECISION,
            het_hom DOUBLE PRECISION,
            call_rate DOUBLE PRECISION,
            depth_mean DOUBLE PRECISION,
            depth_median DOUBLE PRECISION,
            depth_source TEXT,
            fraction_ge_20x DOUBLE PRECISION,
            contamination DOUBLE PRECISION,
            contamination_source TEXT,
            sex_inferred TEXT,
            sex_profile TEXT,
            sex_check TEXT,
            x_het_rate DOUBLE PRECISION,
            n_chry INTEGER,
            concordance DOUBLE PRECISION,
            concordance_sites INTEGER,
            concordance_note TEXT,
            status TEXT NOT NULL,
            failures JSONB,
            warnings JSONB,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_qc_user ON genome_qc_reports(user_id, created_at DESC)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS genome_concordance_sample (
            user_id INTEGER NOT NULL,
            chrom TEXT NOT NULL,
            pos INTEGER NOT NULL,
            ref TEXT NOT NULL,
            alt TEXT NOT NULL,
            genotype TEXT,
            source_platform TEXT,
            taken_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (user_id, chrom, pos, ref, alt)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS genome_reads (
            id SERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            path TEXT NOT NULL,
            format TEXT,
            sha256 TEXT,
            size_bytes BIGINT,
            reference TEXT,
            registered_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS annotation_runs (
            run_id TEXT PRIMARY KEY,
            source TEXT NOT NULL,
            release TEXT,
            release_date TEXT,
            url TEXT,
            checksum TEXT,
            build TEXT,
            n_rows INTEGER,
            started_at TIMESTAMPTZ,
            finished_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_annotation_runs_source ON annotation_runs(source, finished_at DESC)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS rsid_merges (
            old_rsid TEXT PRIMARY KEY,
            current_rsid TEXT NOT NULL,
            release TEXT
        )
    """)
    conn.execute("ALTER TABLE IF EXISTS upload_jobs ADD COLUMN IF NOT EXISTS file_sha256 TEXT")
    conn.execute("ALTER TABLE IF EXISTS dna_insights ADD COLUMN IF NOT EXISTS annotation_set TEXT")
    for table in ("clinvar_annotations", "gwas_associations", "pharmgkb_annotations",
                  "snpedia_annotations", "clingen_variants"):
        conn.execute(f"ALTER TABLE IF EXISTS {table} ADD COLUMN IF NOT EXISTS annotation_run_id TEXT")
        conn.execute(f"ALTER TABLE IF EXISTS {table} ADD COLUMN IF NOT EXISTS source_release TEXT")
    conn.commit()
    print("  genome QC, concordance sample, reads, annotation runs, rsid merges ready")
    print(f"  Migration {MIGRATION_VERSION} complete")
