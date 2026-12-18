"""
Migration 009: Add food region to food_goals table.

This migration adds a food_region column to support locale-specific food searches.
"""

MIGRATION_VERSION = 9


def migrate(conn) -> None:
    """Run the migration."""

    # Add food_region column to food_goals table
    print("  Adding food_region column to food_goals table...")
    try:
        conn.execute("""
            ALTER TABLE food_goals
            ADD COLUMN IF NOT EXISTS food_region TEXT DEFAULT 'US'
        """)
        conn.commit()
        print("  Added food_region column")
    except Exception as e:
        print(f"  Warning: Could not add column: {e}")
        conn.rollback()

    print(f"  Migration {MIGRATION_VERSION} complete")
