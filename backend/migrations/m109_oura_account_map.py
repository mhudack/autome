"""
Migration 109: which Oura account belongs to which person.

`POST /api/oura/webhook` is public and unsigned, and it did not read its own
payload to work out whose data had changed — any POST from anywhere started a
sync for every account with Oura connected (tenancy audit II, finding 6).
Nothing is returned to the caller, so this was never a disclosure; it was an
unauthenticated trigger for arbitrary background work against a rate-limited
third-party API.

The payload does name the account — `user_id`, Oura's own id for the person —
and we had nowhere to look it up. This is that table. It is filled when
webhooks are registered, from Oura's personal_info endpoint, using that
person's own token.

Until a person's mapping is known the handler falls back to syncing the single
connected account when there is exactly one, and to doing nothing when there
are several. The fallback keeps a one-person deployment working through the
gap between this migration and the next webhook registration, without ever
fanning out.
"""

MIGRATION_VERSION = 109


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS oura_accounts (
            user_id      INTEGER PRIMARY KEY,
            oura_user_id TEXT NOT NULL UNIQUE,
            updated_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.commit()
    n = conn.execute("SELECT COUNT(*) AS n FROM oura_accounts").fetchone()["n"]
    print(f"  oura_accounts ready ({n} mapping(s); filled on webhook registration)")
    print(f"  Migration {MIGRATION_VERSION} complete")
