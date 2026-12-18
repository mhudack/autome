"""
Migration 115: room for workouts that came from Apple Health.

Workout sync has been one-directional since it was written: FullDNA pushes its
own manual sessions INTO Apple Health, and reads back only far enough to avoid
writing the same one twice. Anything another app put in Health — a Peloton
ride, a Strava run, an Apple Fitness session — has never been looked at.

`manual_workouts` already carries `source` and `external_id`, with a unique
index that makes a re-import idempotent. The catch is that `external_id` is an
INTEGER, and HealthKit identifies a workout by UUID. So this adds a text
identity alongside it rather than overloading a numeric column with a string,
or hashing a UUID into an int and hoping.

Two identity columns on one table is not lovely. The alternative — widening
`external_id` to TEXT — would rewrite every existing Oura and Strong row's
identity for the benefit of a source that has none of them, and the unique
index those rows depend on with it. A second nullable column costs one index
and touches nothing that already works.
"""

MIGRATION_VERSION = 115


def migrate(conn) -> None:
    conn.execute("""
        ALTER TABLE manual_workouts
        ADD COLUMN IF NOT EXISTS external_uid TEXT
    """)
    # Where it came from, as Apple reports it — "Peloton", "Strava". Kept
    # because "source" will read 'healthkit' for all of them, which says how it
    # arrived and nothing about what it was.
    conn.execute("""
        ALTER TABLE manual_workouts
        ADD COLUMN IF NOT EXISTS source_app TEXT
    """)
    # Same shape as the external_id index: partial, so the rows without a UUID
    # (every one that exists today) are simply not in it.
    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_manual_workouts_external_uid
        ON manual_workouts (user_id, source, external_uid)
        WHERE external_uid IS NOT NULL
    """)
    conn.commit()

    n = conn.execute(
        "SELECT COUNT(*) AS n FROM manual_workouts WHERE external_uid IS NOT NULL"
    ).fetchone()["n"]
    print(f"  manual_workouts.external_uid ready ({n} imported rows)")
    print(f"  Migration {MIGRATION_VERSION} complete")
