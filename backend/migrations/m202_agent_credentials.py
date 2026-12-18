"""
Migration 202: the agents, and their credentials (HUD-240).

Seeds one kind='agent' row per configured agent.

agent_clients   one row per issued secret. An agent may hold several (the
                dev box, a Fly file, a cloud routine), each its own row so
                each can be rotated alone. Only the SHA-256 of the secret is
                stored; the secret is 256 random bits, so a fast hash is the
                right one (the same as oauth_clients). (user_id,
                principal_kind) references users(id, kind) and
                principal_kind can only be 'agent', so the database itself
                refuses a client for a person.

agent_tokens    one row per access token minted from a client: its jti, its
                expiry (15 minutes or less) and its revocation. Every agent
                request reads its row (auth/token_manager.validate_agent_token),
                so a revocation takes effect on the next request, and the
                operator's kill switch is one UPDATE. Its (client_id,
                user_id) references the client's, so a token can only ever
                belong to the agent its client was issued to.

Neither table is personal data, and neither is readable through the SQL tool
(dna_server._SQL_DENIED_TABLES). Both carry user_id, so the deletion
classification lists them (services/account_data.py).
"""

MIGRATION_VERSION = 202

LOCK_TIMEOUT = "SET LOCAL lock_timeout = '10s'"


def migrate(conn) -> None:
    conn.execute(LOCK_TIMEOUT)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS agent_clients (
            client_id TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            principal_kind TEXT NOT NULL DEFAULT 'agent' CHECK (principal_kind = 'agent'),
            secret_hash TEXT NOT NULL,
            label TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            last_used_at TIMESTAMPTZ,
            revoked_at TIMESTAMPTZ,
            FOREIGN KEY (user_id, principal_kind) REFERENCES users (id, kind) ON DELETE CASCADE,
            UNIQUE (client_id, user_id)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_agent_clients_user ON agent_clients (user_id)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS agent_tokens (
            jti TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            client_id TEXT NOT NULL,
            issued_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            expires_at TIMESTAMPTZ NOT NULL,
            last_used_at TIMESTAMPTZ,
            revoked_at TIMESTAMPTZ,
            CHECK (expires_at <= issued_at + interval '15 minutes'),
            FOREIGN KEY (client_id, user_id) REFERENCES agent_clients (client_id, user_id) ON DELETE CASCADE
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_agent_tokens_user ON agent_tokens (user_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_agent_tokens_expires ON agent_tokens (expires_at)")
    conn.commit()
    print("  agent_clients, agent_tokens ready")
    print(f"  Migration {MIGRATION_VERSION} complete")
