"""
Migration 041: materialise a per-user exercise-name cache.

The [[exercise:…]] suggest branch was joining strong_sets ⨝
strong_workouts (and manual_sets standalone) on every keystroke,
grouping by exercise_name and counting workouts. With years of
training history those tables have tens of thousands of rows; the
trigram index on exercise_name from m040 helps the typed-query case
but the empty-query path and the workout_count aggregation are still
expensive.

Same pattern as user_gene_variant_counts (m037): flatten the join
once per user into a small per-(user_email, exercise_name) row with
the workout_count + max_weight + last_performed. The suggest endpoint
then does a PK-covered lookup instead of an unbounded scan/join.

Refresh policy: on workout writes (manual save, strong import). The
cache rebuild also runs as part of variant uploads for symmetry.
Manual rebuild via POST /api/workouts/refresh-exercise-cache.
"""

MIGRATION_VERSION = 41


def migrate(conn) -> None:
    print("  Creating user_exercise_summary cache table")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS user_exercise_summary (
            user_email TEXT NOT NULL,
            exercise_name TEXT NOT NULL,
            workout_count INTEGER NOT NULL,
            total_sets INTEGER NOT NULL,
            max_weight REAL,
            total_volume REAL,
            first_performed DATE,
            last_performed DATE,
            refreshed_at TIMESTAMP NOT NULL DEFAULT NOW(),
            PRIMARY KEY (user_email, exercise_name)
        )
    """)
    # ILIKE prefix/substring within the user's row slice; the table
    # stays small (each user has on the order of hundreds of distinct
    # exercise names) so even a seq scan is cheap.
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_user_exercise_summary_lookup "
        "ON user_exercise_summary (user_email, lower(exercise_name))"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_user_exercise_summary_name_trgm "
        "ON user_exercise_summary USING gin (exercise_name gin_trgm_ops)"
    )

    print("  Backfilling user_exercise_summary from existing sets")
    conn.execute("""
        INSERT INTO user_exercise_summary
            (user_email, exercise_name, workout_count, total_sets,
             max_weight, total_volume, first_performed, last_performed,
             refreshed_at)
        SELECT user_email,
               exercise_name,
               COUNT(DISTINCT workout_id) AS workout_count,
               COUNT(*) AS total_sets,
               MAX(weight_kg) AS max_weight,
               SUM(COALESCE(weight_kg, 0) * COALESCE(reps, 0)) AS total_volume,
               MIN(date) AS first_performed,
               MAX(date) AS last_performed,
               NOW()
        FROM (
            SELECT w.user_email,
                   s.exercise_name,
                   ('s' || w.id) AS workout_id,
                   s.weight_kg,
                   s.reps,
                   w.date::date AS date
            FROM strong_sets s
            JOIN strong_workouts w ON s.workout_id = w.id
            WHERE s.set_order != 'Rest Timer'
              AND s.exercise_name IS NOT NULL AND s.exercise_name <> ''
              AND w.date IS NOT NULL AND w.date <> ''
            UNION ALL
            SELECT ms.user_email,
                   ms.exercise_name,
                   ('m' || ms.workout_id) AS workout_id,
                   ms.weight_kg,
                   ms.reps,
                   ms.completed_at::date AS date
            FROM manual_sets ms
            WHERE ms.set_type != 'rest'
              AND ms.exercise_name IS NOT NULL AND ms.exercise_name <> ''
        ) t
        GROUP BY user_email, exercise_name
        ON CONFLICT (user_email, exercise_name) DO UPDATE SET
            workout_count = EXCLUDED.workout_count,
            total_sets = EXCLUDED.total_sets,
            max_weight = EXCLUDED.max_weight,
            total_volume = EXCLUDED.total_volume,
            first_performed = EXCLUDED.first_performed,
            last_performed = EXCLUDED.last_performed,
            refreshed_at = NOW()
    """)

    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
