"""
Migration 067: Oura's daily cardiovascular age.

Oura publishes a `daily_cardiovascular_age` collection — its own estimate of
vascular age, derived from photoplethysmography-based arterial stiffness rather
than from blood chemistry. Lab reports may provide occasional measurements.

This gives the same idea a daily series, so it can be trended against PhenoAge
instead of sitting as a lone figure.

Keyed on (user_email, day) rather than an `id`: the endpoint returns one record
per day and no stable document id, unlike daily_sleep and friends.
"""

# 66 is the highest applied in prod; check the live max, not the highest file
# here — a version already in schema_migrations gets skipped in silence.
MIGRATION_VERSION = 67


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS oura_daily_cardiovascular_age (
            user_email TEXT NOT NULL DEFAULT '',
            day TEXT NOT NULL,
            vascular_age REAL,
            raw_json TEXT,
            PRIMARY KEY (user_email, day)
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_oura_cva_day "
        "ON oura_daily_cardiovascular_age(day)"
    )
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
