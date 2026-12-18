"""
Migration 236: the text a lab printed for a result with no number (HUD-389).

blood_test_results kept only the numeric value, so a serology printed
"Reactive" or "Non Reactive" lost its words at upload: the doctor summary
listed a flagged one with a flag and no result. value_text keeps what the lab
printed, set at upload for a row whose value is NULL, from the parser's
value_text or the AI read's string value. A numeric row leaves it NULL, as
the comparator and original_value already say what was printed there.

Schema only, no backfill. The PDFs are not kept, and original_value is REAL,
so nothing stored before this holds the words; an existing text-only row stays
NULL and reads as a flag alone. Re-uploading a report sets it.

Nullable with no default, so the ALTER is a catalog change, not a rewrite.
HUD-389 claims m236.
"""

MIGRATION_VERSION = 236


def migrate(conn) -> None:
    conn.execute("ALTER TABLE IF EXISTS blood_test_results ADD COLUMN IF NOT EXISTS value_text TEXT")
    conn.commit()
