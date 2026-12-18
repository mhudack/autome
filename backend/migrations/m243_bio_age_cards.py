"""
Migration 243: shareable biological-age cards (HUD-41).

* bio_age_cards — one row per card a person chose to create. `token` is the
  public handle in the link (random, urlsafe, 22+ characters); `points` is a
  snapshot taken when the card was created, [{date, phenoage,
  chronological_age}] rounded to one decimal, so a later lab upload never
  changes a card already shared. `invite_code` is one of the person's own
  unused codes, chosen at creation (NULL when they had none or left it out).
  `revoked_at` turns the public link off.

Public by token, so no reader grant (rls_catalog EXEMPT). Schema only,
idempotent, cheap at startup.
"""

MIGRATION_VERSION = 243


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS bio_age_cards (
            token        TEXT PRIMARY KEY,
            user_id      INTEGER NOT NULL,
            invite_code  TEXT,
            points       JSONB NOT NULL,
            created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
            revoked_at   TIMESTAMPTZ
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_bio_age_cards_user ON bio_age_cards (user_id)")
    conn.commit()
