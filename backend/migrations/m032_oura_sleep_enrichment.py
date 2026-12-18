"""
Migration 032: Oura sleep enrichment.

Two fixes for oura_sleep_sessions:

1. Backfill `sleep_efficiency`. The pipeline mapping read the API field
   `sleep_efficiency`, but the Oura v2 /sleep endpoint emits the field as
   `efficiency`. Every existing row has NULL for this column even though the
   value is sitting in `raw_json`.

2. Add and backfill `time_in_bed` (seconds). Oura returns this separately
   from `total_sleep_duration` and it isn't accurately derivable from
   bedtime_start/bedtime_end due to timezone normalization.

Also adds composite (user_email, day) indexes on the Oura daily tables so
multi-year range queries don't fall back to the (day) index alone.
"""

MIGRATION_VERSION = 32


def migrate(conn) -> None:
    print("  Adding time_in_bed to oura_sleep_sessions")
    conn.execute("""
        ALTER TABLE oura_sleep_sessions
        ADD COLUMN IF NOT EXISTS time_in_bed INTEGER
    """)

    print("  Backfilling sleep_efficiency and time_in_bed from raw_json")
    # Cast TEXT raw_json to JSONB and extract; NULLIF guards against empty
    # strings, the outer ::int handles the cast. Missing keys yield NULL via
    # ->>, so we don't need an existence check (and can't use jsonb ?
    # because the ConnectionWrapper rewrites ? to %s for placeholder
    # compatibility).
    conn.execute("""
        UPDATE oura_sleep_sessions
        SET sleep_efficiency = NULLIF(raw_json::jsonb ->> 'efficiency', '')::int
        WHERE sleep_efficiency IS NULL
          AND raw_json IS NOT NULL
    """)
    conn.execute("""
        UPDATE oura_sleep_sessions
        SET time_in_bed = NULLIF(raw_json::jsonb ->> 'time_in_bed', '')::int
        WHERE time_in_bed IS NULL
          AND raw_json IS NOT NULL
    """)

    print("  Adding composite (user_email, day) indexes on Oura tables")
    for table in (
        "oura_daily_sleep",
        "oura_daily_activity",
        "oura_daily_readiness",
        "oura_daily_stress",
        "oura_sleep_sessions",
    ):
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_{table}_user_day "
            f"ON {table} (user_email, day)"
        )

    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
