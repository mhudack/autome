"""
Migration 057: canonical biomarker registry + alias resolution (#71).

Creates the registry / alias / review-queue tables, adds additive
canonical_id + assay + sample_condition columns to blood_test_results
(raw biomarker_name is never replaced), seeds known analytes/aliases, and
idempotently backfills existing rows.
"""

MIGRATION_VERSION = 57


def migrate(conn) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS biomarker_registry (
            canonical_id TEXT PRIMARY KEY,
            display_name TEXT NOT NULL,
            loinc_code TEXT,
            canonical_unit TEXT,
            category TEXT
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS biomarker_aliases (
            raw_name TEXT PRIMARY KEY,
            canonical_id TEXT NOT NULL,
            match_type TEXT
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS biomarker_review_queue (
            raw_name TEXT PRIMARY KEY,
            seen_count INTEGER DEFAULT 1,
            suggested_canonical_id TEXT,
            status TEXT DEFAULT 'pending',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )"""
    )
    for col in ("canonical_id TEXT", "assay TEXT", "sample_condition TEXT"):
        conn.execute(f"ALTER TABLE blood_test_results ADD COLUMN IF NOT EXISTS {col}")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_btr_canonical ON blood_test_results(canonical_id)"
    )
    conn.commit()

    from backend.services.biomarker_registry import (
        seed, resolve, assay_of, sample_condition_of,
    )
    seed(conn)
    conn.commit()

    print("  Backfilling canonical_id on blood_test_results")
    names = conn.execute(
        "SELECT DISTINCT biomarker_name FROM blood_test_results WHERE biomarker_name IS NOT NULL"
    ).fetchall()
    for r in names:
        name = r["biomarker_name"]
        cid, _ = resolve(conn, name, count=False)
        if cid:
            conn.execute(
                "UPDATE blood_test_results SET canonical_id = ?, assay = ?, sample_condition = ? "
                "WHERE biomarker_name = ?",
                (cid, assay_of(name), sample_condition_of(name), name),
            )
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
