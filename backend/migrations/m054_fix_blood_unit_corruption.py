"""
Migration 054: fix blood-test rows where a reference-range number leaked into
the `unit` column (#67).

The parser mis-captured a range bound (e.g. RDW unit "11.5", Haematocrit unit
"0.37") instead of the real unit. Correct any numeric-only unit to the
biomarker's canonical unit where known, else NULL — never guess a wrong unit.
The parser itself was fixed (pipeline/blood_test_parser.clean_unit) so this
can't recur.
"""

MIGRATION_VERSION = 54


def migrate(conn) -> None:
    print("  Correcting numeric-only blood-test units")
    conn.execute(
        """
        UPDATE blood_test_results
        SET unit = CASE biomarker_name
            WHEN 'RDW' THEN chr(37)
            -- chr(37) = '%'; a literal % is escaped to %% by ConnectionWrapper
            WHEN 'Haematocrit' THEN 'L/L'
            WHEN 'MCV' THEN 'fL'
            WHEN 'MCH' THEN 'pg'
            WHEN 'MCHC' THEN 'g/L'
            WHEN 'Albumin' THEN 'g/L'
            WHEN 'Creatinine' THEN 'umol/L'
            WHEN 'ALP' THEN 'U/L'
            WHEN 'ALT' THEN 'U/L'
            WHEN 'hs-CRP' THEN 'mg/L'
            WHEN 'CRP' THEN 'mg/L'
            WHEN 'Glucose (Random)' THEN 'mmol/L'
            WHEN 'White Cell Count' THEN 'x10^9/L'
            WHEN 'Haemoglobin' THEN 'g/L'
            ELSE NULL
        END
        WHERE unit ~ '^[-0-9.,<> ]+$'
        """
    )
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
