"""
Migration 183: legal_acceptances — which version of the terms and the privacy
policy each person accepted, and when (HUD-62).

One row per (person, document, version). `document` is 'terms' or 'privacy';
`version` is an id from services/legal.py (`terms-2026-10-10`), the same ids
the frontend's registry (frontend/src/lib/legal.ts) uses for the stable URLs
/terms/<version> and /privacy/<version>. Accepting the same version twice is
a no-op (the unique key), so a retried request records nothing new.

* A 'terms' row records that the person agreed to the terms. A 'privacy'
  row records only that the policy was SHOWN to them at that version: a
  privacy policy is a notice, not something people accept, and this row is
  never consent to anything (GDPR Art. 9 consent to process health data is
  separate and explicit; HUD-33).
* `source` is where it was agreed to or shown: 'web' (the session cookie) or 'ios'
  (the app's bearer token).
* `prior_version` is the version of that document the person had accepted
  before this one, or NULL for their first acceptance — which is how a
  re-acceptance after a change is told apart from a first one.

Per-person: carries user_id, is in the SQL tool's `_SQL_OWNED_TABLES` (the
reader policy shows a person their own rows) and in account_data.BY_USER_ID
(deleted and exported with the account).
"""

MIGRATION_VERSION = 183


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS legal_acceptances (
            id             SERIAL PRIMARY KEY,
            user_id        INTEGER NOT NULL,
            document       TEXT NOT NULL CHECK (document IN ('terms', 'privacy')),
            version        TEXT NOT NULL,
            accepted_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            source         TEXT NOT NULL CHECK (source IN ('web', 'ios')),
            prior_version  TEXT
        )
    """)
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_legal_acceptances_version "
                 "ON legal_acceptances (user_id, document, version)")
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
