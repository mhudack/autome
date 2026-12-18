"""
Migration 096: a place to keep settings that aren't goals.

The app had nowhere to put a preference. Goals live in food_goals, addresses
in user_addresses, and anything else has been a constant in the source —
which is how the weekly alcohol limit ended up hardcoded twice under two
different national guidelines.

Key/value rather than a column per setting, because the alternative is a
migration every time something becomes configurable, and the pressure of that
is exactly what keeps settings hardcoded. Values are JSONB so a preference can
be a boolean, a string, or an object without a schema change.

Keys are namespaced with a dot: `tides.enabled`, `tides.station_id`.
"""

# 95 is the live max; check schema_migrations, not the highest file here.
MIGRATION_VERSION = 96


def migrate(conn) -> None:
    print("  Creating user_preferences...")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS user_preferences (
            user_email TEXT NOT NULL,
            key TEXT NOT NULL,
            value JSONB,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (user_email, key)
        )
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
