"""
Migration 224: the comparator a reference range was printed with (HUD-134).

* blood_test_results.range_comparator — '<', '<=', '>' or '>=' when the lab
  printed a one-sided range ("<3", "<= 3"), NULL for a two-sided range, one
  the lab printed without a comparator, and every row from before this. The
  bound itself stays in reference_low / reference_high. Display provenance
  only: without it "<3" and "<=3" looked the same on the trend chart. It
  doesn't change flagging (a value on the bound is not flagged either way).

Schema only, cheap at startup. HUD-134 claimed m224.
"""

MIGRATION_VERSION = 224


def migrate(conn) -> None:
    conn.execute("ALTER TABLE blood_test_results ADD COLUMN IF NOT EXISTS range_comparator TEXT")
    conn.execute("""
        DO $$ BEGIN
            ALTER TABLE blood_test_results
                ADD CONSTRAINT blood_test_results_range_comparator_check
                CHECK (range_comparator IS NULL OR range_comparator IN ('<', '<=', '>', '>='));
        EXCEPTION WHEN duplicate_object THEN NULL;
        END $$
    """)
    conn.commit()
