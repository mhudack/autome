"""
Migration 256: Unified async import jobs table (HUD-513 / HUD-514).

  import_jobs    Tracks every file import across all 7 domains (genome, array,
                 lab, food, workouts, imaging, depth) with structured stage
                 progress, cooperative cancellation, resumable stage
                 checkpoints, heartbeats, and 24-hour failed-archive retention
                 (raw SNP array files are always deleted immediately per D1).

Per person: carries `user_id`, registered in `_SQL_OWNED_TABLES`, protected by
`app_rls` (`hh_app_own_rows` + `account.delete` + `sweep.import_worker`), and
exported/erased with the account (`account_data.BY_USER_ID` + `FILE_COLUMNS`
for referenced file cleanup on erasure).
"""

MIGRATION_VERSION = 256


def _is_sqlite(conn) -> bool:
    mod = type(conn).__module__
    if "sqlite3" in mod:
        return True
    raw = getattr(conn, "_conn", None)
    return raw is not None and "sqlite3" in type(raw).__module__


def migrate(conn) -> None:
    sqlite = _is_sqlite(conn)
    if not sqlite:
        conn.execute("SET LOCAL lock_timeout = '10s'")
    bool_false = "0" if sqlite else "FALSE"
    conn.execute(f"""
        CREATE TABLE IF NOT EXISTS import_jobs (
            id                   TEXT PRIMARY KEY,
            user_id              INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            domain               TEXT NOT NULL,
            job_type             TEXT NOT NULL,
            status               TEXT NOT NULL DEFAULT 'queued',
            filename             TEXT NOT NULL,
            file_path            TEXT,
            file_sha256          TEXT,
            secondary_filename   TEXT,
            secondary_file_path  TEXT,
            options_json         TEXT NOT NULL DEFAULT '{{}}',
            stages_json          TEXT NOT NULL DEFAULT '[]',
            current_stage        TEXT,
            progress_current     INTEGER NOT NULL DEFAULT 0,
            progress_total       INTEGER NOT NULL DEFAULT 0,
            status_line          TEXT,
            error_code           TEXT,
            data_ready_at        TEXT,
            result_summary_json  TEXT,
            checkpoint_json      TEXT NOT NULL DEFAULT '{{}}',
            cancel_requested     BOOLEAN NOT NULL DEFAULT {bool_false},
            heartbeat_at         TEXT,
            retain_until         TEXT,
            created_at           TEXT NOT NULL,
            started_at           TEXT,
            completed_at         TEXT,
            updated_at           TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_import_jobs_user_created
            ON import_jobs (user_id, created_at DESC)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_import_jobs_status_created
            ON import_jobs (status, created_at ASC)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_import_jobs_retain
            ON import_jobs (retain_until)
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
