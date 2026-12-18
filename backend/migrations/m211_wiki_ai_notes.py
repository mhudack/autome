"""
Migration 211: a wiki page's AI notes become one row per note (HUD-260).

Until now Claude's notes on a page were one markdown blob in wiki_sections
(author 'ai', m144), each note a paragraph headed `**Oct 15, 2026** — …`.
One blob has one timestamp, so the app could not say when a single note was
written, show it on that day's page, or let a person edit or delete one.

wiki_ai_notes holds one row per note with its own created_at and updated_at,
owned by the page's owner by composite foreign key like every wiki child
(m203), and cascading with the page. The note text keeps its dated heading,
so the joined text a reader sees is what the blob was.

Existing blobs are cut by wiki_notes.split_notes_exact: a note opens with a
bold date and runs to the next one (paragraphs before the first dated one are
a note, and a blob with no dates is a note per paragraph). The pieces keep
their original blank lines, so the page's text reads back exactly as the blob
was. A note that opens with a bold date takes noon, Europe/London, on that
date (the day Claude stamped it, with no claim to an hour); one without takes
the section's updated_at.

The author='ai' wiki_sections rows are deleted in the same transaction, after
the rows are inserted: left behind, a note deleted in the app would still sit
in the database and the account export in its original blob. Nothing reads
them any more, and with none left a second run has nothing to do, so a
deleted note can't come back. The table is one of the person's own (`_SQL_OWNED_TABLES`,
account_data's export and delete lists), so the reader role and the
account-deletion sweep both know it.
"""

from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

MIGRATION_VERSION = 211

LOCK_TIMEOUT = "SET LOCAL lock_timeout = '10s'"
LONDON = ZoneInfo("Europe/London")


def note_timestamp(text: str, fallback):
    """When a migrated note was written: noon in London on the date it
    states, else `fallback` (its section's updated_at)."""
    from backend.services import wiki_notes as wn
    d = wn.note_date(text)
    return datetime.combine(d, time(12, 0), tzinfo=LONDON) if d else fallback


def backfill(conn, ph: str = "%s") -> dict:
    """Turn every author='ai' section into rows, then delete those sections.
    Portable (`?` or `%s`), so the test can run it on SQLite. Rerun-safe:
    with no sections left there is nothing to do. Returns counts."""
    from backend.services import wiki_notes as wn
    counts = {"sections": 0, "notes": 0, "dated": 0, "undated": 0, "skipped_ownerless": 0}
    sections = conn.execute(
        "SELECT s.user_id, s.page_id, s.content, s.updated_at, "
        "EXISTS (SELECT 1 FROM wiki_ai_notes n WHERE n.page_id = s.page_id) AS has_rows "
        "FROM wiki_sections s WHERE s.author = 'ai' ORDER BY s.page_id").fetchall()
    for s in sections:
        if s["user_id"] is None:
            counts["skipped_ownerless"] += 1
            continue
        if s["has_rows"]:  # a page that already has rows keeps them
            continue
        notes = wn.split_notes_exact(s["content"])
        if not notes:
            continue
        counts["sections"] += 1
        for text in notes:
            counts["dated" if wn.note_date(text) else "undated"] += 1
            when = note_timestamp(text, s["updated_at"])
            if ph == "?" and isinstance(when, datetime):
                # SQLite keeps text; the same UTC format the app writes there.
                when = when.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            conn.execute(
                f"INSERT INTO wiki_ai_notes (user_id, page_id, author, content, created_at, updated_at) "
                f"VALUES ({ph}, {ph}, 'claude', {ph}, {ph}, {ph})",
                (s["user_id"], s["page_id"], text, when, when))
            counts["notes"] += 1
    conn.execute("DELETE FROM wiki_sections WHERE author = 'ai' AND user_id IS NOT NULL")
    return counts


def _has_constraint(conn, table: str, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM pg_constraint WHERE conname = %s AND conrelid = %s::regclass",
        (name, table)).fetchone() is not None


def migrate(conn) -> None:
    conn.execute(LOCK_TIMEOUT)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS wiki_ai_notes (
            id BIGSERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            page_id INTEGER NOT NULL,
            author TEXT NOT NULL DEFAULT 'claude' CHECK (author IN ('claude')),
            content TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    if not _has_constraint(conn, "wiki_ai_notes", "wiki_ai_notes_page_fk"):
        conn.execute(
            "ALTER TABLE wiki_ai_notes ADD CONSTRAINT wiki_ai_notes_page_fk "
            "FOREIGN KEY (page_id, user_id) REFERENCES wiki_pages (id, user_id) ON DELETE CASCADE")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_wiki_ai_notes_page ON wiki_ai_notes (user_id, page_id, id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_wiki_ai_notes_created ON wiki_ai_notes (user_id, created_at)")

    for what, n in backfill(conn).items():
        print(f"  backfilled: {n} {what}")
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
