"""
Migration 059: Granola OAuth ("Connect Granola" button) (#79).

Replaces the refresh-token-from-keychain bootstrap with a standard OAuth 2.1 +
PKCE + dynamic-client-registration flow against Granola's MCP auth server
(mcp-auth.granola.ai). granola_auth gains the registered client_id; a small
state table holds the per-flow PKCE verifier.
"""

MIGRATION_VERSION = 59


def migrate(conn) -> None:
    conn.execute("ALTER TABLE granola_auth ADD COLUMN IF NOT EXISTS client_id TEXT")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS granola_oauth_state (
            state TEXT PRIMARY KEY,
            code_verifier TEXT NOT NULL,
            redirect_uri TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
