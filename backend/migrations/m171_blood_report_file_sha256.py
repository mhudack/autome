"""
Migration 171: a lab report remembers the file it came from (HUD-78 Phase 0a).

blood_test_reports.file_sha256 — the SHA-256 of the uploaded PDF, so the same
file uploaded again is answered "already imported" before any parser or AI
read sees it. NULL for reports from before it was recorded; those are still
caught by the (person, lab, collection date) match, which needs no column.

blood_test_reports.marker_fingerprint — JSONB, [[marker, value, comparator,
text], ...] as read at import: what the (lab, collection date) match compares
a new report against, because the stored rows keep no result text. NULL for
older reports, which are compared on their rows instead. Dedup only; never
sent to a client.

The index serves both lookups the upload makes, always scoped to the person:
(user_id, file_sha256) and (user_id, test_date). Not UNIQUE: legacy rows are
NULL, and a race is already prevented by one upload in flight per person.

Schema only. HUD-78 claimed m171–m172.
"""

MIGRATION_VERSION = 171


def migrate(conn) -> None:
    conn.execute("ALTER TABLE blood_test_reports ADD COLUMN IF NOT EXISTS file_sha256 TEXT")
    conn.execute("ALTER TABLE blood_test_reports ADD COLUMN IF NOT EXISTS marker_fingerprint JSONB")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_blood_test_reports_user_sha "
                 "ON blood_test_reports (user_id, file_sha256)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_blood_test_reports_user_date "
                 "ON blood_test_reports (user_id, test_date)")
    conn.commit()
