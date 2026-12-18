"""Keep the legacy audit table for compatibility with the permissions catalog.

Food entries have no reliable indicator of which estimate used which unit.
Public installs must never infer a correction from calories or timestamps.
"""

MIGRATION_VERSION = 238

LOCK_TIMEOUT = "SET LOCAL lock_timeout = '10s'"


def migrate(conn) -> None:
    conn.execute(LOCK_TIMEOUT)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS food_log_alcohol_fix_m238 (
            food_log_id INTEGER PRIMARY KEY REFERENCES food_log(id) ON DELETE CASCADE,
            user_id INTEGER,
            old_alcohol_drinks REAL NOT NULL,
            new_alcohol_drinks REAL NOT NULL,
            fixed_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    conn.commit()
