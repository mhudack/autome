"""
Migration 082: permanent storage for food-estimation photos.

Photos used to estimate a meal passed through /data/tmp/webui-images and
were deleted the moment the estimate came back — the one piece of primary
evidence about what was actually eaten, gone. Photos now land on the
volume permanently, get linked to the log entry when it's saved, and show
in the entry's nutrition view. Rows with log_id NULL are estimates that
were never saved.
"""

# 81 is the live max; check schema_migrations, not the highest file here.
MIGRATION_VERSION = 82


def migrate(conn) -> None:
    print("  Creating food_photos...")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS food_photos (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL,
            log_id INTEGER,
            file_path TEXT NOT NULL,
            media_type TEXT NOT NULL DEFAULT 'image/jpeg',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_food_photos_log
        ON food_photos (log_id)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_food_photos_user
        ON food_photos (user_email, created_at DESC)
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
