"""
Migration 117: what kind of workout a manual row actually is.

`manual_workouts` began as strength sessions, so the unified list hardcodes
`'strength_training' as activity_type` for every row it returns from that
table. That was true when the only things in there were lifts.

It stopped being true the moment HealthKit imports landed. A Peloton ride and
a Strava run go into the same table, and both were coming out labelled strength
training — which puts them in the wrong charts, the wrong filters, and the
wrong totals, while looking perfectly ordinary in a list.

So the table carries its own answer now. Existing rows are left NULL and the
query coalesces to 'strength_training', which is what they have always been
reported as and is correct for all of them: everything in there before this
was a lift.
"""

MIGRATION_VERSION = 117


def migrate(conn) -> None:
    conn.execute("""
        ALTER TABLE manual_workouts
        ADD COLUMN IF NOT EXISTS activity_type TEXT
    """)
    conn.commit()

    # Verify, for the reason m116 exists.
    row = conn.execute("""
        SELECT column_name FROM information_schema.columns
        WHERE table_name = 'manual_workouts' AND column_name = 'activity_type'
    """).fetchone()
    if not row:
        raise RuntimeError("activity_type was not added to manual_workouts")

    n = conn.execute("SELECT COUNT(*) AS n FROM manual_workouts "
                     "WHERE activity_type IS NULL").fetchone()["n"]
    print(f"  manual_workouts.activity_type ready ({n} rows keep the "
          f"strength_training default)")
    print(f"  Migration {MIGRATION_VERSION} complete")
