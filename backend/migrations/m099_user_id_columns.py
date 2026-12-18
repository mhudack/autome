"""
Migration 099: give every owned table a user_id, alongside its user_email.

Schema only. Nothing reads user_id yet — that switch is a code change, and
doing both at once would mean a migration you cannot verify separately from
the queries that depend on it. After this runs, every owned row knows its
person by id AND by email, and the two agree.

Three tables need judgement rather than a join:

  foods              Shared catalogue entries have no owner.
  exercise_library   Built-in movements have no owner.
  strong_sets        Recover missing ownership from the parent workout.

And one is excluded entirely: oauth_states.user_email does not hold an email.
It holds a JSON blob of OAuth parameters, stashed in that column because it
was there ("Storing params in user_email field temporarily", auth.py). It is
not an owned table and giving it a user_id would dignify the hack.

The backfill runs in batches with a commit each, so a table the size of
variants doesn't hold one transaction open for minutes, and a
migration interrupted half way resumes where it stopped rather than starting
over.
"""

# 98 is the live max; check schema_migrations, not the highest file here.
MIGRATION_VERSION = 99

BATCH = 50_000

# Its user_email column is a parameter blob, not an owner.
SKIP_TABLES = {"oauth_states"}

# Rows whose user_email is '' or NULL and that genuinely belong to nobody.
SHARED_ROWS_OK = {"foods", "exercise_library"}


def _owned_tables(conn):
    rows = conn.execute("""
        SELECT c.table_name
        FROM information_schema.columns c
        JOIN information_schema.tables t
          ON t.table_name = c.table_name AND t.table_schema = c.table_schema
        WHERE c.table_schema = 'public'
          AND c.column_name = 'user_email'
          AND t.table_type = 'BASE TABLE'
        ORDER BY c.table_name
    """).fetchall()
    return [r["table_name"] for r in rows if r["table_name"] not in SKIP_TABLES]


def migrate(conn) -> None:
    tables = _owned_tables(conn)
    print(f"  {len(tables)} owned tables (oauth_states excluded by name)")

    print("  Adding user_id columns...")
    for t in tables:
        conn.execute(f"ALTER TABLE {t} ADD COLUMN IF NOT EXISTS user_id INTEGER")
    conn.commit()

    # Indexed BEFORE the backfill, not after. Each batch below asks for rows
    # where user_id IS NULL, and without an index that is a sequential scan —
    # repeated sequential scans can make a large backfill quadratic.
    print("  Indexing...")
    for t in tables:
        conn.execute(f"CREATE INDEX IF NOT EXISTS ix_{t}_user_id ON {t} (user_id)")
    conn.commit()

    print("  Backfilling from users.email...")
    for t in tables:
        moved = 0
        while True:
            # ctid-limited batch: bounded work per statement, and idempotent
            # because a row only qualifies while its user_id is still NULL.
            cur = conn.execute(f"""
                UPDATE {t} SET user_id = u.id
                FROM users u
                WHERE lower({t}.user_email) = lower(u.email)
                  AND {t}.user_id IS NULL
                  AND {t}.ctid IN (
                        SELECT ctid FROM {t} b
                        WHERE b.user_id IS NULL AND b.user_email IS NOT NULL
                          AND b.user_email <> ''
                          -- Only rows that will actually match. A batch made
                          -- of rows whose email is in no users row updates
                          -- nothing, and "nothing updated" is how this loop
                          -- decides it is finished — it would stop early with
                          -- work left, silently.
                          AND EXISTS (SELECT 1 FROM users u2
                                       WHERE lower(u2.email) = lower(b.user_email))
                        LIMIT {BATCH})
            """)
            n = getattr(cur, "rowcount", 0) or 0
            conn.commit()
            moved += n
            if n == 0:
                break
        if moved:
            print(f"    {t}: {moved:,}")

    # strong_sets lost its owner at import; the workout above it still has one.
    print("  Recovering strong_sets owners from their workouts...")
    cur = conn.execute("""
        UPDATE strong_sets s SET user_id = w.user_id
        FROM strong_workouts w
        WHERE s.workout_id = w.id AND s.user_id IS NULL AND w.user_id IS NOT NULL
    """)
    # Read the row count before committing.
    recovered = getattr(cur, "rowcount", 0) or 0
    conn.commit()
    print(f"    strong_sets: {recovered:,} recovered")

    # What's left unresolved, so it is a reported number rather than a surprise.
    print("  Rows still without a user_id:")
    total_unresolved = 0
    for t in tables:
        n = conn.execute(
            f"SELECT COUNT(*) AS n FROM {t} WHERE user_id IS NULL"
        ).fetchone()["n"]
        if n:
            total_unresolved += n
            note = "shared, expected" if t in SHARED_ROWS_OK else "UNEXPECTED"
            print(f"    {t}: {n:,} ({note})")
    if total_unresolved == 0:
        print("    none")

    print(f"  Migration {MIGRATION_VERSION} complete")
