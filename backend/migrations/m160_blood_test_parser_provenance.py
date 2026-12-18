"""
Migration 160: which parser read a blood test report (HUD-28).

* blood_test_reports.parser — 'rules' when the rule-based PDF parser's rows
  were stored, 'ai' when the person's own Claude read the rendered pages.
  Reports uploaded before this stay NULL: nothing recorded which parser ran,
  and guessing from the lab name would put a label on a record that may be
  wrong.

Per-row provenance is not needed: a report's rows all come from one parser
(the handler keeps whichever read more rows, never a mix).

Schema only, cheap at startup.
"""

MIGRATION_VERSION = 160


def migrate(conn) -> None:
    conn.execute("ALTER TABLE blood_test_reports ADD COLUMN IF NOT EXISTS parser TEXT")
    conn.execute("""
        DO $$ BEGIN
            ALTER TABLE blood_test_reports
                ADD CONSTRAINT blood_test_reports_parser_check
                CHECK (parser IS NULL OR parser IN ('rules', 'ai'));
        EXCEPTION WHEN duplicate_object THEN NULL;
        END $$
    """)
    conn.commit()
