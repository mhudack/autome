"""
Migration 120: a way to ask a run to stop.

There was none. A generation is a daemon thread inside uvicorn with no
cancellation path, so stopping one on 2026-09-01 meant restarting the uvicorn
worker over SSH to kill the thread and then writing the run's status by hand —
and in that order, because a thread killed after the status was written would
have finished its step and overwritten it.

A boolean rather than a `status = 'cancelling'`: progress is written to that
same row every few seconds with `status = 'generating'`, so a cancel encoded in
`status` gets clobbered by the next step's update. A separate column cannot be
overwritten by a progress write, which is the whole reason it is separate.

The run clears the flag when it starts, so a cancel that arrives after a run
has already ended cannot silently kill the next one.
"""

MIGRATION_VERSION = 120


def migrate(conn) -> None:
    conn.execute("""
        ALTER TABLE life_insights_runs
        ADD COLUMN IF NOT EXISTS cancel_requested BOOLEAN NOT NULL DEFAULT FALSE
    """)
    conn.commit()

    row = conn.execute("""
        SELECT column_name FROM information_schema.columns
        WHERE table_name = 'life_insights_runs' AND column_name = 'cancel_requested'
    """).fetchone()
    if not row:
        raise RuntimeError("cancel_requested was not added")

    print("  life_insights_runs.cancel_requested ready")
    print(f"  Migration {MIGRATION_VERSION} complete")
