"""
Migration 247: supplement kind, active ingredients, and target biomarkers.

Adds three columns to `supplement_definitions`:

  kind               TEXT NOT NULL DEFAULT 'supplement'
                     'supplement' | 'prescription' | 'otc' (validated in
                     services/supplement_stack.py). Lets prescriptions share
                     the dosage timeline, lab overlays, and CPIC checks while
                     staying distinguishable from dietary supplements in the UI
                     and the 1-page Doctor Summary.
  active_ingredients TEXT
                     Optional JSON array of {name, amount, unit} extracted from
                     a bottle / Supplement Facts label scan or entered by the
                     user, used to detect overlapping nutrients across the stack.
  target_biomarkers  TEXT
                     Optional JSON array of biomarker display names pinned by
                     the user for before/after lab impact tracking on top of
                     automatic supplement-to-biomarker matching.

`supplement_definitions` is already row-level-security policed (`hh_app_own_rows`,
`_SQL_OWNED_TABLES`), so additive columns need no new policy.
"""

MIGRATION_VERSION = 247

COLUMNS = (
    ("kind", "TEXT NOT NULL DEFAULT 'supplement'"),
    ("active_ingredients", "TEXT"),
    ("target_biomarkers", "TEXT"),
)


def migrate(conn) -> None:
    conn.execute("SET LOCAL lock_timeout = '10s'")
    for name, col_def in COLUMNS:
        conn.execute(
            f"ALTER TABLE supplement_definitions ADD COLUMN IF NOT EXISTS {name} {col_def}"
        )
    conn.commit()
