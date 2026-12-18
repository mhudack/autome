"""
Migration 016: Add progress photos table.

Stores progress photos with Claude Vision body fat estimates.
"""

MIGRATION_VERSION = 16


def migrate(conn) -> None:
    """Run the migration."""

    print("  Creating progress_photos table")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS progress_photos (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL,
            photo_date DATE NOT NULL,
            file_path TEXT NOT NULL,
            estimated_bf_pct REAL,
            claude_analysis TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_progress_photos_user ON progress_photos(user_email, photo_date DESC)")
    conn.commit()

    print(f"  Migration {MIGRATION_VERSION} complete")
