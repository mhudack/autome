"""
Migration 085: the narrative lead for life insights.

A list has no tense. It cannot say "this started in June and here is what
followed", which is the shape of nearly everything worth knowing about a
period of someone's life — so the best item in a generated set always turns
out to be narrative smuggled into a list entry.

The narrative doesn't replace the list. Citation checking is per-insight,
actions have to be objects to be dismissed and completed and to recur, and a
set of items can be diffed against the last run while two essays cannot. So
the story goes on top and the checkable, actionable items stay underneath.

One row per user, replaced wholesale each generation, same as the insights.
"""

# 84 is the live max; check schema_migrations, not the highest file here.
MIGRATION_VERSION = 85


def migrate(conn) -> None:
    print("  Creating life_narrative...")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS life_narrative (
            user_email TEXT PRIMARY KEY,
            content TEXT NOT NULL,
            generated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
