"""
Migration 043: macro-percentage columns on food_goals.

The food_goals table stored five independent absolute targets
(calorie_goal + protein/carbs/fat/fiber grams). That made it possible
to bump the calorie goal without touching macros, so the macros
silently drifted away from the calorie target. It also gave no
first-class way to say "give me 35% protein."

This migration adds the macro split as percentage-of-calories columns.
Percentages become the source of truth on write — the API derives
grams as `grams = calorie_goal × pct/100 / kcal_per_g`. The existing
gram columns stay (as the derived/cached value) so consumers that
already read protein_goal don't need to change.

Backfill: pct = grams × kcal/g / calorie_goal × 100. Fiber is left as
a grams target — it's a minimum daily intake, not a macro share.

The sum of the three pcts may not equal 100 after backfill if the
user's previous macro grams didn't add up to their calorie goal. The
UI surfaces this and lets the user rebalance; nothing in the backend
forces the sum.
"""

MIGRATION_VERSION = 43


def migrate(conn) -> None:
    print("  Adding macro-percentage columns to food_goals")
    conn.execute("""
        ALTER TABLE food_goals
        ADD COLUMN IF NOT EXISTS protein_pct numeric(5,2),
        ADD COLUMN IF NOT EXISTS carbs_pct   numeric(5,2),
        ADD COLUMN IF NOT EXISTS fat_pct     numeric(5,2)
    """)

    print("  Backfilling percentages from existing gram targets")
    # NULLIF guards against the (impossible-in-practice) zero-calorie row.
    conn.execute("""
        UPDATE food_goals
        SET protein_pct = ROUND(protein_goal::numeric * 4
                                  / NULLIF(calorie_goal, 0) * 100, 2),
            carbs_pct   = ROUND(carbs_goal::numeric * 4
                                  / NULLIF(calorie_goal, 0) * 100, 2),
            fat_pct     = ROUND(fat_goal::numeric * 9
                                  / NULLIF(calorie_goal, 0) * 100, 2)
        WHERE protein_pct IS NULL OR carbs_pct IS NULL OR fat_pct IS NULL
    """)

    # Sensible defaults so new rows created without explicit pcts get
    # 30/40/30 — the same shape as the existing 150/250/65 default
    # against a 2000 kcal target.
    conn.execute("""
        ALTER TABLE food_goals
        ALTER COLUMN protein_pct SET DEFAULT 30,
        ALTER COLUMN carbs_pct   SET DEFAULT 50,
        ALTER COLUMN fat_pct     SET DEFAULT 30
    """)

    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
