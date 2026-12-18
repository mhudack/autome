"""
Migration 143: wiki_pages.properties — structured fields on a page.

A page can be a **collection** (`{"view": "collection", "fields": [...]}`):
its members are the concepts grouped under it in wiki_concept_map, and it
renders them as a table of those fields. A member page carries its values
(`{"status": "exploring", "one_liner": "...", "who": ["Simon", "James"]}`)
and shows them as an editable header above its writing.

The first one is "business ideas": one page per idea, one row per page,
with when each was last mentioned in a daily note.

Kept out of `content` on purpose: the page text is free writing, and a
`status:: exploring` line in it would be prose the reader has to step over
and a parser has to get right.

Schema only, cheap at startup.
"""

MIGRATION_VERSION = 143


def migrate(conn) -> None:
    conn.execute("ALTER TABLE wiki_pages ADD COLUMN IF NOT EXISTS properties JSONB NOT NULL DEFAULT '{}'::jsonb")
    conn.commit()
    print("  wiki_pages.properties ready")
    print(f"  Migration {MIGRATION_VERSION} complete")
