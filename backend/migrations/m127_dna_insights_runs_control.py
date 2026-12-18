"""
Migration 127: run control for DNA insights, and a flag for orphaned actions.

The DNA insights run had none of what the life insights run got in m120: no
way to cancel it, no heartbeat for a healer to read, and a start that read the
status and then wrote it. A restart mid-run left the row saying 'generating'
forever, every later genome import logged "already running", and the page
kept serving the previous genome's insights.

  * cancel_requested — its own column, for the same reason as m120: progress
    is written to the row every few seconds with status = 'generating', so a
    cancel encoded in `status` is clobbered by the next step.
  * heartbeat_at — bumped every chunk and every minute during a channel
    wait. `heal_stale_run` marks a run failed when this is older than
    fifteen minutes; `updated_at` could not serve, because a single chunk
    can legitimately wait five minutes on the channel and retry.

And on health_actions:

  * orphaned_at — set after a run for an open, insight-derived action whose
    insight_title no longer matches any live insight. Flagged, never
    auto-dismissed: an action whose insight was reworded is still the
    person's to keep or drop. Cleared if a later run brings the title back.

Cheap at startup: three ADD COLUMN IF NOT EXISTS on tables with a handful
of rows, no backfill.
"""

MIGRATION_VERSION = 127


def migrate(conn) -> None:
    conn.execute("""
        ALTER TABLE dna_insights_runs
        ADD COLUMN IF NOT EXISTS cancel_requested BOOLEAN NOT NULL DEFAULT FALSE
    """)
    conn.execute("""
        ALTER TABLE dna_insights_runs
        ADD COLUMN IF NOT EXISTS heartbeat_at TIMESTAMP
    """)
    conn.execute("""
        ALTER TABLE health_actions
        ADD COLUMN IF NOT EXISTS orphaned_at TIMESTAMP
    """)
    conn.commit()

    # The atomic start is an upsert ON CONFLICT (user_id); it needs a unique
    # index on that column. m101 made one as the twin of the old user_email
    # primary key. Make sure, without failing startup if the table somehow
    # holds a duplicate.
    try:
        conn.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_dna_insights_runs_user_id
            ON dna_insights_runs (user_id)
        """)
        conn.commit()
    except Exception as e:
        conn.rollback()
        print(f"  unique index on dna_insights_runs.user_id not created: {e}")

    for table, column in (("dna_insights_runs", "cancel_requested"),
                          ("dna_insights_runs", "heartbeat_at"),
                          ("health_actions", "orphaned_at")):
        row = conn.execute("""
            SELECT column_name FROM information_schema.columns
            WHERE table_name = ? AND column_name = ?
        """, (table, column)).fetchone()
        if not row:
            raise RuntimeError(f"{table}.{column} was not added")

    print("  dna_insights_runs.cancel_requested, heartbeat_at; health_actions.orphaned_at ready")
    print(f"  Migration {MIGRATION_VERSION} complete")
