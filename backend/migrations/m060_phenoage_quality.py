"""
Migration 060: persist PhenoAge input-quality metadata (#68).

Adds per-result staleness + review flags so the Biological Age tab can show how
current/trustworthy each computation is, instead of only the number. Additive
and idempotent.
"""

MIGRATION_VERSION = 60


def migrate(conn) -> None:
    conn.executescript(
        """
        ALTER TABLE phenoage_results
            ADD COLUMN IF NOT EXISTS max_marker_age_days INTEGER;
        ALTER TABLE phenoage_results
            ADD COLUMN IF NOT EXISTS confidence TEXT;
        ALTER TABLE phenoage_results
            ADD COLUMN IF NOT EXISTS flags TEXT;
        """
    )
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
