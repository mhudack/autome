"""One encrypted RENPHO session per account. Preserve CSV provenance."""
MIGRATION_VERSION = 275


def migrate(conn):
    conn.execute("SET LOCAL lock_timeout = '10s'")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS renpho_accounts (
            user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
            account_key TEXT NOT NULL UNIQUE,
            session_ciphertext TEXT NOT NULL,
            zone TEXT NOT NULL,
            synced_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("ALTER TABLE renpho_measurements ADD COLUMN IF NOT EXISTS from_cloud BOOLEAN NOT NULL DEFAULT FALSE")
    # Also protect existing CSV writes racing with deletion. Do not scan or
    # change old rows on the live service during the migration.
    conn.execute("""
        DO $$ BEGIN
            ALTER TABLE renpho_measurements ADD CONSTRAINT renpho_user_fk
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE NOT VALID;
        EXCEPTION WHEN duplicate_object THEN NULL;
        END $$
    """)
    conn.commit()
