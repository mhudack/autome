"""
Migration 072: the DNA insights layer.

The DNA section was organized by provenance — a SNPedia tab, a ClinVar tab, a
PharmGKB tab — which told you where an annotation came from but not what any
of it meant for the person carrying it. Insights are the inversion: findings
organized by life domain (heart, medications, sleep…), with the databases
demoted to citations on each finding.

`dna_insights` holds the generated findings; `dna_insights_runs` tracks the
background generation job, same shape as dna_summary_cache's status columns.
Rows are wiped and regenerated as a set — there is no per-row editing — so the
table needs no updated_at.
"""

# 71 is the live max in schema_migrations; check the live value, not the
# highest file here — a version already applied gets skipped in silence.
MIGRATION_VERSION = 72


def migrate(conn) -> None:
    print("  Creating dna_insights table...")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS dna_insights (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL,
            domain TEXT NOT NULL,
            title TEXT NOT NULL,
            verdict TEXT NOT NULL,
            confidence TEXT NOT NULL
                CHECK (confidence IN ('established', 'likely', 'preliminary')),
            body TEXT NOT NULL,
            action TEXT,
            -- JSON array of {rsid, source, detail} — the citations.
            sources TEXT NOT NULL,
            -- Ordering within a domain: established first, then by weight.
            rank REAL DEFAULT 0,
            generated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_dna_insights_user
        ON dna_insights(user_email, domain)
    """)

    print("  Creating dna_insights_runs table...")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS dna_insights_runs (
            user_email TEXT PRIMARY KEY,
            status TEXT NOT NULL DEFAULT 'none',
            progress INTEGER DEFAULT 0,
            progress_message TEXT,
            error_message TEXT,
            started_at TIMESTAMP,
            completed_at TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
