"""
Migration 163: how many results on a report were not read (HUD-28).

blood_test_reports.unread_count — result lines the report printed that were
not stored: lines the rule parser couldn't read, or AI-read rows that failed
validation. NULL for reports from before it was recorded, 0 when everything
was read. The upload response says it once; stored, the report keeps saying
it, so a result missing from the report reads as "not read", not "not
tested" (longevity physician, HUD-28 final review).

Schema only. HUD-28 claimed m160–m164.
"""

MIGRATION_VERSION = 163


def migrate(conn) -> None:
    conn.execute("ALTER TABLE blood_test_reports ADD COLUMN IF NOT EXISTS unread_count INTEGER")
    conn.commit()
