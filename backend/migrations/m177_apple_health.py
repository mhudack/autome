"""
Migration 177: Apple Health readings — steps, active energy, heart rate, HRV,
resting heart rate, sleep, VO2 max and body mass (HUD-25).

* apple_health_samples — resting HR, HRV (SDNN), VO2 max, body mass: one row
  per HealthKit sample, keyed (user_id, hk_uuid), with the writing app's
  bundle id and name and the device. `day` is the local day the phone was in.
* apple_health_daily_totals — steps and active energy per local day, summed
  by HealthKit on the phone (it merges iPhone + Watch overlap; a server-side
  sum of samples would not). `sources` is the per-app breakdown.
* apple_health_heart_rate_hourly — min/avg/max bpm per hour, not every sample.
* apple_health_sleep_segments — every sleep-stage sample, keyed on hk_uuid.
* apple_health_sleep_sessions — derived from the segments per source by
  backend/services/apple_health.py; `is_primary` marks the one session per
  night Apple Health's own figure uses.
* apple_health_sync_state — when each data type last arrived.

All carry user_id and sit behind the per-person SQL reader policy
(`_SQL_OWNED_TABLES`). Which source a summary shows when Oura or Withings
also measured the same thing is documented in services/apple_health.py.
"""

MIGRATION_VERSION = 177


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS apple_health_samples (
            id BIGSERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            hk_uuid TEXT NOT NULL,
            metric TEXT NOT NULL CHECK (metric IN
                ('resting_heart_rate', 'hrv_sdnn', 'vo2_max', 'body_mass')),
            start_at TIMESTAMPTZ NOT NULL,
            end_at TIMESTAMPTZ NOT NULL,
            day DATE NOT NULL,
            timezone TEXT,
            value DOUBLE PRECISION NOT NULL,
            unit TEXT NOT NULL,
            source_bundle_id TEXT,
            source_name TEXT,
            device_name TEXT,
            device_model TEXT,
            -- VO2 max only: HealthKit's test type. Apple Watch writes a
            -- prediction, not a measured test.
            test_type TEXT CHECK (test_type IN
                ('max_exercise', 'predicted_submax', 'predicted_non_exercise')),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (user_id, hk_uuid)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_apple_health_samples_day "
                 "ON apple_health_samples (user_id, metric, day)")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS apple_health_daily_totals (
            user_id INTEGER NOT NULL,
            metric TEXT NOT NULL CHECK (metric IN ('steps', 'active_energy')),
            day DATE NOT NULL,
            value DOUBLE PRECISION NOT NULL,
            unit TEXT NOT NULL,
            timezone TEXT,
            sources JSONB NOT NULL DEFAULT '[]'::jsonb,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (user_id, metric, day)
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS apple_health_heart_rate_hourly (
            user_id INTEGER NOT NULL,
            hour_start TIMESTAMPTZ NOT NULL,
            day DATE NOT NULL,
            timezone TEXT,
            bpm_min REAL,
            bpm_avg REAL,
            bpm_max REAL,
            sources JSONB NOT NULL DEFAULT '[]'::jsonb,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (user_id, hour_start)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_apple_health_hr_day "
                 "ON apple_health_heart_rate_hourly (user_id, day)")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS apple_health_sleep_segments (
            id BIGSERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            hk_uuid TEXT NOT NULL,
            stage TEXT NOT NULL CHECK (stage IN ('in_bed', 'asleep_unspecified', 'awake',
                'asleep_core', 'asleep_deep', 'asleep_rem')),
            start_at TIMESTAMPTZ NOT NULL,
            end_at TIMESTAMPTZ NOT NULL,
            timezone TEXT,
            source_bundle_id TEXT,
            source_name TEXT,
            device_name TEXT,
            device_model TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (user_id, hk_uuid)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_apple_health_sleep_segments_time "
                 "ON apple_health_sleep_segments (user_id, start_at)")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS apple_health_sleep_sessions (
            id BIGSERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            day DATE NOT NULL,
            source_bundle_id TEXT NOT NULL DEFAULT '',
            source_name TEXT,
            device_name TEXT,
            start_at TIMESTAMPTZ NOT NULL,
            end_at TIMESTAMPTZ NOT NULL,
            in_bed_seconds INTEGER,
            asleep_seconds INTEGER NOT NULL DEFAULT 0,
            awake_seconds INTEGER,
            core_seconds INTEGER,
            deep_seconds INTEGER,
            rem_seconds INTEGER,
            unspecified_seconds INTEGER,
            has_stages BOOLEAN NOT NULL DEFAULT FALSE,
            segment_count INTEGER,
            is_primary BOOLEAN NOT NULL DEFAULT FALSE,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (user_id, source_bundle_id, start_at)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_apple_health_sleep_sessions_day "
                 "ON apple_health_sleep_sessions (user_id, day)")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS apple_health_sync_state (
            user_id INTEGER NOT NULL,
            data_type TEXT NOT NULL CHECK (data_type IN ('samples', 'daily_totals', 'heart_rate', 'sleep')),
            last_upload_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            last_sample_at TIMESTAMPTZ,
            rows_received BIGINT NOT NULL DEFAULT 0,
            PRIMARY KEY (user_id, data_type)
        )
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
