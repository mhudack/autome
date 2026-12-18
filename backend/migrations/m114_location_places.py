"""
Migration 114: places you have named, and the wiki pages that are them.

A visit is a dwell the phone noticed: an arrival, a departure, a coordinate,
and whatever reverse geocoding made of it. Geocoding resolves at settlement
zoom, so forty evenings at the same pub arrive as forty rows all called
"Brighton" — the name of the village, not of the thing you were doing.

This is where a person's own name for a coordinate lives.

The important decision: **the name IS a wiki page title.** There is no separate
notes field here and no parallel annotation store. Naming a place ensures a
wiki page of that title exists, and everything the wiki already does comes for
free — `[[The Jolly Sailors]]` in any daily note links to it, backlinks
accumulate, the graph includes it, search finds it. A second place to write
prose about a place would have to be kept in step with the first, and the app
already has one that works.

Which is also why there is no per-visit note column. Prose about one evening
belongs in that evening's daily note, where the date already is, linked to the
place with a wikilink. Two annotation systems for the same paragraph is the
kind of duplication this schema is trying not to grow.

Named places are matched to visits by proximity rather than by foreign key.
Visits arrive continuously from the phone and the naming happens afterwards, so
a stored link would have to be backfilled on every insert and rewritten every
time a radius moved. `radius_m` defaults to 120, which is wide enough to
absorb the jitter CLVisit reports for one building and narrow enough to keep
two pubs on the same street apart.
"""

MIGRATION_VERSION = 114


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS location_places (
            id         BIGSERIAL PRIMARY KEY,
            user_id    INTEGER NOT NULL,
            name       TEXT NOT NULL,
            lat        DOUBLE PRECISION NOT NULL,
            lon        DOUBLE PRECISION NOT NULL,
            radius_m   INTEGER NOT NULL DEFAULT 120,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    # One place per name, case-insensitively, because the name is a wiki title
    # and the wiki resolves titles case-insensitively. Two places called "The
    # Anchor" and "the anchor" would be one page and two pins.
    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_location_places_name
        ON location_places (user_id, lower(name))
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_location_places_user "
                 "ON location_places (user_id)")
    conn.commit()
    n = conn.execute("SELECT COUNT(*) AS n FROM location_places").fetchone()["n"]
    print(f"  location_places ready ({n} rows)")
    print(f"  Migration {MIGRATION_VERSION} complete")
