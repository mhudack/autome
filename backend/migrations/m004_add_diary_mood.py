"""
Migration 004: Add mood tracking to daily diary.

Adds a mood column to daily_diary table to track daily mood using
a 5-point scale: 'excellent', 'good', 'meh', 'bad', 'awful'.
"""

MIGRATION_VERSION = 4


def migrate(conn) -> None:
    """Run the migration."""
    print("  Creating mood_level enum type")
    conn.execute("""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'mood_level') THEN
                CREATE TYPE mood_level AS ENUM ('excellent', 'good', 'meh', 'bad', 'awful');
            END IF;
        END$$
    """)

    print("  Adding mood column to daily_diary table")
    conn.execute("""
        ALTER TABLE daily_diary
        ADD COLUMN IF NOT EXISTS mood mood_level
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
