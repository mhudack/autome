"""
Migration 050: Caffeine tracking for food logging.

Adds a `caffeine` column (milligrams, per single serving — multiplied by
`servings` like the other nutrients) to both the `foods` catalog and the
`food_log` entries. Lets coffee/tea (and any caffeinated item) carry their
caffeine content so it can be reported with timestamps from food_log.created_at.
"""

MIGRATION_VERSION = 50


def migrate(conn) -> None:
    print("  Adding caffeine column to foods + food_log")
    conn.execute("ALTER TABLE foods ADD COLUMN IF NOT EXISTS caffeine REAL")
    conn.execute("ALTER TABLE food_log ADD COLUMN IF NOT EXISTS caffeine REAL")
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
