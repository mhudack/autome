"""
Migration 090: one history per analyte, not one per spelling.

Re-seed aliases and backfill canonical IDs so alternate lab spellings
share a history. Preserve the distinction between absolute lymphocyte
counts and percentages.
"""

from ..services import biomarker_registry as breg

# 89 is the live max; check schema_migrations, not the highest file here.
MIGRATION_VERSION = 90


def migrate(conn) -> None:
    print("  Seeding the expanded registry...")
    breg.seed(conn)
    print(f"    {len(breg.REGISTRY)} analytes, {len(breg.SEED_ALIASES)} aliases")

    # An absolute count is not a percentage. Fix before the backfill so the
    # corrected alias is what the rows resolve against.
    conn.execute(
        "DELETE FROM biomarker_aliases WHERE lower(raw_name) = 'lymphocytes' "
        "AND canonical_id = 'lymphocyte_percent'"
    )
    conn.execute(
        "UPDATE blood_test_results SET canonical_id = 'lymphocytes_absolute' "
        "WHERE lower(biomarker_name) = 'lymphocytes' AND canonical_id = 'lymphocyte_percent'"
    )

    rows = conn.execute(
        "SELECT DISTINCT biomarker_name FROM blood_test_results "
        "WHERE biomarker_name IS NOT NULL"
    ).fetchall()

    resolved = unresolved = 0
    for r in rows:
        name = r["biomarker_name"]
        # count=False: a backfill re-run must not inflate the review queue.
        cid, _ = breg.resolve(conn, name, count=False)
        if cid:
            conn.execute(
                "UPDATE blood_test_results SET canonical_id = %s "
                "WHERE lower(biomarker_name) = lower(%s)",
                (cid, name),
            )
            resolved += 1
        else:
            unresolved += 1

    conn.commit()

    covered = conn.execute(
        "SELECT COUNT(*) FILTER (WHERE canonical_id IS NOT NULL) AS with_id, "
        "COUNT(*) AS total FROM blood_test_results"
    ).fetchone()
    print(f"  {resolved} names resolved, {unresolved} left for review")
    print(f"  {covered['with_id']}/{covered['total']} results now carry a canonical id")
    print(f"  Migration {MIGRATION_VERSION} complete")
