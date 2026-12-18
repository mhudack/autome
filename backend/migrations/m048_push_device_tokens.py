"""
Migration 048: device tokens for push notifications.

One row per (user, APNs device token). The app registers its token after
login; the backend looks them up to send a push (e.g. on task assignment).
Token is unique — re-registering the same token just re-points it at the
current user.
"""

MIGRATION_VERSION = 48


def migrate(conn) -> None:
    print("  Creating push_device_tokens")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS push_device_tokens (
            id          SERIAL PRIMARY KEY,
            user_email  TEXT NOT NULL,
            token       TEXT NOT NULL UNIQUE,
            platform    TEXT NOT NULL DEFAULT 'ios',
            created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_push_tokens_user ON push_device_tokens(user_email)"
    )
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
