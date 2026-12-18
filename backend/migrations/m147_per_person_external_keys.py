"""
Migration 147: rows keyed on a third party's id are keyed per person.

- granola_transcripts was PRIMARY KEY (id), Granola's meeting id. Two people
  at the same meeting share that id, and the sync upserts ON CONFLICT (id)
  without touching user_id — so the second person's sync overwrote the first
  person's notes and transcript in place, and never got a row of their own.
- mood_state_of_mind was UNIQUE (hk_uuid) with ON CONFLICT DO NOTHING, so a
  second account importing from the same Health store silently got nothing.

Both now include user_id (tenancy audit, Oct 2026).
"""

MIGRATION_VERSION = 147


def migrate(conn) -> None:
    conn.execute("ALTER TABLE granola_transcripts DROP CONSTRAINT IF EXISTS granola_transcripts_pkey")
    conn.execute("ALTER TABLE granola_transcripts ADD PRIMARY KEY (user_id, id)")
    conn.execute("ALTER TABLE mood_state_of_mind DROP CONSTRAINT IF EXISTS mood_state_of_mind_hk_uuid_key")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS mood_state_of_mind_user_hk_uuid "
        "ON mood_state_of_mind (user_id, hk_uuid)"
    )
