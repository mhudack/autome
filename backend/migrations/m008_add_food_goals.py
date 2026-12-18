"""
Migration 008: Add food goals table.

This migration creates a table for storing user food/nutrition goals.
"""

MIGRATION_VERSION = 8


def migrate(conn) -> None:
    """Run the migration."""

    # Create food_goals table
    print("  Creating food_goals table...")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS food_goals (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL UNIQUE,
            calorie_goal INTEGER DEFAULT 2000,
            protein_goal INTEGER DEFAULT 150,
            carbs_goal INTEGER DEFAULT 250,
            fat_goal INTEGER DEFAULT 65,
            fiber_goal INTEGER DEFAULT 30,
            activity_adjustment BOOLEAN DEFAULT TRUE,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.commit()

    # Create index on user_email
    print("  Creating index on user_email...")
    try:
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_food_goals_user_email
            ON food_goals (user_email)
        """)
        conn.commit()
    except Exception as e:
        print(f"  Warning: Could not create index: {e}")
        conn.rollback()

    print(f"  Migration {MIGRATION_VERSION} complete")
