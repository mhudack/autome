"""
Migration 046: Linear-style task status.

Tasks gain a `status` of backlog | todo | in_progress | done | canceled.
`completed_at` is kept in sync (set for done/canceled, NULL otherwise) so
the existing date-view filters and ordering — which key off
`completed_at IS NULL` — keep working unchanged.

Backfill: anything already completed becomes 'done'; everything else
defaults to 'todo'.
"""

MIGRATION_VERSION = 46


def migrate(conn) -> None:
    print("  Adding tasks.status")
    conn.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'todo'")

    print("  Backfilling status from completion state")
    conn.execute(
        "UPDATE tasks SET status = 'done' WHERE completed_at IS NOT NULL AND status = 'todo'"
    )

    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
