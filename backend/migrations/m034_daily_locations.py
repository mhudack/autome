"""
Migration 034: per-user daily-note location overrides.

When a wiki daily-note title (YYYY-MM-DD) belongs to a day the user was
somewhere other than the default London flat, he can tag the entry so
the WeatherLine pulls weather (and any future place-aware widgets) from
the right coordinates. Resolution from `label` -> coords happens in
`backend/services/weather_sync.py`'s known-locations map; rows with an
unrecognised label are still stored (with NULL coords) so the UI can
flag them.
"""

MIGRATION_VERSION = 34


def migrate(conn) -> None:
    print("  Creating daily_locations table")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS daily_locations (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL,
            date DATE NOT NULL,
            label TEXT NOT NULL,
            latitude DOUBLE PRECISION,
            longitude DOUBLE PRECISION,
            timezone TEXT,
            created_at TIMESTAMP NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMP NOT NULL DEFAULT NOW(),
            UNIQUE (user_email, date)
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_daily_locations_user_date "
        "ON daily_locations (user_email, date)"
    )
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
