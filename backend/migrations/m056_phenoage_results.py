"""
Migration 056: persist Levine PhenoAge results (#68).

One row per blood panel (anchored to its test date), so history accrues and the
Biological Age tab can chart it.
"""

MIGRATION_VERSION = 56


def migrate(conn) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS phenoage_results (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL,
            as_of_date TEXT NOT NULL,
            phenoage REAL NOT NULL,
            chronological_age REAL NOT NULL,
            delta REAL NOT NULL,
            mortality_risk_10yr REAL,
            crp_used REAL,
            phenoage_median_crp REAL,
            used_markers TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(user_email, as_of_date)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_phenoage_user "
        "ON phenoage_results(user_email, as_of_date)"
    )
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
