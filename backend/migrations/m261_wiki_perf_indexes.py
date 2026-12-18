"""
Migration 261: User-scoped composite and partial Postgres indexes for Wiki
performance (HUD-534).

Why:
- `wiki_pages (user_id, lower(title))`: accelerates case-insensitive page
  lookups, alias collision checks, collection member fetches
  (`lower(title) = ANY(%s)`), renames, and agent/team page resolution.
- `wiki_blocks (user_id, parent_block_id, position)`: accelerates backlink
  child-block fetches (`WHERE parent_block_id = ANY(%s) AND user_id = %s`)
  where existing `idx_wiki_blocks_page` leads with `page_id`.
- `wiki_blocks (user_id, created_at) WHERE parent_block_id IS NULL`:
  accelerates agent diary time-window queries (`agent_wiki._entries`).
- `wiki_links (user_id, source_page_id, author)`: accelerates per-page link
  rewrites (`DELETE FROM wiki_links WHERE source_page_id = %s AND author = ...`)
  and RLS-filtered outgoing link queries.
- `wiki_concept_map (user_id, parent) WHERE parent IS NOT NULL`: accelerates
  collection membership lookups (`WHERE user_id = %s AND parent = %s`),
  schema edits, and rename reparenting.

All index builds use CREATE INDEX CONCURRENTLY IF NOT EXISTS in autocommit mode
on Postgres so live reads and writes are never blocked.
"""

MIGRATION_VERSION = 261

# (table_name, index_name, expression_sql)
INDEXES = (
    ("wiki_pages", "idx_wiki_pages_user_title_lower", "(user_id, lower(title))"),
    ("wiki_blocks", "idx_wiki_blocks_user_parent_pos", "(user_id, parent_block_id, position) WHERE parent_block_id IS NOT NULL"),
    ("wiki_blocks", "idx_wiki_blocks_user_root_created", "(user_id, created_at) WHERE parent_block_id IS NULL"),
    ("wiki_links", "idx_wiki_links_user_source_author", "(user_id, source_page_id, author)"),
    ("wiki_concept_map", "idx_wiki_concept_map_user_parent", "(user_id, parent) WHERE parent IS NOT NULL"),
)


def _is_postgres(conn) -> bool:
    raw = getattr(conn, "_conn", conn)
    return any(cls.__module__.startswith("psycopg2") for cls in type(raw).__mro__)


def migrate(conn) -> None:
    if not _is_postgres(conn):
        for table, name, expr in INDEXES:
            try:
                conn.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {table} {expr}")
            except Exception:  # noqa: BLE001
                pass
        conn.commit()
        print(f"  Migration {MIGRATION_VERSION} complete (SQLite)")
        return

    raw = getattr(conn, "_conn", conn)
    conn.commit()
    prev_autocommit = raw.autocommit
    created = 0
    skipped = 0
    try:
        raw.autocommit = True
        cur = raw.cursor()
        try:
            for table, name, expr in INDEXES:
                cur.execute("SELECT to_regclass(%s)", (f"public.{table}",))
                if cur.fetchone()[0] is None:
                    skipped += 1
                    continue
                sql = f'CREATE INDEX CONCURRENTLY IF NOT EXISTS "{name}" ON public."{table}" {expr}'
                try:
                    cur.execute(sql)
                    created += 1
                except Exception as exc:  # noqa: BLE001
                    print(f"    skip {table}.{name}: {type(exc).__name__}: {exc}")
                    skipped += 1
        finally:
            cur.close()
    finally:
        raw.autocommit = prev_autocommit

    print(f"  Migration {MIGRATION_VERSION}: {created} index(es) ensured, {skipped} skipped")
