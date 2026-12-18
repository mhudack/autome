"""
Migration 103: the address column goes.

`user_email` was the owner key for the life of this database. m098–m102 put
`user_id` beside it on 98 tables, backfilled it, gave every unique index a
twin, taught the two materialized views about it, and left an m100 trigger
filling whichever of the pair a statement did not write. That trigger is what
made the change survivable — code could keep naming the address while the
queries moved underneath it.

Everything names the id now: the routers, the MCP tools, the Oura and Withings
clients, the auth tables, the operator scripts. So the crutch and the column
both go, and with them the possibility of the two drifting apart.

Nothing is lost that cannot be recomputed: every row with an address has an
id (checked below, and it must be zero or this stops), and `users` maps one to
the other. That is the sense in which this is reversible.

Order matters, and each step is here because skipping it breaks the next:

1.  The two materialized views SELECT the column. `DROP COLUMN` on a view's
    source needs CASCADE, and CASCADE on a matview does not adjust it — it
    deletes it. So they are rebuilt without the column first. Their indexes
    are rebuilt from the originals with the column swapped, rather than kept,
    because `user_clinvar_variants` only ever had address-keyed ones — m102
    twinned unique indexes and these are plain.

2.  Eleven tables have the column *in their primary key*. Dropping it would
    drop the key with it and leave the table with none. Each already has an
    exact `_pkey_uid` twin from m101, so the old key is dropped and the twin
    promoted in its place.

3.  Then the trigger, then the column.
"""

import re

MIGRATION_VERSION = 103

VIEWS = ("variant_density_1mb", "user_clinvar_variants")


def _strip_email_column(defn: str) -> str:
    """Remove the user_email select item and its GROUP BY mention.

    Both views lead their select list with the owner, so the column sits on
    the SELECT line rather than a line of its own — and a UNION has two of
    them.
    """
    out = re.sub(r"(SELECT\s+)(?:\w+\.)?user_email,\s*", r"\1", defn, flags=re.I)
    out = re.sub(r"^[ \t]*(?:\w+\.)?user_email,[ \t]*\n", "", out, flags=re.M)
    out = re.sub(r"(GROUP BY\s+)(?:\w+\.)?user_email,\s*", r"\1", out, flags=re.I)
    return out


def migrate(conn) -> None:
    tables = [r["table_name"] for r in conn.execute("""
        SELECT table_name FROM information_schema.columns
        WHERE table_schema = 'public' AND column_name = 'user_email'
          AND table_name <> 'oauth_states'
        ORDER BY table_name""").fetchall()]

    if not tables:
        print(f"  Migration {MIGRATION_VERSION}: no user_email columns left")
        return

    # ── The check that decides whether this is safe ─────────────────────────
    # An address with no id beside it is ownership that only the column knows.
    # There should be none; if there are, this is not a drop, it is a delete.
    orphans = 0
    for t in tables:
        orphans += conn.execute(
            f"SELECT COUNT(*) AS n FROM {t} WHERE user_id IS NULL "
            f"AND user_email IS NOT NULL AND user_email <> ''").fetchone()["n"]
    if orphans:
        raise RuntimeError(
            f"{orphans} row(s) carry an address with no person id. Backfill "
            f"them before dropping the column — see m099.")
    print(f"  {len(tables)} table(s), 0 rows owned by an address alone")

    # ── 1. Materialized views ───────────────────────────────────────────────
    for name in VIEWS:
        row = conn.execute("SELECT definition FROM pg_matviews WHERE "
                           "schemaname = 'public' AND matviewname = %s",
                           (name,)).fetchone()
        if not row:
            print(f"  {name}: not present, skipping")
            continue
        defn = row["definition"].strip().rstrip(";")
        if "user_email" not in defn:
            print(f"  {name}: already free of the column")
            continue

        indexes = [r["indexdef"] for r in conn.execute(
            "SELECT indexdef FROM pg_indexes WHERE schemaname = 'public' "
            "AND tablename = %s", (name,)).fetchall()]

        new_def = _strip_email_column(defn)
        if "user_email" in new_def:
            raise RuntimeError(f"{name}: user_email survives the rewrite; "
                               f"the definition is not the expected shape")

        print(f"  Rebuilding {name}...")
        conn.execute(f"DROP MATERIALIZED VIEW IF EXISTS {name} CASCADE")
        conn.execute(f"CREATE MATERIALIZED VIEW {name} AS {new_def}")
        rebuilt = 0
        for idx in indexes:
            # The twins m102 added are duplicates of what these become; the
            # originals carry the names worth keeping.
            if re.search(r"_uid\b", idx.split(" ON ")[0]):
                continue
            conn.execute(idx.replace("user_email", "user_id"))
            rebuilt += 1
        conn.commit()
        n = conn.execute(f"SELECT COUNT(*) AS n FROM {name}").fetchone()["n"]
        print(f"    {name}: {n:,} rows, {rebuilt} index/indexes")

    # ── 2. Primary keys built on the address ────────────────────────────────
    pks = conn.execute("""
        SELECT c.relname AS tbl, i.relname AS idx
        FROM pg_index x
        JOIN pg_class c ON c.oid = x.indrelid
        JOIN pg_class i ON i.oid = x.indexrelid
        WHERE x.indisprimary AND EXISTS (
            SELECT 1 FROM unnest(x.indkey) k
            JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = k
            WHERE a.attname = 'user_email')
        ORDER BY 1""").fetchall()

    for r in pks:
        t, old_pk = r["tbl"], r["idx"]
        twin = f"{t}_pkey_uid"
        exists = conn.execute("SELECT 1 FROM pg_class WHERE relname = %s "
                              "AND relkind = 'i'", (twin,)).fetchone()
        if not exists:
            raise RuntimeError(
                f"{t}: primary key includes user_email but {twin} is missing, "
                f"so there is nothing to promote. Run m101 first.")
        conn.execute(f"ALTER TABLE {t} ALTER COLUMN user_id SET NOT NULL")
        conn.execute(f"ALTER TABLE {t} DROP CONSTRAINT {old_pk}")
        conn.execute(f"ALTER TABLE {t} ADD CONSTRAINT {old_pk} "
                     f"PRIMARY KEY USING INDEX {twin}")
        print(f"  {t}: primary key now keyed on the person")
    conn.commit()

    # ── 3. The sync trigger, which has nothing left to sync ─────────────────
    dropped = 0
    for t in tables:
        conn.execute(f"DROP TRIGGER IF EXISTS trg_sync_owner ON {t}")
        dropped += 1
    conn.execute("DROP FUNCTION IF EXISTS sync_owner_columns()")
    conn.commit()
    print(f"  trigger removed from {dropped} table(s); sync_owner_columns() dropped")

    # ── 4. The column ───────────────────────────────────────────────────────
    for t in tables:
        conn.execute(f"ALTER TABLE {t} DROP COLUMN user_email")
    conn.commit()

    left = conn.execute("""
        SELECT table_name FROM information_schema.columns
        WHERE table_schema = 'public' AND column_name = 'user_email'
        ORDER BY table_name""").fetchall()
    print(f"  user_email dropped from {len(tables)} table(s)")
    print(f"  still carrying it: {', '.join(r['table_name'] for r in left) or 'none'}")
    print(f"  Migration {MIGRATION_VERSION} complete")
