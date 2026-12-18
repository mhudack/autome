"""
Migration 161: rows stored as printed, and where a report's date came from
(HUD-28).

* blood_test_results.unresolved — NULL for a row resolved to a canonical
  analyte; otherwise the reason it was stored exactly as printed, with no
  canonical id and no unit conversion: 'unit missing' (an analyte commonly
  reported in more than one unit, printed with none) or 'unit not recognized'
  (a unit the registry can't convert for that analyte). Such a row must never
  be re-resolved by name, converted or merged into a canonical series: every
  read path that maps names to analytes skips it (see
  backend/services/test_unresolved_read_paths.py).
* blood_test_reports.date_source — 'report' when the date is the one
  printed on the report, 'upload' when no usable date was read and the
  upload date stands in. NULL for reports from before it was recorded, so
  the label survives a reload instead of living only in the upload response.

Schema only, cheap at startup. HUD-28 claimed m160–m164; m160 (the parser
column) is on the same branch and also not yet deployed.
"""

MIGRATION_VERSION = 161


def migrate(conn) -> None:
    conn.execute("ALTER TABLE blood_test_results ADD COLUMN IF NOT EXISTS unresolved TEXT")
    conn.execute("ALTER TABLE blood_test_reports ADD COLUMN IF NOT EXISTS date_source TEXT")
    conn.execute("""
        DO $$ BEGIN
            ALTER TABLE blood_test_reports
                ADD CONSTRAINT blood_test_reports_date_source_check
                CHECK (date_source IS NULL OR date_source IN ('report', 'upload'));
        EXCEPTION WHEN duplicate_object THEN NULL;
        END $$
    """)
    conn.commit()
