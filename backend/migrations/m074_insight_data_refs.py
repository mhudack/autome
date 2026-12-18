"""
Migration 074: data_refs on dna_insights.

When an insight leans on measured data — "your last panel had LDL at 4.1",
"your body fat is 16.5%" — the page should link to where that data lives.
The generator emits which context keys it used (validated against a fixed
whitelist server-side; the model can't invent destinations), stored here as
a JSON array of resolved {label, path} pairs.
"""

# 73 is the live max; check schema_migrations, not the highest file here.
MIGRATION_VERSION = 74


def migrate(conn) -> None:
    print("  Adding data_refs to dna_insights...")
    conn.execute("""
        ALTER TABLE dna_insights
        ADD COLUMN IF NOT EXISTS data_refs TEXT NOT NULL DEFAULT '[]'
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
