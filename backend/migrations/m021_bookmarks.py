"""
Migration 021: Add bookmarks table.

Powers the Links tab — a per-user del.icio.us-style bookmark store.
"""

MIGRATION_VERSION = 21


def migrate(conn) -> None:
    print("  Creating bookmarks table")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS bookmarks (
            id SERIAL PRIMARY KEY,
            user_email VARCHAR(200) NOT NULL,
            url TEXT NOT NULL,
            title TEXT,
            description TEXT,
            tags TEXT[] NOT NULL DEFAULT '{}',
            created_at TIMESTAMP NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMP
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_bookmarks_user      ON bookmarks (user_email)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_bookmarks_user_date ON bookmarks (user_email, created_at DESC)")
    # GIN index lets us filter by tag without scanning the whole user's set.
    conn.execute("CREATE INDEX IF NOT EXISTS idx_bookmarks_tags      ON bookmarks USING GIN (tags)")
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
