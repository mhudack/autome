"""
Migration 222: questionnaire drafts (HUD-303).

A PHQ-9, GAD-7, ASRM or SHAPS used to hold its answers only in the browser
until Submit, so a reload, a second device or a skipped item left nothing on
the server to recover. Each answer now saves as it is chosen.

  questionnaire_drafts   one row per person and questionnaire; `answers` is a
                         JSON object of question index (0-based, as text) to
                         the chosen value. Merged one answer at a time, so a
                         stale tab can't overwrite newer answers it never saw.
                         Deleted when the questionnaire is submitted.
"""

MIGRATION_VERSION = 222


def migrate(conn) -> None:
    conn.execute("SET LOCAL lock_timeout = '10s'")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS questionnaire_drafts (
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            kind TEXT NOT NULL CHECK (kind IN ('phq9', 'gad7', 'asrm', 'shaps')),
            answers JSONB NOT NULL DEFAULT '{}'::jsonb,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (user_id, kind)
        )
    """)
