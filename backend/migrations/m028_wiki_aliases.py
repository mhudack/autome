"""
Migration 028: Add wiki_aliases table.

Lets non-daily wiki pages have alternative names. Aliases:
  - resolve to the canonical page when looked up by title
  - appear in the [[ autocomplete with the canonical title as the insert
  - are auto-created when one page is merged into another (the merged-from
    title becomes an alias of the destination so existing inbound links
    still work)
"""

MIGRATION_VERSION = 28


def migrate(conn) -> None:
    print("  Creating wiki_aliases table")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS wiki_aliases (
            id SERIAL PRIMARY KEY,
            user_email VARCHAR(200) NOT NULL,
            page_id INTEGER NOT NULL REFERENCES wiki_pages(id) ON DELETE CASCADE,
            alias VARCHAR(500) NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT NOW(),
            UNIQUE (user_email, alias)
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_wiki_aliases_user_alias_lower "
        "ON wiki_aliases (user_email, lower(alias))"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_wiki_aliases_page ON wiki_aliases (page_id)"
    )
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
