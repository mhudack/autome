"""
Migration 228: gratitude journal (HUD-320).

  gratitude_entries  one row per person and day: three short lines of what
                     they were grateful for (a JSON array of exactly three
                     strings, each at most 200 characters, at least one not
                     blank). Editing the same day replaces the row. The
                     bounds are held here as well as in the app
                     (backend/services/gratitude.py).

Per person and off by default (`gratitude.enabled`). The table carries the
owner's user_id, is in the SQL tool's `_SQL_OWNED_TABLES` and behind a reader
policy that also needs the person's own `gratitude.enabled` to be true
(hh_pref_on, as for the GLP-1 tables), and is deleted and exported with the
account (account_data.BY_USER_ID). Off keeps the data.
"""

MIGRATION_VERSION = 228


def migrate(conn) -> None:
    conn.execute("SET LOCAL lock_timeout = '10s'")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS gratitude_entries (
            id          SERIAL PRIMARY KEY,
            user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            entry_date  DATE NOT NULL CHECK (entry_date >= DATE '2000-01-01'),
            items       JSONB NOT NULL,
            created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            CHECK (jsonb_typeof(items) = 'array' AND jsonb_array_length(items) = 3),
            CHECK (jsonb_typeof(items -> 0) = 'string' AND jsonb_typeof(items -> 1) = 'string'
                   AND jsonb_typeof(items -> 2) = 'string'),
            CHECK (char_length(items ->> 0) <= 200 AND char_length(items ->> 1) <= 200
                   AND char_length(items ->> 2) <= 200),
            CHECK (btrim(items ->> 0) <> '' OR btrim(items ->> 1) <> '' OR btrim(items ->> 2) <> ''),
            UNIQUE (user_id, entry_date)
        )
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
