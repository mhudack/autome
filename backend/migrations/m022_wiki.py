"""
Migration 022: Add wiki tables.

Powers the Wiki tab — a per-user Roam-style markdown wiki with
[[wikilinks]] and backlinks.
"""

MIGRATION_VERSION = 22


def migrate(conn) -> None:
    print("  Creating wiki_pages table")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS wiki_pages (
            id SERIAL PRIMARY KEY,
            user_email VARCHAR(200) NOT NULL,
            title VARCHAR(500) NOT NULL,
            content TEXT NOT NULL DEFAULT '',
            is_daily BOOLEAN NOT NULL DEFAULT FALSE,
            created_at TIMESTAMP NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMP NOT NULL DEFAULT NOW(),
            UNIQUE (user_email, title)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_wiki_pages_user ON wiki_pages (user_email)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_wiki_pages_user_updated ON wiki_pages (user_email, updated_at DESC)")

    print("  Creating wiki_links table (extracted [[wikilinks]] for fast backlinks)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS wiki_links (
            id SERIAL PRIMARY KEY,
            user_email VARCHAR(200) NOT NULL,
            source_page_id INTEGER NOT NULL REFERENCES wiki_pages(id) ON DELETE CASCADE,
            target_title VARCHAR(500) NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT NOW()
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_wiki_links_user_target ON wiki_links (user_email, target_title)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_wiki_links_source ON wiki_links (source_page_id)")
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
