"""
Migration 007: Add food tracking tables.

This migration creates tables for:
1. foods - Cached foods from OpenFoodFacts or user-created custom foods
2. food_log - Daily food log entries grouped by meal
"""

MIGRATION_VERSION = 7


def migrate(conn) -> None:
    """Run the migration."""

    # Create foods table (cached foods from OpenFoodFacts or user-created)
    print("  Creating foods table...")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS foods (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL DEFAULT '',
            barcode TEXT,
            name TEXT NOT NULL,
            brand TEXT,
            serving_size REAL,
            serving_unit TEXT,
            calories REAL,
            protein REAL,
            carbs REAL,
            fat REAL,
            fiber REAL,
            sugar REAL,
            sodium REAL,
            source TEXT,
            source_id TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.commit()

    # Create food_log table (daily food log entries)
    print("  Creating food_log table...")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS food_log (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL,
            log_date DATE NOT NULL,
            meal TEXT NOT NULL,
            food_id INTEGER REFERENCES foods(id),
            food_name TEXT NOT NULL,
            servings REAL NOT NULL DEFAULT 1,
            calories REAL,
            protein REAL,
            carbs REAL,
            fat REAL,
            fiber REAL,
            sugar REAL,
            sodium REAL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.commit()

    # Create unique index on barcode (only one entry per barcode)
    print("  Creating barcode unique index...")
    try:
        conn.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_foods_barcode_unique
            ON foods(barcode) WHERE barcode IS NOT NULL
        """)
        conn.commit()
    except Exception as e:
        print(f"  Warning: Could not create barcode unique index: {e}")
        conn.rollback()

    # Create indexes for food search and lookup
    print("  Creating food indexes...")
    indexes = [
        ("idx_foods_user_email", "foods", "user_email"),
        ("idx_food_log_user_date", "food_log", "user_email, log_date DESC"),
        ("idx_food_log_user_meal", "food_log", "user_email, log_date, meal"),
    ]

    for idx_name, table, columns in indexes:
        try:
            conn.execute(f"""
                CREATE INDEX IF NOT EXISTS {idx_name}
                ON {table} ({columns})
            """)
            conn.commit()
        except Exception as e:
            print(f"  Warning: Could not create index {idx_name}: {e}")
            conn.rollback()

    # Create trigram index for food name search (requires pg_trgm from m006)
    print("  Creating trigram index on foods.name...")
    try:
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_foods_name_trgm
            ON foods USING gin (name gin_trgm_ops)
        """)
        conn.commit()
    except Exception as e:
        print(f"  Note: Could not create trigram index (pg_trgm may not be enabled): {e}")
        conn.rollback()

    print(f"  Migration {MIGRATION_VERSION} complete")
