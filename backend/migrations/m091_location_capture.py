"""
Migration 091: passive location capture — raw fixes, visits, daily rollup.

The app assumes Europe/London for every day boundary, so a dinner eaten at
7pm in New York lands on the wrong calendar day in the food log, the calorie
goal window and the diary. Fixing that needs to know where the user was, which
needs the phone to say so.

Three tables, in increasing order of interpretation:

  location_fixes   what the phone reported. Append-only, kept forever.
  visits           arrive/depart dwell events from CLVisit.
  location_days    one row per day: the timezone that day's boundaries use,
                   where he mostly was, how far he moved, the weather.

`location_fixes` is the record and the other two are derived, so a bad
geocode or a changed day-tz rule is a re-run rather than a data loss. Raw
timestamps are UTC everywhere; `location_days.primary_tz` is the only place a
local day boundary is decided.

The existing manual daily_locations table remains available during the transition.
"""

# 90 is the live max; check schema_migrations, not the highest file here.
MIGRATION_VERSION = 91


def migrate(conn) -> None:
    print("  Creating location_fixes...")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS location_fixes (
            id BIGSERIAL PRIMARY KEY,
            user_email TEXT NOT NULL,
            ts_utc TIMESTAMP NOT NULL,
            lat DOUBLE PRECISION NOT NULL,
            lon DOUBLE PRECISION NOT NULL,
            accuracy_m REAL,
            -- 'slc' | 'visit' | 'oneshot' | 'legacy'
            source TEXT NOT NULL DEFAULT 'oneshot',
            battery_pct REAL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    # The phone re-sends a batch it isn't sure landed, so ingest has to be
    # idempotent on the thing that identifies a fix: who, when, where.
    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_location_fixes_dedupe
        ON location_fixes (user_email, ts_utc, lat, lon)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_location_fixes_user_ts
        ON location_fixes (user_email, ts_utc DESC)
    """)

    print("  Creating visits...")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS visits (
            id BIGSERIAL PRIMARY KEY,
            user_email TEXT NOT NULL,
            arrival_utc TIMESTAMP NOT NULL,
            -- NULL while the visit is still open; CLVisit reports departure
            -- later, so a row is updated in place rather than inserted twice.
            departure_utc TIMESTAMP,
            lat DOUBLE PRECISION NOT NULL,
            lon DOUBLE PRECISION NOT NULL,
            accuracy_m REAL,
            resolved_place TEXT,
            source TEXT NOT NULL DEFAULT 'visit',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_visits_dedupe
        ON visits (user_email, arrival_utc, lat, lon)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_visits_user_arrival
        ON visits (user_email, arrival_utc DESC)
    """)

    print("  Creating location_days...")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS location_days (
            id BIGSERIAL PRIMARY KEY,
            user_email TEXT NOT NULL,
            day DATE NOT NULL,
            -- The IANA zone this day's boundaries are computed in. Every
            -- "today" in the app should end up asking this column.
            primary_tz TEXT,
            primary_place TEXT,
            primary_lat DOUBLE PRECISION,
            primary_lon DOUBLE PRECISION,
            places_visited JSONB NOT NULL DEFAULT '[]',
            distance_km REAL,
            weather_summary JSONB,
            -- How the day's tz was decided, so a surprising boundary can be
            -- explained instead of guessed at: 'fix' | 'carried' | 'legacy'.
            tz_source TEXT,
            fix_count INTEGER NOT NULL DEFAULT 0,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_location_days_user_day
        ON location_days (user_email, day)
    """)

    # Carry the manual labels over. They have real coordinates and a real
    # timezone already, so they become location_days rows flagged 'legacy'
    # and a synthetic visit each — enough for a pre-cutover diary page to
    # keep showing where he was.
    print("  Migrating daily_locations (legacy manual labels)...")
    conn.execute("""
        INSERT INTO location_days
            (user_email, day, primary_tz, primary_place, primary_lat, primary_lon,
             places_visited, tz_source, fix_count)
        SELECT user_email, date, COALESCE(timezone, 'Europe/London'), label,
               latitude, longitude,
               CASE WHEN label IS NULL THEN '[]'::jsonb
                    ELSE jsonb_build_array(label) END,
               'legacy', 0
        FROM daily_locations
        WHERE NOT EXISTS (
            SELECT 1 FROM location_days ld
            WHERE ld.user_email = daily_locations.user_email
              AND ld.day = daily_locations.date
        )
    """)
    conn.execute("""
        INSERT INTO visits
            (user_email, arrival_utc, departure_utc, lat, lon, resolved_place, source)
        SELECT user_email, date::timestamp, date::timestamp + INTERVAL '1 day',
               latitude, longitude, label, 'legacy'
        FROM daily_locations
        WHERE latitude IS NOT NULL
        ON CONFLICT (user_email, arrival_utc, lat, lon) DO NOTHING
    """)

    conn.commit()
    moved = conn.execute(
        "SELECT COUNT(*) AS n FROM location_days WHERE tz_source = 'legacy'"
    ).fetchone()
    print(f"  {moved['n']} legacy day(s) carried over from daily_locations")
    print(f"  Migration {MIGRATION_VERSION} complete")
