"""
Migration 080: education on the user profile.

The educational-attainment PGS (99.7th percentile) met a measured
phenotype of high-school dropout — the single best genotype-vs-phenotype
contrast in the report — but the phenotype only existed as a hand-edited
insight body, which the next regen would silently erase. Like height
(m079), it becomes a profile fact the generator reads every run.
"""

# 79 is the live max; check schema_migrations, not the highest file here.
MIGRATION_VERSION = 80


def migrate(conn) -> None:
    print("  Adding education to user_profile...")
    conn.execute("""
        ALTER TABLE user_profile
        ADD COLUMN IF NOT EXISTS education TEXT
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
