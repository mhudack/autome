"""Storage for a wiki page's AI notes: one row per note (m211).

The MCP server (SQLite or Postgres, `?` placeholders) and the web API
(Postgres, `%s`) both go through here, so a note written over MCP and one
edited in the app are the same row. Every query filters on user_id.

The text a reader sees is the page's notes in order (join_rows: migrated
notes keep their original blank lines, new ones are separated by one), with
updated_at the latest of theirs, what the single wiki_sections row used to
hold; see services/wiki_notes.py for the pure parts.
"""

from __future__ import annotations

from datetime import datetime, timezone

from . import wiki_notes as wn


def _now(ph: str):
    n = datetime.now(timezone.utc)
    # SQLite stores text; Postgres takes a timestamptz.
    return n.strftime("%Y-%m-%d %H:%M:%S") if ph == "?" else n


def load_rows(conn, user_id, page_id, ph: str = "%s") -> list[dict]:
    """The page's notes in the order they were written."""
    rows = conn.execute(
        f"SELECT id, content, created_at, updated_at FROM wiki_ai_notes "
        f"WHERE user_id = {ph} AND page_id = {ph} ORDER BY id",
        (user_id, page_id),
    ).fetchall()
    return [dict(r) for r in rows]


def load_rows_for_pages(conn, user_id, page_ids: list[int], ph: str = "%s") -> dict[int, list[dict]]:
    """Batch-load AI notes for multiple pages in one query, grouped by page_id
    in ascending id order (eliminates N+1 in backlinks)."""
    if not page_ids:
        return {}
    if ph == "%s":
        rows = conn.execute(
            "SELECT id, page_id, content, created_at, updated_at FROM wiki_ai_notes "
            "WHERE user_id = %s AND page_id = ANY(%s) ORDER BY page_id, id",
            (user_id, list(page_ids)),
        ).fetchall()
    else:
        placeholders = ",".join([ph] * len(page_ids))
        rows = conn.execute(
            f"SELECT id, page_id, content, created_at, updated_at FROM wiki_ai_notes "
            f"WHERE user_id = {ph} AND page_id IN ({placeholders}) ORDER BY page_id, id",
            (user_id, *page_ids),
        ).fetchall()
    grouped: dict[int, list[dict]] = {}
    for r in rows:
        d = dict(r)
        grouped.setdefault(int(d["page_id"]), []).append(d)
    return grouped


def assemble(rows: list[dict]) -> tuple[str, object]:
    """(joined text, latest updated_at) for a page's rows; ("", None) if none."""
    text = wn.join_rows([r["content"] for r in rows])
    stamps = [r["updated_at"] for r in rows if r["updated_at"] is not None]
    return text, (max(stamps) if stamps else None)


def load_text(conn, user_id, page_id, ph: str = "%s") -> tuple[str, object]:
    return assemble(load_rows(conn, user_id, page_id, ph))


def replace(conn, user_id, page_id, content: str, ph: str = "%s") -> str:
    """Make the page's notes `content`. Notes whose text is unchanged keep
    their row and times; new or rewritten ones are stamped now. Returns the
    joined text now stored. The caller commits."""
    old = [(r["id"], r["content"], r["created_at"], r["updated_at"]) for r in load_rows(conn, user_id, page_id, ph)]
    new_notes = wn.split_notes(content)
    keep, inserts = wn.plan_rewrite(old, new_notes)
    for row in old[keep:]:
        conn.execute(f"DELETE FROM wiki_ai_notes WHERE user_id = {ph} AND page_id = {ph} AND id = {ph}",
                     (user_id, page_id, row[0]))
    now = _now(ph)
    for text, created, updated in inserts:
        add_row(conn, user_id, page_id, text, created or now, updated or now, ph)
    return wn.join_notes(new_notes)


def add_row(conn, user_id, page_id, content: str, created_at=None, updated_at=None, ph: str = "%s") -> None:
    """Add one note at the end of the page's notes; times default to now.
    Existing rows are not touched."""
    now = _now(ph)
    conn.execute(
        f"INSERT INTO wiki_ai_notes (user_id, page_id, author, content, created_at, updated_at) "
        f"VALUES ({ph}, {ph}, 'claude', {ph}, {ph}, {ph})",
        (user_id, page_id, content, created_at or now, updated_at or now),
    )


def update_one(conn, user_id, page_id, note_id: int, content: str, ph: str = "%s") -> bool:
    """Edit one note by id, within this person's page. False if no such note."""
    cur = conn.execute(
        f"UPDATE wiki_ai_notes SET content = {ph}, updated_at = {ph} "
        f"WHERE user_id = {ph} AND page_id = {ph} AND id = {ph}",
        (content, _now(ph), user_id, page_id, note_id),
    )
    return bool(getattr(cur, "rowcount", 0))


def delete_one(conn, user_id, page_id, note_id: int, ph: str = "%s") -> bool:
    cur = conn.execute(
        f"DELETE FROM wiki_ai_notes WHERE user_id = {ph} AND page_id = {ph} AND id = {ph}",
        (user_id, page_id, note_id),
    )
    return bool(getattr(cur, "rowcount", 0))
