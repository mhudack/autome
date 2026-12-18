"""
Migration 102: the two materialized views learn user_id too.

m099 added user_id to every owned BASE TABLE, which is the right filter — a
materialized view has no columns of its own to alter, it has a definition. So
these two kept only user_email, and the routes reading them started failing
with `column "user_id" does not exist` the moment their queries moved: the
genome density map, the genome highlights, and the notable-variants list.

Both are rebuilt with user_id ALONGSIDE user_email rather than instead of it,
because a view is dropped and recreated whole and there is no reason to lose
the old column while anything might still read it.

Definitions are taken from pg_matviews rather than retyped — user_clinvar_variants
is a UNION of two joins across 5M variants and 4.4M ClinVar rows, and a
transcription slip there is a wrong answer rather than an error.
"""

MIGRATION_VERSION = 102

VIEWS = ("user_clinvar_variants", "variant_density_1mb")


def migrate(conn) -> None:
    for name in VIEWS:
        row = conn.execute(
            "SELECT definition FROM pg_matviews "
            "WHERE schemaname = 'public' AND matviewname = %s", (name,),
        ).fetchone()
        if not row:
            print(f"  {name}: not present, skipping")
            continue
        definition = row["definition"].strip().rstrip(";")

        if "user_id" in definition:
            print(f"  {name}: already carries user_id")
            continue

        # Keep the indexes so they can be put back; a matview refreshed
        # CONCURRENTLY needs its unique index, and dropping the view drops them.
        indexes = [r["indexdef"] for r in conn.execute(
            "SELECT indexdef FROM pg_indexes "
            "WHERE schemaname = 'public' AND tablename = %s", (name,),
        ).fetchall()]

        # Add the id beside the address in the SELECT list and, where the view
        # aggregates, in the GROUP BY as well.
        if name == "variant_density_1mb":
            new_def = (definition
                       .replace("SELECT user_email,", "SELECT user_email,\n    user_id,")
                       .replace("GROUP BY user_email,", "GROUP BY user_email, user_id,"))
        else:
            new_def = definition.replace("SELECT v.user_email,",
                                         "SELECT v.user_email,\n    v.user_id,")

        if new_def == definition:
            print(f"  {name}: definition did not match the expected shape — skipped")
            continue

        print(f"  Rebuilding {name}...")
        conn.execute(f"DROP MATERIALIZED VIEW IF EXISTS {name} CASCADE")
        conn.execute(f"CREATE MATERIALIZED VIEW {name} AS {new_def}")
        for idx in indexes:
            # The originals index user_email; give each a user_id twin so the
            # queries that moved have something to use, and keep the original
            # so REFRESH CONCURRENTLY still has its unique index.
            conn.execute(idx)
            if "user_email" in idx and "UNIQUE" in idx.upper():
                twin = idx.replace(" ON ", "_uid ON ", 1)
                head, sep, tail = twin.partition(" USING ")
                if sep:
                    conn.execute(head + sep + tail.replace("user_email", "user_id"))
        conn.commit()

        n = conn.execute(f"SELECT COUNT(*) AS n FROM {name}").fetchone()["n"]
        print(f"    {name}: {n:,} rows, {len(indexes)} index/indexes restored")

    print(f"  Migration {MIGRATION_VERSION} complete")
