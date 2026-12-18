"""
Migration 251: Workout exercise/set videos stored in private Cloudflare R2 (HUD-504).

  workout_videos  one row per uploaded video clip attached to a manual workout.
                  Primarily set-level (`set_id` references `manual_sets`,
                  ON DELETE SET NULL so deleting a set preserves the clip on the
                  exercise), with optional exercise-level attachment
                  (`set_id IS NULL`). Deleting the workout cascades and removes
                  the rows (the router also deletes the backing R2 objects).

Per person: carries the owner's `user_id`, keyed on `(user_id, id)` matching
m248/m249, included in the SQL tool's `_SQL_OWNED_TABLES` (own rows only), and deleted
(along with its backing R2 objects) and exported with the account
(`account_data.BY_USER_ID`).
"""

MIGRATION_VERSION = 251


def migrate(conn) -> None:
    conn.execute("SET LOCAL lock_timeout = '10s'")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS workout_videos (
            user_id            INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            id                 TEXT NOT NULL,
            workout_id         INTEGER NOT NULL REFERENCES manual_workouts(id) ON DELETE CASCADE,
            set_id             INTEGER REFERENCES manual_sets(id) ON DELETE SET NULL,
            exercise_name      TEXT NOT NULL,
            r2_key             TEXT NOT NULL,
            thumb_r2_key       TEXT,
            content_type       TEXT NOT NULL
                               CHECK (content_type IN ('video/mp4', 'video/quicktime', 'video/webm')),
            size_bytes         BIGINT,
            duration_seconds   REAL,
            width              INTEGER,
            height             INTEGER,
            original_filename  TEXT,
            status             TEXT NOT NULL DEFAULT 'pending'
                               CHECK (status IN ('pending', 'ready')),
            created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (user_id, id)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_workout_videos_workout
            ON workout_videos (user_id, workout_id, created_at)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_workout_videos_set
            ON workout_videos (user_id, set_id) WHERE set_id IS NOT NULL
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_workout_videos_exercise
            ON workout_videos (user_id, exercise_name, created_at DESC)
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
