"""
Migration 233: who wrote a wiki block, and what it said before (HUD-390).

* wiki_blocks.source — NULL for a block typed in the app, 'mcp:<client name>'
  for one written through the MCP add_wiki_blocks tool. For auditing only;
  the UI never shows it.
* wiki_block_revisions — the text a block had before update_wiki_block
  replaced it, so every edit made through MCP can be undone. Owned by the
  block's owner (the (block, user) key m203 added), and gone with the block.

* wiki_mcp_write_log — one row per MCP wiki write (how many blocks), so the
  500-blocks-per-person-per-24-hours cap counts markdown-page appends and
  edits too, which leave no new block row behind.

Additive and rerun-safe. HUD-390 claimed m233.
"""

MIGRATION_VERSION = 233


def migrate(conn) -> None:
    conn.execute("SET LOCAL lock_timeout = '10s'")
    conn.execute("ALTER TABLE wiki_blocks ADD COLUMN IF NOT EXISTS source TEXT")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS wiki_block_revisions (
            id BIGSERIAL PRIMARY KEY,
            block_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            previous_content TEXT NOT NULL,
            changed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            source TEXT,
            CONSTRAINT wiki_block_revisions_block_fk FOREIGN KEY (block_id, user_id)
                REFERENCES wiki_blocks (id, user_id) ON DELETE CASCADE
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_wiki_block_revisions_block "
                 "ON wiki_block_revisions (user_id, block_id, id)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS wiki_mcp_write_log (
            id BIGSERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            written_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            n INTEGER NOT NULL CHECK (n >= 0)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_wiki_mcp_write_log_user "
                 "ON wiki_mcp_write_log (user_id, written_at)")
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION}: wiki_blocks.source, wiki_block_revisions, wiki_mcp_write_log")
