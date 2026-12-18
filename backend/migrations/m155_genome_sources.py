"""
Migration 155: genome provenance (HUD-29, spec §1).

* genome_sources — one row per genome import: what it was (whole-genome VCF,
  .genome bundle, genotyping array), the vendor and chip for an array, the
  build it arrived on and the build it was stored on, the file's hash and
  job, the counts that reconcile the import, coverage and concordance as
  JSONB, and whether it is the person's primary genome. Exactly one primary
  per person (partial unique index); `variants` holds only the primary
  genome's calls.
* variants.source_id — the genome_sources row a call came from. Rows loaded
  before this migration keep NULL, which means "the person's primary
  source": back-filling 5M rows at boot would rewrite the table under a lock
  for no reader's benefit, and every loader sets it from now on.
* variants.assay — 'wgs' or 'array'; default 'wgs', so every existing row
  is what it was.
* variants.strand_ambiguous — an A/T or C/G call from a chip, trusted on the
  declared + strand (spec §4.3) and flagged so a reader can say so.

Backfill: one primary genome_sources row per person who has variants today,
kind 'genome_bundle' when a genome_bundles row exists for them, else
'wgs_vcf'; hash and job from the latest bundle or QC report.

The NOT NULL defaults are metadata-only on Postgres 11+, and the CHECK is
added NOT VALID and then validated, so nothing rewrites `variants`.
"""

MIGRATION_VERSION = 155


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS genome_sources (
            id SERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('wgs_vcf', 'genome_bundle', 'array')),
            vendor TEXT CHECK (vendor IN ('23andme', 'ancestry')),
            chip TEXT,
            build_in TEXT,
            build_out TEXT NOT NULL DEFAULT 'GRCh38',
            file_sha256 TEXT,
            job_id TEXT,
            counts JSONB NOT NULL DEFAULT '{}'::jsonb,
            coverage JSONB NOT NULL DEFAULT '{}'::jsonb,
            concordance JSONB,
            sex_inferred TEXT,
            is_primary BOOLEAN NOT NULL DEFAULT FALSE,
            imported_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            superseded_at TIMESTAMPTZ
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_genome_sources_user ON genome_sources (user_id, imported_at DESC)")
    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_genome_sources_one_primary
        ON genome_sources (user_id) WHERE is_primary
    """)

    conn.execute("ALTER TABLE variants ADD COLUMN IF NOT EXISTS source_id INTEGER")
    conn.execute("ALTER TABLE variants ADD COLUMN IF NOT EXISTS assay TEXT NOT NULL DEFAULT 'wgs'")
    conn.execute("ALTER TABLE variants ADD COLUMN IF NOT EXISTS strand_ambiguous BOOLEAN NOT NULL DEFAULT FALSE")
    has = conn.execute("""
        SELECT 1 FROM pg_constraint WHERE conname = 'variants_assay_check'
    """).fetchone()
    if not has:
        conn.execute("""
            ALTER TABLE variants ADD CONSTRAINT variants_assay_check
            CHECK (assay IN ('wgs', 'array')) NOT VALID
        """)
        conn.execute("ALTER TABLE variants VALIDATE CONSTRAINT variants_assay_check")
    has = conn.execute("""
        SELECT 1 FROM pg_constraint WHERE conname = 'variants_source_id_fkey'
    """).fetchone()
    if not has:
        conn.execute("""
            ALTER TABLE variants ADD CONSTRAINT variants_source_id_fkey
            FOREIGN KEY (source_id) REFERENCES genome_sources(id) ON DELETE SET NULL NOT VALID
        """)
        conn.execute("ALTER TABLE variants VALIDATE CONSTRAINT variants_source_id_fkey")
    conn.commit()

    # One primary source per person who already has a genome.
    n = conn.execute("""
        INSERT INTO genome_sources (user_id, kind, build_in, build_out, file_sha256, job_id,
                                    counts, is_primary, imported_at)
        SELECT v.user_id,
               CASE WHEN b.sha256 IS NOT NULL OR b.id IS NOT NULL THEN 'genome_bundle' ELSE 'wgs_vcf' END,
               'GRCh38', 'GRCh38',
               COALESCE(b.sha256, q.file_sha256),
               q.job_id,
               jsonb_build_object('rows', v.n, 'called', v.called, 'no_call', v.n - v.called,
                                  'backfilled', true),
               TRUE,
               COALESCE(b.imported_at, q.created_at, now())
        FROM (SELECT user_id, COUNT(*) AS n,
                     COUNT(*) FILTER (WHERE genotype NOT LIKE '%.%') AS called
              FROM variants WHERE user_id IS NOT NULL GROUP BY user_id) v
        LEFT JOIN LATERAL (SELECT id, sha256, imported_at FROM genome_bundles gb
                           WHERE gb.user_id = v.user_id ORDER BY imported_at DESC LIMIT 1) b ON TRUE
        LEFT JOIN LATERAL (SELECT job_id, file_sha256, created_at FROM genome_qc_reports r
                           WHERE r.user_id = v.user_id ORDER BY created_at DESC LIMIT 1) q ON TRUE
        WHERE NOT EXISTS (SELECT 1 FROM genome_sources s WHERE s.user_id = v.user_id)
    """).rowcount
    conn.commit()
    print(f"  genome_sources ready; {n or 0} primary source(s) back-filled")
    print(f"  Migration {MIGRATION_VERSION} complete")
