"""
Migration 172: a failed import is a code and a fixed sentence (HUD-78 Phase 0b).

* upload_jobs.error_code — a stable identifier for why a job failed
  (`malformed_input`, `busy`, `interrupted`, …; the table is GENOME_ERRORS in
  routers/upload.py). Clients branch on it; NULL while a job runs, after it
  succeeds, and on failures recorded before this column.
* upload_jobs.status_line — the fixed sentence a failed job shows, written
  with error_code. Never exception text, file content, a path, a hash or an
  id. The API's `status_line` falls back to error_message (the loaders'
  progress line) while a job runs, so this column is written only at a
  failure and cleared on retry.

error_message keeps carrying the same sentence: older iOS builds read it.

* lab_upload_failures — one row per lab-report upload that was refused, so
  the Add data history can list it: the person, the refusal code (a
  BLOOD_TEST_ERRORS key), the file's SHA-256 when the bytes were read (so a
  retried file reads as one entry), and when. No filename (lab PDFs are
  often named after the patient), no text from the file, no values. Carries
  user_id, so it sits behind the per-person SQL reader policy
  (`_SQL_OWNED_TABLES`). Rows older than 90 days are deleted on the next
  insert for that person.

Schema only. HUD-78 claimed m171–m172.
"""

MIGRATION_VERSION = 172


def migrate(conn) -> None:
    conn.execute("ALTER TABLE IF EXISTS upload_jobs ADD COLUMN IF NOT EXISTS error_code TEXT")
    conn.execute("ALTER TABLE IF EXISTS upload_jobs ADD COLUMN IF NOT EXISTS status_line TEXT")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS lab_upload_failures (
            id SERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            error_code TEXT NOT NULL,
            file_sha256 TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_lab_upload_failures_user "
                 "ON lab_upload_failures (user_id, created_at DESC)")
    conn.commit()
