"""
Migration 014: Add Oura stress data and webhook subscriptions.

Adds:
- oura_daily_stress table for daily stress metrics
- oura_webhook_subscriptions table for tracking webhook subscriptions
"""

MIGRATION_VERSION = 14


def migrate(conn) -> None:
    """Run the migration."""

    # Create oura_daily_stress table
    print("  Creating oura_daily_stress table")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS oura_daily_stress (
            id TEXT PRIMARY KEY,
            user_email TEXT NOT NULL DEFAULT '',
            day TEXT NOT NULL,
            stress_high INTEGER,
            recovery_high INTEGER,
            day_summary TEXT,
            timestamp TEXT,
            raw_json TEXT
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_oura_stress_day ON oura_daily_stress(day)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_oura_stress_user ON oura_daily_stress(user_email)")
    conn.commit()

    # Create oura_webhook_subscriptions table
    print("  Creating oura_webhook_subscriptions table")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS oura_webhook_subscriptions (
            id TEXT PRIMARY KEY,
            user_email TEXT NOT NULL DEFAULT '',
            data_type TEXT NOT NULL,
            event_type TEXT NOT NULL DEFAULT 'update',
            callback_url TEXT NOT NULL,
            expiration_time TEXT,
            created_at TEXT NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_oura_webhook_user ON oura_webhook_subscriptions(user_email)")
    conn.commit()

    print(f"  Migration {MIGRATION_VERSION} complete")
