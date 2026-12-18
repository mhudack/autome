"""
Migration 132: evidence tiers on every annotation, insight and action, and
a table of pipeline versions.

A tier (T1/T2/T3) is assigned by rule from the row's own fields
(backend/services/evidence_tiers.py) and stored with the rule that gave
it, so it is auditable and every consumer reads the same answer. The
columns are added here; the values are written by
    python3 -m pipeline.cli retier
which refresh-annotations.sh runs after every import, and which the app
runs at startup when TIER_RULES_VERSION differs from the stored one
(pipeline_versions).

health_actions gains evidence_tier (the tier of the insight the action
came from) and dismiss_reason, so an action retired by the tier audit
says why.

Schema only, cheap at startup; the GWAS re-tier (1M rows) runs from the
CLI, not here.
"""

MIGRATION_VERSION = 132


def migrate(conn) -> None:
    for table in ("clinvar_annotations", "pharmgkb_annotations", "snpedia_annotations",
                  "gwas_associations", "dna_insights", "health_actions"):
        conn.execute(f"ALTER TABLE IF EXISTS {table} ADD COLUMN IF NOT EXISTS evidence_tier TEXT")
        conn.execute(f"ALTER TABLE IF EXISTS {table} ADD COLUMN IF NOT EXISTS tier_rule TEXT")
    conn.execute("ALTER TABLE IF EXISTS health_actions ADD COLUMN IF NOT EXISTS dismiss_reason TEXT")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS pipeline_versions (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    # Insights written before tiers: the confidence they carry is the
    # nearest thing to a tier until the next regeneration.
    conn.execute("""
        UPDATE dna_insights SET
          evidence_tier = CASE confidence WHEN 'established' THEN 'T1' WHEN 'likely' THEN 'T2' ELSE 'T3' END,
          tier_rule = 'backfill: from confidence, pending regeneration'
        WHERE evidence_tier IS NULL
    """)
    conn.commit()
    print("  evidence_tier / tier_rule columns, pipeline_versions ready")
    print(f"  Migration {MIGRATION_VERSION} complete")
