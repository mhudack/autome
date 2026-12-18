"""
Migration 237: remember that Apple Health had no heart rate for a workout (HUD-408).

`need_heart_rate` listed every workout with no stored samples, and the phone
skipped an empty series, so a workout Health holds no heart rate for was asked
about on every sync. The phone now posts the empty series and the server
records it here: hr_empty_checks counts the empty answers (capped at 2) and
hr_checked_at is when the last one arrived. One empty answer is re-asked after
24 hours, for Oura writing late (HUD-318); a second ends the asking.

Nullable / defaulted columns, no backfill: an existing workout starts at 0 and
is asked once more, then settles. HUD-408 claims m237.
"""

MIGRATION_VERSION = 237


def migrate(conn) -> None:
    conn.execute("ALTER TABLE IF EXISTS manual_workouts "
                 "ADD COLUMN IF NOT EXISTS hr_empty_checks INTEGER NOT NULL DEFAULT 0")
    conn.execute("ALTER TABLE IF EXISTS manual_workouts "
                 "ADD COLUMN IF NOT EXISTS hr_checked_at TIMESTAMPTZ")
    conn.commit()
