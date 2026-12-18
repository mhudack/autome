"""
Migration 199: a structured dose on each supplement period (HUD-142).

A period's dose has only ever been two strings, `morning_dose` and
`evening_dose` ("5000 IU", "2 capsules"). The MCP write tools take the dose as
a number, a unit, a timing, a form and a frequency, and changing one of them
("move it to the evening", "up it to 4000") needs the others back as values,
not parsed out of a string someone typed. So the period carries them too:

  morning_amount   DOUBLE PRECISION  amount taken in the morning slot
  evening_amount   DOUBLE PRECISION  amount taken in the evening slot
  dose_unit        TEXT              mg | mcg | g | IU | ml | drop | capsule |
                                     tablet | softgel | gummy | scoop | serving
  form             TEXT              capsule | tablet | softgel | powder | ...
  frequency        TEXT              daily | every_other_day | ... | as_needed
  end_reason       TEXT              why a period closed: dose_change |
                                     paused | stopped (NULL when unknown)

The strings stay the source the app displays: services/supplement_stack.py
writes them from the structured values on every structured write, and clears
the structured values whenever a string is written by hand (the app's edit
forms), so the two never disagree. Every column is NULL for existing rows.

It also adds a unique index on supplement_definitions (user_id, lower(name)).
The service has always matched names case-insensitively, but the only unique
index was on the exact name, so two concurrent adds of "Creatine" and
"creatine" could both land. With this index the second waits and gets the
first's row.

Rows that already collide case-insensitively (the same person with "Vitamin
D3" and "vitamin D3") would make the index fail to build. They are not merged
or renamed here: each is someone's own history, and merging is a decision,
not a migration. Instead every duplicate but the oldest of its group is left
out of the index by id (a partial index, `WHERE id NOT IN (...)`), so new
writes are held to the rule and the old rows stay exactly as they are. The
migration prints how many groups and rows that was, never a name. The add
path's `ON CONFLICT DO NOTHING` names no target, so it is satisfied by this
index whichever form it took.

supplement_periods is already parent-owned through supplement_definitions
(_SQL_PARENT_OWNED, with its policy); columns on it need nothing new. The
enums are checked in the service, not with CHECK constraints, so a value the
service later adds doesn't need a migration to be stored.
"""

MIGRATION_VERSION = 199

COLUMNS = (
    ("morning_amount", "DOUBLE PRECISION"),
    ("evening_amount", "DOUBLE PRECISION"),
    ("dose_unit", "TEXT"),
    ("form", "TEXT"),
    ("frequency", "TEXT"),
    ("end_reason", "TEXT"),
)


INDEX = "idx_supdef_user_lower_name_unique"


def migrate(conn) -> None:
    conn.execute("SET LOCAL lock_timeout = '10s'")
    for name, kind in COLUMNS:
        conn.execute(f"ALTER TABLE supplement_periods ADD COLUMN IF NOT EXISTS {name} {kind}")

    # Every row after the oldest in each case-insensitive group.
    rows = conn.execute("""
        SELECT id FROM (
            SELECT id, ROW_NUMBER() OVER (PARTITION BY user_id, lower(name) ORDER BY id) AS n
            FROM supplement_definitions
            WHERE user_id IS NOT NULL
        ) ranked
        WHERE n > 1
        ORDER BY id
    """).fetchall()
    later = [int(r["id"]) for r in rows]
    if later:
        groups = conn.execute("""
            SELECT COUNT(*) AS g FROM (
                SELECT 1 FROM supplement_definitions WHERE user_id IS NOT NULL
                GROUP BY user_id, lower(name) HAVING COUNT(*) > 1
            ) dup
        """).fetchone()["g"]
        print(f"  {groups} case-insensitive name group(s), {len(later)} later row(s) left out of {INDEX}")
        where = f" WHERE id NOT IN ({', '.join(str(i) for i in later)})"
    else:
        where = ""
    conn.execute(f"""
        CREATE UNIQUE INDEX IF NOT EXISTS {INDEX}
        ON supplement_definitions (user_id, lower(name)){where}
    """)
    conn.commit()
