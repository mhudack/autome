"""
Migration 139: canonical biomarker rows.

The alias layer (m057, m090) gave every result a canonical_id but left the
row's name, category and unit as the lab wrote them, so list_biomarkers
still showed "Free T3" and "Free Triiodothyronine" as two analytes and
"Other" was a bucket of mapping failures. This keeps the lab's own name,
unit and value on the row (original_name, original_unit, original_value)
and rewrites biomarker_name, biomarker_category, unit and value to the
registry's canonical form; hs-CRP becomes its own analyte; the alias table
gains source_lab, notes and an optional unit conversion; and
unmapped_biomarkers is the view of names the registry does not cover.

Idempotent (a canonical row is not touched) and reversible
(`python3 -m pipeline.cli biomarkers-revert`).
"""

MIGRATION_VERSION = 139


def migrate(conn) -> None:
    for col, typ in (("original_name", "TEXT"), ("original_unit", "TEXT"), ("original_value", "REAL")):
        conn.execute(f"ALTER TABLE IF EXISTS blood_test_results ADD COLUMN IF NOT EXISTS {col} {typ}")
    for col, typ in (("source_lab", "TEXT"), ("notes", "TEXT"), ("unit_factor", "REAL"), ("unit_target", "TEXT")):
        conn.execute(f"ALTER TABLE IF EXISTS biomarker_aliases ADD COLUMN IF NOT EXISTS {col} {typ}")
    conn.execute("""
        CREATE OR REPLACE VIEW unmapped_biomarkers AS
        SELECT raw_name AS alias_name, seen_count, suggested_canonical_id, status
        FROM biomarker_review_queue WHERE status = 'pending'
    """)
    conn.commit()
    from backend.services.biomarker_registry import canonicalize_rows
    stats = canonicalize_rows(conn, log=print)
    print(f"  biomarker rows canonicalized: {stats}")
    print(f"  Migration {MIGRATION_VERSION} complete")
