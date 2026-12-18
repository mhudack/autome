"""
Migration 226: nutrition other apps logged to Apple Health (HUD-26).

MyFitnessPal, Cronometer, MacroFactor and the rest write what you ate into
Apple Health. The iPhone app reads those day totals and posts them here, one
row per (day, source app). They live in their own table and never in
`food_log`:

  * `food_log` is what Apple Health is *given* (`/api/food/export/nutrition`).
    An imported row in it would be handed back to Health and counted twice.
  * The next sync is a replacement of the window per source (delete what that
    source had in [from, to], insert what it has now), which is only safe on
    a table nothing else writes.

`date` is the day the food was eaten (the phone buckets by its own local day).
A null nutrient means the source app didn't record it, not zero. The table
carries `user_id` and sits behind the per-person SQL reader policy
(`_SQL_OWNED_TABLES`) and goes with the account (`account_data.BY_USER_ID`).
"""

MIGRATION_VERSION = 226


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS nutrition_imported_daily (
            id             SERIAL PRIMARY KEY,
            user_id        INTEGER NOT NULL,
            date           DATE NOT NULL,
            source_bundle  TEXT NOT NULL,
            source_name    TEXT NOT NULL,
            calories       DOUBLE PRECISION CHECK (calories >= 0),
            protein_g      DOUBLE PRECISION CHECK (protein_g >= 0),
            carbs_g        DOUBLE PRECISION CHECK (carbs_g >= 0),
            fat_g          DOUBLE PRECISION CHECK (fat_g >= 0),
            fiber_g        DOUBLE PRECISION CHECK (fiber_g >= 0),
            sugar_g        DOUBLE PRECISION CHECK (sugar_g >= 0),
            sodium_mg      DOUBLE PRECISION CHECK (sodium_mg >= 0),
            caffeine_mg    DOUBLE PRECISION CHECK (caffeine_mg >= 0),
            alcohol_drinks DOUBLE PRECISION CHECK (alcohol_drinks >= 0),
            synced_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (user_id, date, source_bundle)
        )
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
