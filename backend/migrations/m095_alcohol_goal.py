"""
Migration 095: the weekly alcohol limit becomes a setting.

It was a constant in food.py — 14, the US Dietary Guidelines figure for men,
which had itself just replaced the UK's 14 units in m094. Two different
guidelines, the same number, hardcoded: a coincidence that hid the fact
nobody had chosen it.

Someone cutting down wants a target below the guideline, and someone not
drinking wants zero, so it belongs next to the calorie and macro goals rather
than in the source. NULL means "use the guideline", which keeps the existing
behaviour for anyone who never sets one.
"""

# 94 is the live max; check schema_migrations, not the highest file here.
MIGRATION_VERSION = 95

# US Dietary Guidelines for Americans: men, at most 2 drinks a day.
DEFAULT_WEEKLY_DRINKS = 14.0


def migrate(conn) -> None:
    print("  Adding food_goals.alcohol_weekly_goal...")
    conn.execute(
        "ALTER TABLE food_goals ADD COLUMN IF NOT EXISTS alcohol_weekly_goal REAL"
    )
    conn.commit()
    n = conn.execute(
        "SELECT COUNT(*) AS n FROM food_goals WHERE alcohol_weekly_goal IS NOT NULL"
    ).fetchone()
    print(f"  {n['n']} user(s) with an explicit limit; the rest fall back to "
          f"{DEFAULT_WEEKLY_DRINKS} drinks/week")
    print(f"  Migration {MIGRATION_VERSION} complete")
