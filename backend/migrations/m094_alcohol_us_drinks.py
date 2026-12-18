"""
Migration 094: alcohol moves from UK units to US standard drinks.

The app uses US standard drink conventions, and the column was UK
units because the app was written in London. The two are not interchangeable:

    1 UK unit      =  8 g of ethanol (10 ml)
    1 US drink     = 14 g of ethanol (17.7 ml)

so a US standard drink is 1.75 UK units, and every stored figure has to be
scaled by 8/14 rather than relabelled. A pint of 5% lager was 2.8 units; it
is 1.6 drinks. The alcohol did not change.

The column is renamed as well as converted. Leaving it called
`alcohol_units` while it holds drinks would be a lie of exactly the kind
health_schema.py's TRAPS section exists to warn about — a column whose name
no longer describes its contents is worse than one that was never there.

The weekly guideline stays at 14, which is a coincidence worth stating: the
UK Chief Medical Officers' limit is 14 units (112 g of ethanol) and the US
Dietary Guidelines allow men 2 drinks a day, so 14 drinks (196 g). The same
number now permits 75% more alcohol. Any trend that straddles this migration
is comparing two different questions.
"""

# 93 is the live max; check schema_migrations, not the highest file here.
MIGRATION_VERSION = 94

# 8 g per UK unit / 14 g per US standard drink.
UK_UNITS_TO_US_DRINKS = 8.0 / 14.0


def migrate(conn) -> None:
    cols = conn.execute("""
        SELECT column_name FROM information_schema.columns
        WHERE table_name = 'food_log' AND column_name IN ('alcohol_units', 'alcohol_drinks')
    """).fetchall()
    names = {c["column_name"] for c in cols}

    if "alcohol_drinks" in names and "alcohol_units" not in names:
        print("  already converted")
        print(f"  Migration {MIGRATION_VERSION} complete")
        return

    before = conn.execute("""
        SELECT COUNT(*) AS n, ROUND(SUM(alcohol_units * servings)::numeric, 1) AS total
        FROM food_log WHERE alcohol_units IS NOT NULL AND alcohol_units > 0
    """).fetchone()
    print(f"  {before['n']} entries carrying alcohol, {before['total']} UK units in total")

    print("  Renaming alcohol_units -> alcohol_drinks...")
    conn.execute("ALTER TABLE food_log RENAME COLUMN alcohol_units TO alcohol_drinks")

    print(f"  Converting stored values x {UK_UNITS_TO_US_DRINKS:.4f}...")
    conn.execute(
        "UPDATE food_log SET alcohol_drinks = ROUND((alcohol_drinks * %s)::numeric, 2) "
        "WHERE alcohol_drinks IS NOT NULL",
        (UK_UNITS_TO_US_DRINKS,),
    )
    conn.commit()

    after = conn.execute("""
        SELECT COUNT(*) AS n, ROUND(SUM(alcohol_drinks * servings)::numeric, 1) AS total
        FROM food_log WHERE alcohol_drinks IS NOT NULL AND alcohol_drinks > 0
    """).fetchone()
    print(f"  {after['n']} entries, {after['total']} US standard drinks in total")
    print(f"  Migration {MIGRATION_VERSION} complete")
