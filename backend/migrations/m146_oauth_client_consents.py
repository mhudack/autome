"""
Migration 146: oauth_client_consents — consent is a person's, not a client's.

Approving an OAuth client set `oauth_clients.approved_at`, and the authorize
endpoint skipped the consent screen for ANY signed-in person once it was set.
So someone could register a client, approve it for themselves, and send a
link to anyone else signed in: the code for that person's account went
straight to the first person's redirect URI (tenancy audit, Oct 2026).

Consent now lives per (person, client). Existing approvals carry over for the
one person each client was bound to, so working connectors keep working; any
one else using a client somebody else approved sees the consent screen once.
"""

MIGRATION_VERSION = 146


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS oauth_client_consents (
            user_id INTEGER NOT NULL,
            client_id TEXT NOT NULL,
            approved_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (user_id, client_id)
        )
    """)
    conn.execute("""
        INSERT INTO oauth_client_consents (user_id, client_id, approved_at)
        SELECT user_id, client_id, COALESCE(NULLIF(approved_at, '')::timestamptz, now())
        FROM oauth_clients
        WHERE approved_at IS NOT NULL AND user_id IS NOT NULL AND revoked_at IS NULL
        ON CONFLICT DO NOTHING
    """)
