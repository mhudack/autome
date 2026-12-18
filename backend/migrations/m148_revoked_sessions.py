"""
Migration 148: revoked_sessions — signing out ends the session.

Session cookies are JWTs that were valid until they expired, and the rolling
refresh re-issued them before that ever happened. Logging out only deleted
the cookie, so a copied cookie — or a person taken off the allowlist — kept
working indefinitely (tenancy audit, Oct 2026). Sessions now carry a jti, and
logging out records it here until the token would have expired anyway.
"""

MIGRATION_VERSION = 148


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS revoked_sessions (
            jti TEXT PRIMARY KEY,
            user_id INTEGER,
            expires_at TIMESTAMPTZ NOT NULL,
            revoked_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_revoked_sessions_expires ON revoked_sessions (expires_at)")
