"""
Migration 083: OAuth dynamic client registration (RFC 7591) support.

Codex's MCP client registers itself at runtime rather than being created
by hand in Settings. Registered clients carry their allowed redirect URIs
(validated at authorize time — mandatory once strangers can register) and
an auth method ('none' for public PKCE clients like Codex). approved_at
implements the consent screen: a dynamically-registered client gets a
code only after the user has approved it once in the browser. Existing
hand-registered clients (Claude) are grandfathered as approved.
"""

# 82 is the live max; check schema_migrations, not the highest file here.
MIGRATION_VERSION = 83


def migrate(conn) -> None:
    print("  Extending oauth_clients for dynamic registration...")
    conn.execute("""
        ALTER TABLE oauth_clients
        ADD COLUMN IF NOT EXISTS redirect_uris TEXT
    """)
    conn.execute("""
        ALTER TABLE oauth_clients
        ADD COLUMN IF NOT EXISTS token_endpoint_auth_method TEXT
            NOT NULL DEFAULT 'client_secret_post'
    """)
    conn.execute("""
        ALTER TABLE oauth_clients
        ADD COLUMN IF NOT EXISTS approved_at TEXT
    """)
    # Hand-registered clients predate consent; they were created by the
    # logged-in user in Settings, which is approval.
    conn.execute("""
        UPDATE oauth_clients SET approved_at = created_at
        WHERE approved_at IS NULL
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
