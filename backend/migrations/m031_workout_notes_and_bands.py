"""
Migration 031: Per-exercise notes within a workout + band level on sets.

Adds:
- manual_exercise_notes: free-form notes attached to a given exercise
  *within* a specific manual workout (one row per workout × exercise).
- manual_sets.band_level: 0-9 integer for banded exercises. NULL means
  the set isn't using a band; UI surfaces this when the exercise's
  equipment is a band variant.
"""

MIGRATION_VERSION = 31


def migrate(conn) -> None:
    print("  Creating manual_exercise_notes table")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS manual_exercise_notes (
            id SERIAL PRIMARY KEY,
            workout_id INTEGER NOT NULL REFERENCES manual_workouts(id) ON DELETE CASCADE,
            user_email TEXT NOT NULL,
            exercise_name TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMP NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMP NOT NULL DEFAULT NOW(),
            UNIQUE (workout_id, exercise_name)
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_manual_exercise_notes_workout "
        "ON manual_exercise_notes (workout_id)"
    )

    print("  Adding band_level to manual_sets")
    conn.execute("""
        ALTER TABLE manual_sets
        ADD COLUMN IF NOT EXISTS band_level INTEGER
        CHECK (band_level IS NULL OR band_level BETWEEN 0 AND 9)
    """)

    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
