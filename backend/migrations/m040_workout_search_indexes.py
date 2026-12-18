"""
Migration 040: trigram GIN indexes for wiki autocomplete on workouts
and exercises, plus per-user date indexes for the empty-query case.

The [[workout:…]] and [[exercise:…]] popovers union across the
workout sources (strong / manual / oura) and the two set tables
(strong_sets / manual_sets) on every keystroke with ILIKE %X%
filters. Without trigram indexes those degrade to sequential scans
once a user has a few hundred workouts or a few thousand sets.

Adds:
- gin (gin_trgm_ops) on strong_workouts.name, manual_workouts.name,
  oura_workouts.label, oura_workouts.activity
- gin (gin_trgm_ops) on strong_sets.exercise_name, manual_sets.exercise_name
- btree (user_email, date DESC) for empty-query recency sort on each
  workout source (oura uses `day`, manual uses start_time)

pg_trgm was enabled by m006; the CREATE EXTENSION is idempotent so
re-running is safe.
"""

MIGRATION_VERSION = 40


def migrate(conn) -> None:
    print("  Ensuring pg_trgm is available")
    conn.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")

    print("  Adding trigram GIN indexes on workout/exercise names")
    for idx, table, column in [
        ("idx_strong_workouts_name_trgm",   "strong_workouts",  "name"),
        ("idx_manual_workouts_name_trgm",   "manual_workouts",  "name"),
        ("idx_oura_workouts_label_trgm",    "oura_workouts",    "label"),
        ("idx_oura_workouts_activity_trgm", "oura_workouts",    "activity"),
        ("idx_strong_sets_exercise_trgm",   "strong_sets",      "exercise_name"),
        ("idx_manual_sets_exercise_trgm",   "manual_sets",      "exercise_name"),
    ]:
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS {idx} "
            f"ON {table} USING gin ({column} gin_trgm_ops)"
        )

    print("  Adding per-user recency indexes for empty-query suggest")
    # Each workout source has a slightly different date column. These
    # support `WHERE user_email=? ORDER BY date DESC LIMIT N` — the
    # path the popover takes when the user opens the popover with no
    # text typed yet.
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_strong_workouts_user_date "
        "ON strong_workouts (user_email, date DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_manual_workouts_user_start "
        "ON manual_workouts (user_email, start_time DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_oura_workouts_user_day "
        "ON oura_workouts (user_email, day DESC)"
    )

    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
