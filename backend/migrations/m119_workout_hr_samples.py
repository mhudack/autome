"""
Migration 119: the heart-rate series behind an imported workout.

Zone 2 is measured, not credited: `/api/oura/zone2` sums the seconds a
measured heart rate sat inside the band, from `oura_heart_rate`. That is the
right way to compute it and the reason a workout with no HR contributes
nothing.

It also means a real half-hour at 111 bpm can vanish. On Aug 24 a Peloton ride
ran 30 minutes at 107–115 bpm — squarely zone 2 — and scored ~0, because Oura
never classified it as a workout. Its samples were tagged `awake`, which the
zone-2 query excludes, and `awake` sampling is every 5–10 minutes anyway: three
samples across half an hour, against gaps capped at 60 seconds.

So the phone's own series gets stored here. HealthKit has it densely for a
ride Peloton recorded, whether or not the ring recognised what was happening.

`avg`/`max` on manual_workouts (m118) are not enough for this. Zone 2 asks how
long the heart rate was inside a band, and an average of 111 says nothing about
how much of the ride was spent between 106 and 124 — a session alternating 90
and 132 averages the same and contains no zone 2 at all.

Samples cascade with their workout: deleting a ride should not leave its
heartbeat behind.
"""

MIGRATION_VERSION = 119


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS workout_hr_samples (
            id         BIGSERIAL PRIMARY KEY,
            user_id    INTEGER NOT NULL,
            workout_id INTEGER NOT NULL
                       REFERENCES manual_workouts(id) ON DELETE CASCADE,
            ts_utc     TIMESTAMP NOT NULL,
            bpm        SMALLINT NOT NULL
        )
    """)
    # One reading per instant per workout, so a re-import replaces rather than
    # doubles the series — and doubling it would double the zone-2 minutes.
    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_workout_hr_identity
        ON workout_hr_samples (workout_id, ts_utc)
    """)
    # The zone-2 scan reads a date range for one person.
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_workout_hr_user_ts
        ON workout_hr_samples (user_id, ts_utc)
    """)
    conn.commit()

    n = conn.execute("SELECT COUNT(*) AS n FROM workout_hr_samples").fetchone()["n"]
    workouts = conn.execute(
        "SELECT COUNT(DISTINCT workout_id) AS n FROM workout_hr_samples").fetchone()["n"]
    print(f"  workout_hr_samples ready ({n} samples across {workouts} workouts)")
    print(f"  Migration {MIGRATION_VERSION} complete")
