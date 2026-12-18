"""
Migration 113: remember what was deleted, so Apple Health can be told.

Exporting the food log to HealthKit is a push, and a push has no way to
express an absence. The device is handed the entries that exist; an entry that
has stopped existing simply is not in the payload, which is indistinguishable
from one that fell outside the window. So a meal deleted in FullDNA stayed in
Health forever, and the day's totals there stayed wrong.

`food_log` is a hard delete — the row is gone and there is nothing left to
carry a flag — so the deletion needs recording somewhere that outlives it.
Hence a tombstone: the id that was removed, and when.

The id is what matters, because `export_id` is `food-{id}` and that is the
handle the phone stored in each HealthKit sample's metadata. A tombstone is
therefore enough to find and remove exactly what was written, and nothing
else.

Kept indefinitely rather than pruned. They are two integers and a timestamp,
a phone that has been offline for a month still needs to hear about them, and
a tombstone swept away early is a sample left in Health with nothing left to
say it should go.

Soft-deleting `food_log` instead would have been the other option, and worse:
every query in the app would need `AND deleted_at IS NULL`, and the one that
forgot would silently resurrect a meal in someone's calorie total.
"""

MIGRATION_VERSION = 113


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS food_log_deletions (
            id          SERIAL PRIMARY KEY,
            user_id     INTEGER NOT NULL,
            food_log_id INTEGER NOT NULL,
            deleted_at  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    # One tombstone per row. Postgres reuses no ids here (SERIAL only climbs),
    # so an id cannot be deleted twice and a repeat is a bug worth absorbing
    # rather than duplicating.
    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_food_log_deletions_identity
        ON food_log_deletions (user_id, food_log_id)
    """)
    # The export asks "what has been deleted since?", which is this index.
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_food_log_deletions_when
        ON food_log_deletions (user_id, deleted_at)
    """)
    conn.commit()
    n = conn.execute("SELECT COUNT(*) AS n FROM food_log_deletions").fetchone()["n"]
    print(f"  food_log_deletions ready ({n} rows)")
    print(f"  Migration {MIGRATION_VERSION} complete")
