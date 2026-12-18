"""
Migration 118: heart rate on imported workouts.

The unified workout shape has carried `average_heart_rate` and
`max_heart_rate` since Oura was the only source that had them; every row out
of `manual_workouts` reported NULL for both because the table had nowhere to
put them.

HealthKit imports changed what that costs. A Peloton ride's whole story is its
heart rate — 275 calories over 30 minutes says almost nothing on its own, and
the numbers exist on the phone, attached to the workout or recorded alongside
it by the watch. They were simply being dropped on the way in.

Nullable, and no backfill. The two rides already imported were read before the
app knew to ask for these, and inventing a plausible average is worse than an
honest gap — the next import re-reads them by UUID and fills them in properly.
"""

MIGRATION_VERSION = 118


def migrate(conn) -> None:
    for col in ("average_heart_rate", "max_heart_rate"):
        conn.execute(f"ALTER TABLE manual_workouts ADD COLUMN IF NOT EXISTS {col} INTEGER")
    conn.commit()

    # Verify, for the reason m116 exists: IF NOT EXISTS promises a name, and a
    # migration that cannot tell whether it worked is how a broken endpoint
    # shipped reporting success.
    present = {
        r["column_name"] for r in conn.execute("""
            SELECT column_name FROM information_schema.columns
            WHERE table_name = 'manual_workouts'
              AND column_name IN ('average_heart_rate', 'max_heart_rate')
        """).fetchall()
    }
    missing = {"average_heart_rate", "max_heart_rate"} - present
    if missing:
        raise RuntimeError(f"columns not created: {sorted(missing)}")

    n = conn.execute("SELECT COUNT(*) AS n FROM manual_workouts "
                     "WHERE average_heart_rate IS NOT NULL").fetchone()["n"]
    print(f"  manual_workouts heart-rate columns ready ({n} rows carry one)")
    print(f"  Migration {MIGRATION_VERSION} complete")
