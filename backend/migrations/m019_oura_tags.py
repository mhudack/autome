"""
Migration 019: Add Oura tags table.

Stores user-created tags from the Oura app (e.g., mouth tape, alcohol, caffeine).
"""

MIGRATION_VERSION = 19


def migrate(conn) -> None:
    """Run the migration."""
    print("  Creating oura_tags table")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS oura_tags (
            id TEXT PRIMARY KEY,
            user_email TEXT NOT NULL DEFAULT '',
            day TEXT NOT NULL,
            tag_type_code TEXT,
            text TEXT,
            timestamp TEXT,
            start_date TEXT,
            end_date TEXT,
            raw_json TEXT
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_oura_tags_day ON oura_tags(day)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_oura_tags_user ON oura_tags(user_email)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_oura_tags_type ON oura_tags(tag_type_code)")
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
