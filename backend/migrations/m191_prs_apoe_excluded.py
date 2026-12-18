"""
Migration 191: two versions of a score per person (HUD-109 phase B1).

A vendored polygenic score with weight at a position hidden with APOE now
has an APOE-excluded version (backend/data/prs_reference/PGSxxxxxx.xapoe.json).
Both versions are computed and stored for everyone, whatever their APOE
preference, so a preference change triggers nothing and the timing of a
computation says nothing; a hiding person is served the excluded one, a
showing person the full one, never both.

prs_scores, absolute_risk and prior_phenotype_status gain
`apoe_excluded boolean NOT NULL DEFAULT false`, and the key of each takes it
in: (user_id, pgs_id, apoe_excluded), (user_id, condition, model,
horizon_years, apoe_excluded), (user_id, entry_key, apoe_excluded). Separate
rows also keep `previous_percentile` per version (spec §1.5). Every existing
row is a full version (false). Nothing is recomputed here: the excluded rows
appear when the PRS stage next runs for a genome.
"""

MIGRATION_VERSION = 191

LOCK_TIMEOUT = "SET LOCAL lock_timeout = '10s'"

KEYS = {
    "prs_scores": ("user_id", "pgs_id"),
    "absolute_risk": ("user_id", "condition", "model", "horizon_years"),
    "prior_phenotype_status": ("user_id", "entry_key"),
}


def migrate(conn) -> None:
    for table, key in KEYS.items():
        conn.execute(LOCK_TIMEOUT)
        conn.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS apoe_excluded BOOLEAN NOT NULL DEFAULT FALSE")
        row = conn.execute("""
            SELECT c.conname, pg_get_constraintdef(c.oid) AS def
            FROM pg_constraint c WHERE c.conrelid = ?::regclass AND c.contype = 'p'
        """, (table,)).fetchone()
        want = f"PRIMARY KEY ({', '.join(key + ('apoe_excluded',))})"
        if row and row["def"] != want:
            conn.execute(f"ALTER TABLE {table} DROP CONSTRAINT {row['conname']}")
        if not row or row["def"] != want:
            conn.execute(f"ALTER TABLE {table} ADD CONSTRAINT {table}_pkey "
                         f"PRIMARY KEY ({', '.join(key + ('apoe_excluded',))})")
        conn.commit()
        print(f"  {table}: keyed on ({', '.join(key)}, apoe_excluded)")
    print(f"  Migration {MIGRATION_VERSION} complete")
