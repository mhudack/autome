"""
Migration 027: per-user daily weather log (Open-Meteo).

One row per (user, location, date). `location` is a free-form label
("SW1A 1AA" or any saved location postcode) so
we never lose context when the same date has weather rows for both
London and Norfolk.
"""

MIGRATION_VERSION = 27


def migrate(conn) -> None:
    print("  Creating weather_daily table")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS weather_daily (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL,
            location TEXT NOT NULL,
            date DATE NOT NULL,
            sunshine_duration REAL,    -- seconds
            daylight_duration REAL,    -- seconds
            cloud_cover_mean REAL,     -- percent
            precipitation_sum REAL,    -- mm
            precipitation_hours REAL,  -- hours
            latitude REAL,
            longitude REAL,
            timezone TEXT,
            created_at TIMESTAMP NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMP NOT NULL DEFAULT NOW(),
            UNIQUE (user_email, location, date)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_weather_user_date ON weather_daily (user_email, date)")
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
