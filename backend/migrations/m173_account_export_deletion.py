"""
Migration 173: export and deletion jobs (HUD-34).

* account_exports — one row per requested export: who, its state, where the
  archive sits while it waits to be downloaded, and when it expires. The
  archive is deleted once it has been downloaded or once it expires,
  whichever comes first; the row is deleted with the account.
* account_deletions — one row per account deletion. While the job runs,
  `context` holds what it needs to finish after the `users` row is gone
  (the addresses to forget and the file paths to remove), so a restart
  part-way through can resume. On completion `context` is cleared, and
  what stays is the user id, the timestamps and the per-step outcome
  counts: the record that the deletion happened, with nothing about the
  person in it.

Both tables are on the SQL tool's deny list: they are job bookkeeping, not
data a person asks questions of.
"""

MIGRATION_VERSION = 173


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS account_exports (
            id            TEXT PRIMARY KEY,
            user_id       INTEGER NOT NULL,
            status        TEXT NOT NULL DEFAULT 'pending'
                          CHECK (status IN ('pending', 'running', 'ready', 'downloaded',
                                            'expired', 'failed')),
            path          TEXT,
            size_bytes    BIGINT,
            error         TEXT,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            finished_at   TIMESTAMPTZ,
            expires_at    TIMESTAMPTZ,
            downloaded_at TIMESTAMPTZ
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_account_exports_user "
                 "ON account_exports (user_id, created_at DESC)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS account_deletions (
            id            SERIAL PRIMARY KEY,
            user_id       INTEGER NOT NULL,
            status        TEXT NOT NULL DEFAULT 'pending'
                          CHECK (status IN ('pending', 'running', 'done', 'failed')),
            context       JSONB,
            steps         JSONB NOT NULL DEFAULT '{}'::jsonb,
            error         TEXT,
            requested_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            started_at    TIMESTAMPTZ,
            completed_at  TIMESTAMPTZ
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_account_deletions_open "
                 "ON account_deletions (status) WHERE status IN ('pending', 'running')")
    conn.commit()
