"""
Migration 268: Withings segmental body composition & position data (HUD-565).

Adds:
  1. `withings_segmental_measurements`: per-(user_id, grpid, position) rows for
     Body Scan segmental fat-free mass (meastype 173), fat mass (174), and
     muscle mass (175) across torso (12), left arm (3), right arm (2),
     left leg (10), and right leg (11), preserving raw Withings position codes.
  2. Additional Body Scan whole-body columns on `withings_measurements`:
     `extracellular_water` (168), `intracellular_water` (169),
     `visceral_fat` (170), `basal_metabolic_rate` (226), `metabolic_age` (227),
     `device_model`, and `measure_positions` (JSON map of metric -> position).
  3. Resets `withings_sync_state` (`history_complete = FALSE, history_cursor = NULL`
     for `data_type = 'measurements'`) so connected users automatically
     backfill all historical position and segmental readings on their next sync.

Idempotent: every DDL uses IF NOT EXISTS and is safe to re-run.
"""

MIGRATION_VERSION = 268

LOCK_TIMEOUT = "SET LOCAL lock_timeout = '10s'"

NEW_MEASUREMENT_COLUMNS = (
    ("extracellular_water", "REAL"),
    ("intracellular_water", "REAL"),
    ("visceral_fat", "REAL"),
    ("basal_metabolic_rate", "REAL"),
    ("metabolic_age", "REAL"),
    ("device_model", "TEXT"),
    ("measure_positions", "TEXT"),
)


def migrate(conn) -> None:
    conn.execute(LOCK_TIMEOUT)

    for col, col_type in NEW_MEASUREMENT_COLUMNS:
        conn.execute(
            f"ALTER TABLE withings_measurements ADD COLUMN IF NOT EXISTS {col} {col_type}"
        )

    conn.execute("""
        CREATE TABLE IF NOT EXISTS withings_segmental_measurements (
            id BIGSERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            grpid BIGINT NOT NULL,
            date TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            position INTEGER NOT NULL,
            segment TEXT NOT NULL,
            fat_free_mass REAL,
            fat_mass REAL,
            muscle_mass REAL,
            fat_ratio REAL,
            device_model TEXT,
            raw_json TEXT,
            UNIQUE (user_id, grpid, position)
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_withings_seg_user_date "
        "ON withings_segmental_measurements (user_id, date DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_withings_seg_user_segment_date "
        "ON withings_segmental_measurements (user_id, segment, date DESC)"
    )

    # Trigger a one-time historical backfill of position + segmental data on
    # the next sync for any user whose measurements history was fetched before
    # meastypes 168/169/170/173/174/175/226/227 were requested.
    conn.execute("""
        UPDATE withings_sync_state
        SET history_complete = FALSE, history_cursor = NULL
        WHERE data_type = 'measurements'
          AND history_complete IS TRUE
    """)

    conn.commit()
    print(f"  created withings_segmental_measurements and added {len(NEW_MEASUREMENT_COLUMNS)} Body Scan columns")
    print(f"  Migration {MIGRATION_VERSION} complete")
