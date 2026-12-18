"""
Migration 270: Peloton API integration tables (HUD-572).

Adds:
  1. `peloton_workouts`: per-(user_id, peloton_workout_id) rows storing class
     metadata (title, instructor, discipline, normalized activity_type),
     output/cadence/resistance/speed/distance/calories/HR summary stats, PR and
     leaderboard rank, and downsampled performance-graph time series JSON.
  2. `peloton_sync_state`: per-(user_id, data_type) sync cursor, Peloton user
     ID/username, and backfill completion state.

OAuth/Auth0 tokens are stored in the existing `oauth_tokens` table under
`service = 'peloton'` (user passwords are never stored).

Idempotent: every DDL uses IF NOT EXISTS and is safe to re-run.
"""

MIGRATION_VERSION = 270

LOCK_TIMEOUT = "SET LOCAL lock_timeout = '10s'"


def migrate(conn) -> None:
    conn.execute(LOCK_TIMEOUT)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS peloton_workouts (
            id BIGSERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            peloton_workout_id TEXT NOT NULL,
            day TEXT NOT NULL,
            start_time TEXT NOT NULL,
            end_time TEXT,
            timezone TEXT,
            duration_seconds INTEGER,
            fitness_discipline TEXT NOT NULL,
            activity_type TEXT NOT NULL,
            title TEXT NOT NULL,
            instructor_name TEXT,
            ride_id TEXT,
            workout_type TEXT,
            status TEXT,
            is_total_work_personal_record BOOLEAN DEFAULT FALSE,
            is_outdoor BOOLEAN DEFAULT FALSE,
            total_work_kj REAL,
            avg_output_watts REAL,
            max_output_watts REAL,
            avg_cadence REAL,
            max_cadence REAL,
            avg_resistance REAL,
            max_resistance REAL,
            avg_speed_kmh REAL,
            max_speed_kmh REAL,
            distance_meters REAL,
            calories REAL,
            average_heart_rate REAL,
            max_heart_rate INTEGER,
            leaderboard_rank INTEGER,
            total_leaderboard_users INTEGER,
            strive_score REAL,
            performance_graph_json TEXT,
            raw_json TEXT,
            synced_at TEXT,
            UNIQUE (user_id, peloton_workout_id)
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_peloton_workouts_user_day "
        "ON peloton_workouts (user_id, day DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_peloton_workouts_user_start "
        "ON peloton_workouts (user_id, start_time DESC)"
    )

    conn.execute("""
        CREATE TABLE IF NOT EXISTS peloton_sync_state (
            user_id INTEGER NOT NULL,
            data_type TEXT NOT NULL,
            last_sync_at TEXT,
            peloton_user_id TEXT,
            peloton_username TEXT,
            last_workout_created_at BIGINT,
            history_complete BOOLEAN DEFAULT FALSE,
            PRIMARY KEY (user_id, data_type)
        )
    """)

    conn.commit()
    print("  created peloton_workouts and peloton_sync_state tables")
    print(f"  Migration {MIGRATION_VERSION} complete")
