"""
Migration 060: make manual workout timestamps absolute + travel-aware.

`manual_workouts.start_time` / `end_time` were bare TIMESTAMPs holding
wall-clock time with no offset. Whatever clock the writer happened to be
looking at got stored verbatim: `datetime.now()` on the server (TZ is
Europe/London, per fly.toml) for live sessions, and the browser's
<input type="datetime-local"> value for backdated ones.

That's ambiguous, and every reader had to guess a zone. The iOS HealthKit
bridge guessed UTC, so every workout landed in Apple Health an hour late
for the half of the year the UK is on BST. Durations spanning a DST
switch were off by an hour too.

Two changes:

  * TIMESTAMP → TIMESTAMPTZ, converting the stored wall-clock readings with
    `AT TIME ZONE 'Europe/London'`. That's the zone they were actually
    written in, and Postgres applies the right offset per row, so the
    GMT/BST split in the existing data is preserved rather than flattened.

  * A new `timezone` column records the IANA zone the session happened in.
    The instant alone can't answer "what time did I train?" once you
    travel — 07:00 in New York and 12:00 in London are the same instant,
    and only one of them is the answer. Existing rows are stamped
    Europe/London, which is where they were logged and how they have been
    read until now.
"""

# 60 was already recorded in schema_migrations (2026-07-26) by a migration
# that isn't in this repo, so a file numbered 60 gets silently skipped —
# the runner only checks the version, and never logs what it passed over.
MIGRATION_VERSION = 61

# The zone every pre-existing naive timestamp was implicitly written in.
LEGACY_TZ = "Europe/London"


def migrate(conn) -> None:
    print("  Adding manual_workouts.timezone")
    conn.execute("ALTER TABLE manual_workouts ADD COLUMN IF NOT EXISTS timezone TEXT")

    # Event timestamps carry the real conversion; the bookkeeping columns
    # come along so nothing in these tables is left ambiguous.
    targets = [
        ("manual_workouts", "start_time"),
        ("manual_workouts", "end_time"),
        ("manual_workouts", "created_at"),
        ("manual_workouts", "updated_at"),
        ("manual_sets", "completed_at"),
        ("manual_sets", "created_at"),
    ]
    for table, column in targets:
        current = conn.execute(
            """
            SELECT data_type FROM information_schema.columns
            WHERE table_name = %s AND column_name = %s
            """,
            (table, column),
        ).fetchone()
        if not current:
            print(f"  {table}.{column} missing — skipping")
            continue
        if current["data_type"] == "timestamp with time zone":
            print(f"  {table}.{column} already timestamptz — skipping")
            continue
        print(f"  {table}.{column} → timestamptz (reading it as {LEGACY_TZ})")
        # Inlined rather than bound: this is DDL, and Postgres doesn't accept
        # parameters in utility statements. LEGACY_TZ is a constant here.
        conn.execute(
            f"ALTER TABLE {table} ALTER COLUMN {column} TYPE TIMESTAMPTZ "
            f"USING {column} AT TIME ZONE '{LEGACY_TZ}'"
        )

    # CURRENT_TIMESTAMP is already timestamptz, so the defaults stay valid;
    # they only needed the down-cast that the old column type forced.
    print(f"  Stamping existing workouts as {LEGACY_TZ}")
    conn.execute(
        "UPDATE manual_workouts SET timezone = %s WHERE timezone IS NULL",
        (LEGACY_TZ,),
    )

    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
