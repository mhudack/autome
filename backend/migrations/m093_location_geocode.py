"""
Migration 093: a cache for reverse geocoding, so a place is looked up once.

`visits.resolved_place` and `location_days.primary_place` want a human name —
"New York, NY", "Brighton" — and the only keyless source for that is
Nominatim, whose usage policy is explicit: identify yourself, one request a
second, and cache. A phone that reports a fix every few minutes would hammer
it forever without a cache, so the cache is not an optimization here, it is
the condition of being allowed to use the service at all.

Why the key is the coordinate rounded to 2 decimal places
---------------------------------------------------------
The cell is ~1.1 km north-south and ~0.7 km east-west at London's latitude.
That is the resolution at which the *answer* stops changing: a house, its
street and the block around it are all "Brighton", so rounding to 2dp turns
a week of jittering dwell fixes into one lookup. Going finer defeats the
point — at 3dp (~110 m) ordinary GPS noise inside one building mints a new
cache key several times a day, which is precisely the traffic the policy
forbids. Going coarser starts merging places we would name differently: 1dp
is an ~11 km cell, which swallows neighbouring towns and the coast
into one name.

A row with `place` NULL is a real answer — the geocoder was asked and had no
name for that cell (mid-ocean, mid-Sahara) — and stops us asking again. A
network failure is deliberately NOT cached, so it retries on the next rollup.
"""

# 92 is the live max; check schema_migrations, not the highest file here.
MIGRATION_VERSION = 93


def migrate(conn) -> None:
    print("  Creating geocode_cache...")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS geocode_cache (
            -- NUMERIC, not float: this is a primary key and it is compared
            -- for exact equality on every lookup, so it must not depend on
            -- binary rounding. The values are always the caller's coordinate
            -- rounded to 2dp (see module docstring).
            lat_key NUMERIC(5,2) NOT NULL,
            lon_key NUMERIC(5,2) NOT NULL,
            -- The display name, e.g. "New York, NY" or "Brighton".
            -- NULL means "asked, and there is no name here".
            place TEXT,
            locality TEXT,
            region TEXT,
            country TEXT,
            country_code TEXT,
            provider TEXT,
            -- The geocoder's own answer, kept so the formatting rule can be
            -- changed and re-applied without asking the network again.
            raw JSONB,
            looked_up_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (lat_key, lon_key)
        )
    """)

    # Not user-scoped on purpose: a place name is a fact about the world, so
    # one household's lookups should serve everyone.
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_geocode_cache_place
        ON geocode_cache (place)
    """)

    conn.commit()
    n = conn.execute("SELECT COUNT(*) AS n FROM geocode_cache").fetchone()
    print(f"  {n['n']} cached cell(s)")
    print(f"  Migration {MIGRATION_VERSION} complete")
