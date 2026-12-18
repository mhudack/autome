"""
Migration 162: a censored result's comparator, and whether a unit was
inferred (HUD-28).

* blood_test_results.value_comparator — '<', '<=', '>' or '>=' when the lab
  printed a limit rather than a number ("<5", ">90"), with the limit in
  `value`; NULL for a plain number. Without it "<5 mg/L" CRP is stored as 5,
  and PhenoAge reads an undetectable CRP as a moderately raised one.
* blood_test_results.unit_inferred — TRUE when the lab printed no unit and
  the unit the value was converted from was read off the row's reference
  range. original_unit then stays what the lab printed (NULL), so the
  inferred unit is not stored anywhere: canonicalize_rows must not recompute
  value from original_value for such a row (it doesn't). NULL for rows from
  before it was recorded and for rows whose unit was printed.

Schema only, cheap at startup. HUD-28 claimed m160–m164.
"""

MIGRATION_VERSION = 162


def migrate(conn) -> None:
    conn.execute("ALTER TABLE blood_test_results ADD COLUMN IF NOT EXISTS value_comparator TEXT")
    conn.execute("ALTER TABLE blood_test_results ADD COLUMN IF NOT EXISTS unit_inferred BOOLEAN")
    conn.execute("""
        DO $$ BEGIN
            ALTER TABLE blood_test_results
                ADD CONSTRAINT blood_test_results_value_comparator_check
                CHECK (value_comparator IS NULL OR value_comparator IN ('<', '<=', '>', '>='));
        EXCEPTION WHEN duplicate_object THEN NULL;
        END $$
    """)
    conn.commit()
