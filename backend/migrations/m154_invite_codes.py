"""
Migration 154: invite codes (HUD-18), traceable grants, revocable waitlist
approvals (HUD-19).

* invite_codes — single-use codes. A person gets three when they activate
  (their first AI answer drawing on two of their own sources); operators mint
  batches for launch, optionally labeled. A code expires 30 days after it is
  made unless redeemed; it can be revoked while unused. Redeeming one writes
  an access_grants row (source 'invite') in the same transaction, so access
  is granted the moment the code is accepted.
* access_grants.inviter_user_id / invite_code — every grant from an invite is
  traceable to who sent it and with which code.
* waitlist.status gains 'revoked' — an approval withdrawn from the approvals
  page (the grant is revoked with it).

Schema only, cheap at startup.
"""

MIGRATION_VERSION = 154


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS invite_codes (
            code             TEXT PRIMARY KEY,
            inviter_user_id  INTEGER,          -- NULL for operator-minted codes
            minted_by        TEXT,             -- operator address, for operator codes
            reason           TEXT NOT NULL CHECK (reason IN ('activation', 'operator')),
            label            TEXT,
            created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
            expires_at       TIMESTAMPTZ NOT NULL,
            revoked_at       TIMESTAMPTZ,
            redeemed_at      TIMESTAMPTZ,
            redeemed_email   TEXT,
            grant_id         INTEGER
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_invite_codes_inviter ON invite_codes (inviter_user_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_invite_codes_label ON invite_codes (label) WHERE label IS NOT NULL")

    conn.execute("ALTER TABLE access_grants ADD COLUMN IF NOT EXISTS inviter_user_id INTEGER")
    conn.execute("ALTER TABLE access_grants ADD COLUMN IF NOT EXISTS invite_code TEXT")

    conn.execute("ALTER TABLE waitlist DROP CONSTRAINT IF EXISTS waitlist_status_check")
    conn.execute("""
        ALTER TABLE waitlist ADD CONSTRAINT waitlist_status_check
        CHECK (status IN ('pending', 'approved', 'declined', 'revoked'))
    """)
    conn.execute("ALTER TABLE waitlist ADD COLUMN IF NOT EXISTS revoked_at TIMESTAMPTZ")
    conn.execute("ALTER TABLE waitlist ADD COLUMN IF NOT EXISTS revoked_by TEXT")
    conn.commit()
