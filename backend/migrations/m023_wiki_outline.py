"""
Migration 023: Wiki outliner mode + graph support.

Adds a `mode` column to wiki_pages (markdown vs outline) and a
wiki_blocks table for the bullet-outliner block tree.
"""

MIGRATION_VERSION = 23


def migrate(conn) -> None:
    print("  Adding wiki_pages.mode column")
    conn.execute("""
        ALTER TABLE wiki_pages
        ADD COLUMN IF NOT EXISTS mode VARCHAR(16) NOT NULL DEFAULT 'markdown'
    """)
    # Existing rows already default to 'markdown'; daily-note pages flip to
    # 'outline' going forward (handled in the router on first save).

    print("  Creating wiki_blocks table")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS wiki_blocks (
            id SERIAL PRIMARY KEY,
            user_email VARCHAR(200) NOT NULL,
            page_id INTEGER NOT NULL REFERENCES wiki_pages(id) ON DELETE CASCADE,
            parent_block_id INTEGER REFERENCES wiki_blocks(id) ON DELETE CASCADE,
            position INTEGER NOT NULL DEFAULT 0,
            content TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMP NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMP NOT NULL DEFAULT NOW()
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_wiki_blocks_page ON wiki_blocks (page_id, parent_block_id, position)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_wiki_blocks_user ON wiki_blocks (user_email)")
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
