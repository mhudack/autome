"""
Migration 081: personal website on the user profile.
"""

# 80 is the live max; check schema_migrations, not the highest file here.
MIGRATION_VERSION = 81


def migrate(conn) -> None:
    print("  Adding website to user_profile...")
    conn.execute("""
        ALTER TABLE user_profile
        ADD COLUMN IF NOT EXISTS website TEXT
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
