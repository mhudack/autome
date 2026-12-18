"""
Migration 108: the task schema names people by id.

Five tables held ownership as `creator_email`, `assignee_email`,
`owner_email` and `author_email`. Because none of those is called
`user_email` or `user_id`, the whole schema was invisible to the migration off
addresses and to every check built around it — it turned up in the second
tenancy audit only by listing tables with no owner column at all (finding 5).

Nothing reads these tables, so nothing was exposed. What was wrong is that the
ownership model was expressed in a way no check could see, waiting for the
first endpoint written against it.

The data says what the model is: 22 tasks between two accounts, created by one
and assigned to the other, in a project owned by a third address that is one
of the same two people. This is a shared list, not single-owner data, so the
columns become `creator_id` / `assignee_id` / `owner_id` / `author_id` rather
than collapsing into one `user_id` that would have to lie about one of them.

Visibility, when something finally reads these: a task is yours if you created
it, if it is assigned to you, or if you are a member of its project
(`task_project_members`). That is three ids and a join, which is why these
tables stay on the MCP deny list — `run_sql_query` rewrites a table to one
owner and there isn't one.
"""

MIGRATION_VERSION = 108

# table -> [(email column, id column)]
COLUMNS = {
    "tasks": [("creator_email", "creator_id"), ("assignee_email", "assignee_id")],
    "task_projects": [("owner_email", "owner_id")],
    "task_labels": [("owner_email", "owner_id")],
    "task_comments": [("author_email", "author_id")],
}


def _has_column(conn, table, column):
    return bool(conn.execute("""
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = %s AND column_name = %s
    """, (table, column)).fetchone())


def migrate(conn) -> None:
    for table, pairs in COLUMNS.items():
        if not conn.execute("""
            SELECT 1 FROM information_schema.tables
            WHERE table_schema = 'public' AND table_name = %s""", (table,)).fetchone():
            print(f"  {table}: not present, skipping")
            continue

        for email_col, id_col in pairs:
            if _has_column(conn, table, id_col):
                print(f"  {table}.{id_col}: already present")
                continue
            if not _has_column(conn, table, email_col):
                print(f"  {table}.{email_col}: not present, nothing to convert")
                continue

            conn.execute(f"ALTER TABLE {table} ADD COLUMN {id_col} INTEGER")
            conn.execute(f"""
                UPDATE {table} t SET {id_col} = COALESCE(
                    (SELECT i.user_id FROM user_identities i
                      WHERE lower(i.email) = lower(t.{email_col})),
                    (SELECT u.id FROM users u
                      WHERE lower(u.email) = lower(t.{email_col})))
                 WHERE t.{email_col} IS NOT NULL AND t.{email_col} <> ''
            """)
            stranded = conn.execute(f"""
                SELECT COUNT(*) AS n FROM {table}
                 WHERE {email_col} IS NOT NULL AND {email_col} <> ''
                   AND {id_col} IS NULL""").fetchone()["n"]
            if stranded:
                # An address matching no account cannot become an id, and
                # dropping the column would erase who it named.
                raise RuntimeError(
                    f"{table}.{email_col}: {stranded} row(s) name an address "
                    f"with no account. Add the account, or clear the column, "
                    f"then re-run.")
            filled = conn.execute(
                f"SELECT COUNT(*) AS n FROM {table} WHERE {id_col} IS NOT NULL"
            ).fetchone()["n"]
            conn.execute(f"ALTER TABLE {table} DROP COLUMN {email_col}")
            conn.execute(f"CREATE INDEX IF NOT EXISTS idx_{table}_{id_col} "
                         f"ON {table} ({id_col})")
            conn.commit()
            print(f"  {table}: {email_col} -> {id_col} ({filled} row(s) named)")

    print(f"  Migration {MIGRATION_VERSION} complete")
