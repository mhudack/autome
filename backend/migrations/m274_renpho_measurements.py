"""Owner-scoped CSV readings, independent of Withings and HealthKit disconnects."""
MIGRATION_VERSION = 274


def migrate(conn):
    conn.execute("SET LOCAL lock_timeout = '10s'")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS renpho_measurements (
            id BIGSERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            measured_at TIMESTAMP NOT NULL,
            weight REAL NOT NULL,
            fat_ratio REAL,
            fat_free_mass REAL,
            muscle_mass REAL,
            bone_mass REAL,
            hydration REAL,
            UNIQUE (user_id, measured_at)
        )
    """)
    conn.commit()
