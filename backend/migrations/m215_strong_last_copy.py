"""Create unique indexes where imports have no unresolved duplicates.

Ambiguous copies require explicit review. Never select records by fixed IDs.
"""

from backend.migrations.m213_dedupe_strong_workouts import (
    LOCK_TIMEOUT, MANUAL_INDEX, STRONG_INDEX,
)

MIGRATION_VERSION = 215


def migrate(conn) -> None:
    conn.execute(LOCK_TIMEOUT)
    dup_manual = conn.execute(
        "SELECT 1 FROM manual_workouts WHERE source = 'strong' GROUP BY user_id, start_time, name "
        "HAVING count(*) > 1 LIMIT 1").fetchone()
    dup_strong = conn.execute(
        "SELECT 1 FROM strong_workouts GROUP BY user_id, date, COALESCE(start_time, ''), COALESCE(name, '') "
        "HAVING count(*) > 1 LIMIT 1").fetchone()
    if dup_strong or dup_manual:
        print("  copies remain; their unique index is skipped")
    if not dup_strong:
        conn.execute(
            f"CREATE UNIQUE INDEX IF NOT EXISTS {STRONG_INDEX} ON strong_workouts "
            "(user_id, date, COALESCE(start_time, ''), COALESCE(name, ''))")
    if not dup_manual:
        conn.execute(
            f"CREATE UNIQUE INDEX IF NOT EXISTS {MANUAL_INDEX} ON manual_workouts "
            "(user_id, start_time, name) WHERE source = 'strong'")
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
