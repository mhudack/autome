"""
Migration 151: access_grants — who may sign in, in the database (HUD-16).

Access was the ALLOWED_USERS Fly secret, so adding a person meant a secret
change and a restart, and invitations and the waitlist (HUD-17) need access
granted the moment someone is approved. auth_config.is_email_allowed now reads
this table (cached ~60s, so revocation lands within a minute); OPERATORS stays
an env var.

Seeded from the current ALLOWED_USERS (source 'admin'). Fails closed: an
empty table admits nobody unless ALLOW_ANY_GOOGLE_USER is set.

Schema plus a handful of seed rows, cheap at startup.
"""

import os

MIGRATION_VERSION = 151


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS access_grants (
            id          SERIAL PRIMARY KEY,
            email       TEXT NOT NULL,
            granted_by  TEXT,
            source      TEXT NOT NULL CHECK (source IN ('admin', 'invite', 'waitlist')),
            created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            revoked_at  TIMESTAMPTZ,
            -- Set on the grantee's first successful sign-in, so the
            -- first_sign_in event fires once.
            first_sign_in_at TIMESTAMPTZ
        )
    """)
    # One live grant per address; a revoked one can be re-granted.
    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS uq_access_grants_live_email
        ON access_grants (lower(email)) WHERE revoked_at IS NULL
    """)
    seeds = [e.strip().lower() for e in os.getenv("ALLOWED_USERS", "").split(",") if e.strip()]
    for email in seeds:
        conn.execute(
            # first_sign_in_at set: these people have been signing in for
            # months, and the first_sign_in event is for new arrivals.
            "INSERT INTO access_grants (email, granted_by, source, first_sign_in_at) "
            "SELECT %s, 'ALLOWED_USERS', 'admin', now() "
            "WHERE NOT EXISTS (SELECT 1 FROM access_grants WHERE lower(email) = %s AND revoked_at IS NULL)",
            (email, email))
    conn.commit()
    print(f"  access_grants ready ({len(seeds)} seeded from ALLOWED_USERS)")
