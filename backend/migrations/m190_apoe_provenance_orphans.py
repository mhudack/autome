"""
Migration 190: APOE gating, done properly — phase A (HUD-109).

Small at startup:

  * Provenance on generated text. dna_insights, health_actions and
    life_insights gain `apoe_disclosure_at_generation`: the generating
    person's APOE preference ("ask", "show" or "hide") when the text's
    inputs were read. While APOE is hidden, text generated under "ask" or
    "hide" had no APOE input, so only the always-hidden terms (Tier S in
    backend/services/disclosure.py) hide it; "dementia" in it is shown.
    Every existing row stays NULL, which counts as generated under "show":
    fail closed. Nothing is regenerated.

  * Orphaned allele matches. user_allele_matches.variant_id had no foreign
    key (m126), so a variant re-import or deletion without a rebuild left
    rows pointing at nothing, which the SQL tool's fail-closed predicate
    then hid as APOE forever. The orphans are deleted, and a foreign key to
    variants(id) ON DELETE CASCADE keeps new ones from appearing. The index
    on variant_id is what keeps the cascade an index probe per deleted
    variant rather than a scan.

The SQL tool's reader policies change with this release (the LD position
list and the two text tiers); sql_reader.ensure_schema replaces them on the
next query, like every other reader policy, because their hash changes.
"""

MIGRATION_VERSION = 190

PROVENANCE_TABLES = ("dna_insights", "health_actions", "life_insights")


LOCK_TIMEOUT = "SET LOCAL lock_timeout = '10s'"


def migrate(conn) -> None:
    # Each transaction waits at most 10 s for a lock instead of queueing
    # behind a long reader and blocking every read of the table behind it;
    # a timeout fails the migration, which reruns on the next start.
    conn.execute(LOCK_TIMEOUT)
    for table in PROVENANCE_TABLES:
        conn.execute(f"ALTER TABLE IF EXISTS {table} ADD COLUMN IF NOT EXISTS apoe_disclosure_at_generation TEXT")
    # QC reports computed without the hidden positions (genome_qc.run_qc
    # since HUD-109); older ones are withheld while APOE is hidden.
    conn.execute("ALTER TABLE IF EXISTS genome_qc_reports ADD COLUMN IF NOT EXISTS apoe_excluded BOOLEAN "
                 "NOT NULL DEFAULT FALSE")
    conn.commit()

    # A genome import's job lines counted every row, the hidden ones too
    # ("Complete: 4,512,330 variants", a chip's "loading 612,104 calls");
    # new ones count the visible rows. A chip job's progress fields are its
    # file's rows, which don't depend on the alleles, and stay.
    # The old numbers are taken out of the line and the progress fields
    # (security review: counts). Nothing else in the line changes.
    conn.execute(LOCK_TIMEOUT)
    n = conn.execute("""
        UPDATE upload_jobs
        SET error_message = regexp_replace(regexp_replace(regexp_replace(error_message,
                                '[0-9][0-9,]* variants', 'variants', 'g'),
                                'Loading: [0-9][0-9,]*/[0-9][0-9,]*', 'Loading', 'g'),
                                'loading [0-9][0-9,]* calls', 'loading calls', 'g'),
            status_line = regexp_replace(regexp_replace(status_line, '[0-9][0-9,]* variants', 'variants', 'g'),
                                         'loading [0-9][0-9,]* calls', 'loading calls', 'g'),
            progress_current = CASE WHEN job_type = 'array' THEN progress_current END,
            progress_total = CASE WHEN job_type = 'array' THEN progress_total END
        WHERE job_type IN ('vcf', 'genome', 'array')
    """)
    conn.commit()
    print(f"  upload_jobs: {getattr(n, 'rowcount', '?')} genome job lines without their counts")

    conn.execute(LOCK_TIMEOUT)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_uam_variant ON user_allele_matches (variant_id)")
    gone = conn.execute("""
        DELETE FROM user_allele_matches m
        WHERE NOT EXISTS (SELECT 1 FROM variants v WHERE v.id = m.variant_id)
    """)
    n = getattr(gone, "rowcount", None)
    conn.commit()
    print(f"  user_allele_matches: {n if n is not None else '?'} orphaned rows deleted")

    has = conn.execute(
        "SELECT 1 FROM pg_constraint WHERE conname = 'user_allele_matches_variant_id_fkey'").fetchone()
    if not has:
        # NOT VALID then VALIDATE: the ADD takes its lock for an instant, and
        # the check of existing rows runs under a lock that doesn't block
        # reads or writes.
        conn.execute(LOCK_TIMEOUT)
        conn.execute("""
            ALTER TABLE user_allele_matches ADD CONSTRAINT user_allele_matches_variant_id_fkey
            FOREIGN KEY (variant_id) REFERENCES variants(id) ON DELETE CASCADE NOT VALID
        """)
        conn.commit()
        conn.execute(LOCK_TIMEOUT)
        conn.execute("ALTER TABLE user_allele_matches VALIDATE CONSTRAINT user_allele_matches_variant_id_fkey")
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
