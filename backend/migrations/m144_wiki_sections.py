"""
Migration 144: wiki_sections — notes on a wiki page by an author other than
the human, starting with the AI.

A page's own content (`wiki_pages.content`, or its outline blocks) is the
human's notes. AI notes are a second section of the *same* page: same title,
same links, same place in the concept map — one ontology with two authors,
not a parallel wiki. Claude reads both through `get_wiki_page`, which returns
them as separate, labelled sections, and writes only its own through the
`append_wiki_ai_note` / `set_wiki_ai_notes` MCP tools.

`author` is a column rather than a table per author so a third (another
agent, say) is a new value, not a new schema. Only 'ai' for now.

wiki_links gains `author` for the same reason: a [[link]] written in AI notes
is a link — backlinks and search find it — but it's Claude's, and the page
rebuilding its human links must not delete the AI's, or the reverse.

Schema only, cheap at startup.
"""

MIGRATION_VERSION = 144


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS wiki_sections (
            user_id INTEGER NOT NULL,
            page_id INTEGER NOT NULL REFERENCES wiki_pages(id) ON DELETE CASCADE,
            author TEXT NOT NULL CHECK (author IN ('ai')),
            content TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (page_id, author)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_wiki_sections_user ON wiki_sections (user_id)")
    conn.execute("ALTER TABLE wiki_links ADD COLUMN IF NOT EXISTS author TEXT NOT NULL DEFAULT 'human'")
    conn.commit()
    print("  wiki_sections ready; wiki_links.author added")
    print(f"  Migration {MIGRATION_VERSION} complete")
