"""
Migration 158: PRS and PharmCAT coverage for genotyping arrays (HUD-29, spec §4.5).

A chip assays a few hundred thousand sites, so an array score rests on a
fraction of the score's sites, and an absent site there is "not assayed",
never homozygous reference. prs_scores gains:

* absent_as_homref — true for a whole genome (absent read as reference, as
  before), false for an array;
* n_called / n_not_assayed — score sites with the person's own usable call,
  and sites with no row on an array;
* site_coverage — n_called / n_used;
* weight_coverage — Σ|β| over called sites / Σ|β| over all sites;
* coverage_gate_passed — for an array, both coverages ≥ 80% (a percentile is
  published only then); NULL for a whole genome.

user_ancestry gains absent_as_homref and markers_not_assayed.

pharmcat_diplotypes gains assay ('wgs' | 'array'), positions_total and
positions_assayed — per gene, how many of PharmCAT's defining positions the
chip reports ("CYP2C19: 3 of 9 defining positions assayed", spec §4.9).

Schema only, cheap at startup. Number to be re-checked against the live max.
"""

MIGRATION_VERSION = 158


def migrate(conn) -> None:
    for col, typ in (("absent_as_homref", "BOOLEAN"), ("n_called", "INTEGER"),
                     ("n_not_assayed", "INTEGER"), ("site_coverage", "DOUBLE PRECISION"),
                     ("weight_coverage", "DOUBLE PRECISION"), ("coverage_gate_passed", "BOOLEAN")):
        conn.execute(f"ALTER TABLE prs_scores ADD COLUMN IF NOT EXISTS {col} {typ}")
    conn.execute("ALTER TABLE user_ancestry ADD COLUMN IF NOT EXISTS absent_as_homref BOOLEAN")
    conn.execute("ALTER TABLE user_ancestry ADD COLUMN IF NOT EXISTS markers_not_assayed INTEGER")
    conn.execute("ALTER TABLE IF EXISTS pharmcat_diplotypes ADD COLUMN IF NOT EXISTS assay TEXT")
    conn.execute("ALTER TABLE IF EXISTS pharmcat_diplotypes ADD COLUMN IF NOT EXISTS positions_total INTEGER")
    conn.execute("ALTER TABLE IF EXISTS pharmcat_diplotypes ADD COLUMN IF NOT EXISTS positions_assayed INTEGER")
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
