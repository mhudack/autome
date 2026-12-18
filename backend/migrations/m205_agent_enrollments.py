"""
Migration 205: agent enrollment requests (HUD-245).

A device-authorization flow (RFC 8628 in spirit) so a machine that can't run
commands on production can still get an agent credential: it asks
(POST /api/agent/enroll), the operator approves it in the app by typing the
code the machine shows, and the machine collects the secret once by polling.

agent_enrollments  one row per request. Holds no secret: the poll secret is
                   kept as its SHA-256 (256 random bits, so a fast hash is
                   the right one, as for agent_clients), and the client
                   secret is minted only at collection, through
                   services/agent_credentials, which stores only its hash.
                   user_code is the 8-character code the operator confirms;
                   it is no credential on its own (approving needs the
                   operator's session too) and dies with the row's expiry.

status moves pending -> approved -> collected, or pending -> denied, or
pending/approved -> expired (set lazily by whoever next reads the table).
client_id records which agent_clients row a collection minted, so the
operator can revoke it; it is not secret.

Not personal data, and not readable through the SQL tool
(dna_server._SQL_DENIED_TABLES): it holds requesters' addresses.

wiki_blocks.recorded_at (HUD-245, security review): when the row was
actually written. An agent's diary entry may now be dated to when its event
happened (occurred_at); that date goes in created_at, which the operator's
interleave orders by, and recorded_at keeps the true write time beside it so
a backdated entry can always be told apart. Existing rows were never
backdated, so they take their created_at (ownerless rows m203 kept
excepted: they keep this migration's time).
"""

MIGRATION_VERSION = 205

LOCK_TIMEOUT = "SET LOCAL lock_timeout = '10s'"


def migrate(conn) -> None:
    conn.execute(LOCK_TIMEOUT)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS agent_enrollments (
            id TEXT PRIMARY KEY,
            slug TEXT NOT NULL,
            label TEXT NOT NULL DEFAULT '',
            user_code TEXT NOT NULL CHECK (user_code ~ '^[BCDFGHJKLMNPQRSTVWXZ]{8}$'),
            poll_secret_hash TEXT NOT NULL,
            requester_ip TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            expires_at TIMESTAMPTZ NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'approved', 'denied', 'collected', 'expired')),
            decided_by INTEGER REFERENCES users (id) ON DELETE SET NULL,
            decided_at TIMESTAMPTZ,
            last_polled_at TIMESTAMPTZ,
            collected_at TIMESTAMPTZ,
            client_id TEXT,
            CHECK (expires_at <= created_at + interval '15 minutes')
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_agent_enrollments_status "
                 "ON agent_enrollments (status, expires_at)")
    has = conn.execute(
        "SELECT 1 FROM information_schema.columns WHERE table_schema = 'public' "
        "AND table_name = 'wiki_blocks' AND column_name = 'recorded_at'").fetchone()
    if not has:
        # A constant default: no table rewrite, and every row has a value.
        conn.execute("ALTER TABLE wiki_blocks ADD COLUMN recorded_at timestamptz NOT NULL DEFAULT now()")
        # Owned rows only: m203 kept ownerless rows behind a NOT VALID
        # "user_id present" check, which any UPDATE of them would trip.
        # Those keep this migration's time; nothing can read them anyway.
        conn.execute("UPDATE wiki_blocks SET recorded_at = created_at "
                     "WHERE user_id IS NOT NULL AND created_at IS NOT NULL")
    conn.commit()
    print("  agent_enrollments ready; wiki_blocks.recorded_at ready")
    print(f"  Migration {MIGRATION_VERSION} complete")
