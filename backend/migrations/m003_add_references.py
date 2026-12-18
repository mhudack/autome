"""
Migration 003: Add references column to supplement_recommendations.

Adds a TEXT column to store JSON array of curated scientific references
(PubMed, ClinicalTrials.gov, Cochrane, NIH guidelines) per recommendation.
"""

MIGRATION_VERSION = 3


def migrate(conn) -> None:
    """Run the migration."""
    print("  Adding references column to supplement_recommendations")
    conn.execute("""
        ALTER TABLE supplement_recommendations
        ADD COLUMN IF NOT EXISTS "references" TEXT
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
