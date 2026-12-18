"""
Migration 194: support_email_consents — the person's opt-in to support
replies emailed in full (HUD-118).

By default a support reply email says only that there is a reply and links
to the thread. A person may opt in to the full reply and their earlier
messages by email; CLAUDE.md ("Email") requires that to be a separate,
explicit opt-in per person with its own consent. One row per consent given:

  consent_version  which wording they agreed to (services/support_email.py)
  consented_at     when they turned it on
  withdrawn_at     when they turned it off; NULL while it is on
  enabled          withdrawn_at IS NULL (generated, never written)

Turning it on again after withdrawing is a new row, so the history of
consents and withdrawals stays. At most one row per person is live (the
partial unique index).

Every row carries the owner's user_id: in the SQL tool's owned list (its
reader policy comes from there), deleted and exported with the account
(account_data.BY_USER_ID).
"""

MIGRATION_VERSION = 194


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS support_email_consents (
            id               SERIAL PRIMARY KEY,
            user_id          INTEGER NOT NULL,
            consent_version  TEXT NOT NULL,
            consented_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
            withdrawn_at     TIMESTAMPTZ,
            enabled          BOOLEAN GENERATED ALWAYS AS (withdrawn_at IS NULL) STORED,
            CHECK (withdrawn_at IS NULL OR withdrawn_at >= consented_at)
        )
    """)
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_support_email_consents_live "
                 "ON support_email_consents (user_id) WHERE withdrawn_at IS NULL")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_support_email_consents_user "
                 "ON support_email_consents (user_id, consented_at)")
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
