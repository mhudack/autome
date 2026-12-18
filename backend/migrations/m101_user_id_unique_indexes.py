"""
Migration 101: a user_id twin for every unique index keyed on user_email.

The remaining queries can't move to user_id until this exists. An upsert names
its conflict target — `ON CONFLICT (user_email, day)` — and Postgres resolves
that against a real unique index. Rewrite the statement to say
`(user_id, day)` with no such index and it fails at runtime, not at review.

Built from pg_indexes rather than transcribed: 52 of them, several with
expressions (`lower(alias)`) or predicates (`WHERE is_primary`, `WHERE
external_id IS NOT NULL`), and hand-copying that many definitions is how one
ends up subtly different from the index it is meant to mirror.

The originals stay. Both columns are live and in step until user_email is
dropped, and an upsert naming either target has to keep working while the
codebase converts a file at a time.

NULL user_id (the shared food catalogue, the built-in exercises) is fine:
btree treats NULLs as distinct, so shared rows do not collide with each other.
"""

MIGRATION_VERSION = 101


def migrate(conn) -> None:
    rows = conn.execute("""
        SELECT tablename, indexname, indexdef
        FROM pg_indexes
        WHERE schemaname = 'public'
          AND indexdef LIKE '%UNIQUE%'
          AND indexdef LIKE '%user_email%'
        ORDER BY tablename, indexname
    """).fetchall()

    made = skipped = 0
    for r in rows:
        original, definition = r["indexname"], r["indexdef"]

        # Postgres truncates identifiers at 63 bytes; build the twin's name so
        # it stays unique after truncation rather than colliding with another.
        twin = (original[:55] + "_uid") if len(original) > 55 else original + "_uid"

        exists = conn.execute(
            "SELECT 1 FROM pg_indexes WHERE schemaname='public' AND indexname=%s",
            (twin,),
        ).fetchone()
        if exists:
            skipped += 1
            continue

        # Swap the column inside the definition, and only there: a table or
        # index NAME containing "user_email" must not be rewritten with it.
        new_def = definition.replace(f"INDEX {original} ON", f"INDEX {twin} ON")
        head, sep, tail = new_def.partition(" USING ")
        if not sep:
            skipped += 1
            continue
        new_def = head + sep + tail.replace("user_email", "user_id")

        try:
            conn.execute(new_def)
            conn.commit()
            made += 1
        except Exception as e:
            conn.rollback()
            print(f"    {r['tablename']}.{twin}: {e}")
            skipped += 1

    print(f"  {made} twin index/indexes created, {skipped} skipped")
    print(f"  Migration {MIGRATION_VERSION} complete")
