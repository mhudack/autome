"""
Migration 063: User addresses.

Stores per-user saved locations (editable in Settings) with coordinates so
weather sync doesn't depend on a geocoder being reachable on every request.
`is_primary` selects the fallback location for daily notes with no explicit
override (enforced to at most one primary row per user).
"""

MIGRATION_VERSION = 63


def migrate(conn) -> None:
    print("  Creating user_addresses")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS user_addresses (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL,
            label TEXT NOT NULL,
            address TEXT,
            postcode TEXT,
            latitude REAL,
            longitude REAL,
            timezone TEXT NOT NULL DEFAULT 'UTC',
            is_primary BOOLEAN NOT NULL DEFAULT FALSE,
            aliases TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_user_addresses_email
        ON user_addresses (user_email)
    """)
    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_user_addresses_one_primary
        ON user_addresses (user_email) WHERE is_primary
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
