"""
Migration 234: books, movies and TV recommendations (HUD-392).

  media_recommendations  a list Claude fills (through the MCP tools) when it
                         recommends a specific book, movie or show the person
                         wants to read or watch, and the person works through:
                         queued -> in_progress -> done or dropped, with a
                         rating once it is done or dropped.

One row per person per (media_type, title, year): the unique index folds case
and surrounding whitespace in the title and treats a missing year as 0, so
adding the same title twice is one row (the service upserts on it).
`completed_at` is set while status is 'done' and null otherwise. A rating is
only held while status is done or dropped. Bounds are kept here as well as in
the app (backend/services/recommendations.py).

Per person: carries the owner's user_id, is in the SQL tool's
`_SQL_OWNED_TABLES` (reader policy: own rows) and is deleted and exported with
the account (account_data.BY_USER_ID).

HUD-392 claimed m234.
"""

MIGRATION_VERSION = 234


def migrate(conn) -> None:
    conn.execute("SET LOCAL lock_timeout = '10s'")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS media_recommendations (
            id              SERIAL PRIMARY KEY,
            user_id         INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            media_type      TEXT NOT NULL CHECK (media_type IN ('book', 'movie', 'tv')),
            title           TEXT NOT NULL CHECK (btrim(title) <> '' AND char_length(title) <= 300),
            creator         TEXT CHECK (char_length(creator) <= 300),
            year            INTEGER CHECK (year BETWEEN 1000 AND 2200),
            status          TEXT NOT NULL DEFAULT 'queued'
                            CHECK (status IN ('queued', 'in_progress', 'done', 'dropped')),
            rating          TEXT CHECK (rating IN ('loved', 'liked', 'meh', 'disliked')),
            why             TEXT CHECK (char_length(why) <= 1000),
            where_to_watch  TEXT CHECK (char_length(where_to_watch) <= 300),
            recommended_by  TEXT NOT NULL DEFAULT 'Claude'
                            CHECK (char_length(recommended_by) <= 100),
            notes           TEXT CHECK (char_length(notes) <= 4000),
            created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
            completed_at    TIMESTAMPTZ,
            CHECK (rating IS NULL OR status IN ('done', 'dropped'))
        )
    """)
    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS media_recommendations_identity
            ON media_recommendations (user_id, media_type, lower(btrim(title)), COALESCE(year, 0))
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS media_recommendations_user_created
            ON media_recommendations (user_id, created_at DESC)
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
