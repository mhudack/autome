"""
Migration 058: Granola meeting transcripts (#79).

Server-side sync of Granola documents/transcripts. `granola_auth` holds the
rotating WorkOS refresh token (seeded once from the GRANOLA_REFRESH_TOKEN
secret, then self-maintained); `granola_transcripts` stores the synced meetings
adjacent to the wiki and is mirrored into the MCP for Claude context.
"""

MIGRATION_VERSION = 58


def migrate(conn) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS granola_auth (
            id INTEGER PRIMARY KEY DEFAULT 1,
            refresh_token TEXT,
            access_token TEXT,
            access_expires_at BIGINT,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS granola_transcripts (
            id TEXT PRIMARY KEY,
            user_email TEXT NOT NULL DEFAULT '',
            title TEXT,
            created_at TEXT,
            updated_at TEXT,
            notes_markdown TEXT,
            transcript_text TEXT,
            attendees TEXT,
            raw_json TEXT,
            synced_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_granola_created "
        "ON granola_transcripts(user_email, created_at DESC)"
    )
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
