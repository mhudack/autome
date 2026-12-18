"""
Migration 150: device connect — one Withings account per person, and where a
connect returns to.

* withings_accounts maps an Autome account to the Withings account it
  connected, UNIQUE on the Withings user id, so a second person can't connect
  the same scale (the Oura equivalent, oura_accounts, is m109). Filled at
  connect from the token response's `userid`, and backfilled for existing
  connections on their next token refresh (pipeline/withings_client.py).
* oauth_states.return_to — the in-app page a connect started from, so it can
  land back there (a fixed allowlist, checked when stored and when used).
* oauth_states.native — the connect was started from the iOS app, whose
  system browser can't carry the web flow's binding cookie; such a connect
  is finished by the app confirming it (services/device_connect.py).
* {oura,withings}_sync_state.history_complete / history_cursor — whether a
  collection's full history is in, and how far back a windowed backfill has
  got. "Is this the first sync" used to be read off whether any sleep rows
  existed, so a first sync that died after the first collection left every
  other collection's history missing for good. Existing rows are marked
  complete: those people's history was imported before this existed, and
  re-fetching years of it unasked would be a surprise.

Schema only, cheap at startup.
"""

MIGRATION_VERSION = 150


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS withings_accounts (
            user_id          INTEGER PRIMARY KEY,
            withings_user_id TEXT NOT NULL UNIQUE,
            updated_at       TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("ALTER TABLE oauth_states ADD COLUMN IF NOT EXISTS return_to TEXT")
    conn.execute("ALTER TABLE oauth_states ADD COLUMN IF NOT EXISTS native BOOLEAN NOT NULL DEFAULT FALSE")
    for table in ("oura_sync_state", "withings_sync_state"):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS history_complete BOOLEAN NOT NULL DEFAULT FALSE")
        conn.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS history_cursor TEXT")
        conn.execute(f"UPDATE {table} SET history_complete = TRUE")
    conn.commit()
