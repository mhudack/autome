"""
Migration 062: Alcohol tracking for food logging.

Mirrors the caffeine column added in m050. Adds `alcohol_units` (UK units per
single serving — multiplied by `servings` like the other nutrients) to both the
`foods` catalog and the `food_log` entries, so logging a pint or a glass of wine
records its alcohol content alongside the macros.

UK units rather than US "standard drinks": 1 unit = 10 ml (8 g) of pure ethanol,
so units = volume_ml × ABV% / 1000. That's the scale the UK Chief Medical
Officers' guideline (14 units/week) is expressed in, which is the number worth
watching.
"""

# 61 is the highest applied in prod; check the live max, not the highest file
# here — a version already in schema_migrations gets skipped in silence.
MIGRATION_VERSION = 62


def migrate(conn) -> None:
    print("  Adding alcohol_units column to foods + food_log")
    conn.execute("ALTER TABLE foods ADD COLUMN IF NOT EXISTS alcohol_units REAL")
    conn.execute("ALTER TABLE food_log ADD COLUMN IF NOT EXISTS alcohol_units REAL")
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
