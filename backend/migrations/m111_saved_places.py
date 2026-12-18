"""
Migration 111: somewhere to put Google Maps saved places.

Google has no API for a person's saved lists — the Places API answers about
places in general, not about which ones you starred. The only way out is
Takeout, and it gives two different things:

  Maps (your places) -> Saved Places.json   GeoJSON, carries coordinates
  Saved              -> one CSV per list    Starred, Want to go, custom lists;
                                            name, address and URL, no coordinates

So the table holds both shapes. `lat`/`lon` are nullable because the CSV route
arrives without them and has to be geocoded afterwards, and a row that has not
been geocoded yet is still a saved place — it just cannot be drawn.

`list_name` is the Takeout list a place came from ("Starred", "Want to go", a
trip list). The GeoJSON export has no list, so those rows carry 'Saved'.

Identity is (user_id, list_name, title, address). Re-importing a Takeout export
is the normal case — they are downloaded periodically — and it should update
what is there rather than double every pin on the map.
"""

MIGRATION_VERSION = 111


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS saved_places (
            id          SERIAL PRIMARY KEY,
            user_id     INTEGER NOT NULL,
            list_name   TEXT NOT NULL DEFAULT 'Saved',
            title       TEXT NOT NULL,
            address     TEXT,
            note        TEXT,
            url         TEXT,
            lat         DOUBLE PRECISION,
            lon         DOUBLE PRECISION,
            geocoded_at TIMESTAMP,
            source      TEXT NOT NULL DEFAULT 'takeout',
            created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    # COALESCE, because address is nullable and NULLs are distinct in a unique
    # index — two imports of the same address-less pin would both insert.
    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_saved_places_identity
        ON saved_places (user_id, list_name, title, COALESCE(address, ''))
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_saved_places_user "
                 "ON saved_places (user_id)")
    conn.commit()
    n = conn.execute("SELECT COUNT(*) AS n FROM saved_places").fetchone()["n"]
    print(f"  saved_places ready ({n} rows)")
    print(f"  Migration {MIGRATION_VERSION} complete")
