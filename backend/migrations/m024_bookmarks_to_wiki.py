"""
Migration 024: Move existing bookmarks into the wiki.

Each row in the bookmarks table becomes a block on the daily-note page
matching its created_at::date. Tags become [[wikilinks]] so they're
discoverable on each tag page via the regular backlinks panel.

Idempotent — bookmarks already migrated (tracked via a `migrated_at`
column we add here) are skipped on subsequent runs. The bookmarks
table is preserved as a safety net for now.
"""

from datetime import date

MIGRATION_VERSION = 24


def _block_line(url: str, title: str | None, tags: list[str]) -> str:
    label = (title or url).strip().replace("[", "(").replace("]", ")")
    line = f"[{label}]({url})"
    seen = set()
    cleaned = []
    for t in tags or []:
        t = (t or "").strip()
        if not t or t.lower() in seen:
            continue
        seen.add(t.lower())
        cleaned.append(t)
    if cleaned:
        line += " " + " ".join(f"[[{t}]]" for t in cleaned)
    return line


def migrate(conn) -> None:
    print("  Adding bookmarks.migrated_at sentinel column")
    conn.execute("""
        ALTER TABLE bookmarks
        ADD COLUMN IF NOT EXISTS migrated_at TIMESTAMP
    """)

    print("  Loading un-migrated bookmarks")
    cursor = conn.execute("""
        SELECT id, user_email, url, title, description, tags, created_at
        FROM bookmarks
        WHERE migrated_at IS NULL
        ORDER BY user_email, created_at
    """)
    rows = cursor.fetchall()
    print(f"  Found {len(rows)} bookmark(s) to migrate")

    moved = 0
    for r in rows:
        bookmark_date = r["created_at"].date() if r["created_at"] else date.today()
        page_title = bookmark_date.isoformat()

        # get-or-create the daily-note page
        page = conn.execute(
            "SELECT id FROM wiki_pages WHERE user_email = %s AND title = %s",
            (r["user_email"], page_title),
        ).fetchone()
        if not page:
            page = conn.execute(
                """
                INSERT INTO wiki_pages (user_email, title, content, mode, is_daily, created_at, updated_at)
                VALUES (%s, %s, '', 'outline', TRUE, %s, %s)
                RETURNING id
                """,
                (r["user_email"], page_title, r["created_at"], r["created_at"]),
            ).fetchone()

        # next position at the page root
        next_pos = conn.execute(
            "SELECT COALESCE(MAX(position), -1) + 1 AS p "
            "FROM wiki_blocks WHERE page_id = %s AND parent_block_id IS NULL",
            (page["id"],),
        ).fetchone()["p"]

        line = _block_line(r["url"], r["title"], list(r["tags"] or []))
        block = conn.execute(
            """
            INSERT INTO wiki_blocks (user_email, page_id, parent_block_id, position, content,
                                     created_at, updated_at)
            VALUES (%s, %s, NULL, %s, %s, %s, %s)
            RETURNING id
            """,
            (r["user_email"], page["id"], next_pos, line, r["created_at"], r["created_at"]),
        ).fetchone()

        if r["description"] and r["description"].strip():
            conn.execute(
                """
                INSERT INTO wiki_blocks (user_email, page_id, parent_block_id, position, content,
                                         created_at, updated_at)
                VALUES (%s, %s, %s, 0, %s, %s, %s)
                """,
                (r["user_email"], page["id"], block["id"], r["description"].strip(),
                 r["created_at"], r["created_at"]),
            )

        # Mark migrated so re-runs don't duplicate.
        conn.execute("UPDATE bookmarks SET migrated_at = NOW() WHERE id = %s", (r["id"],))
        moved += 1

    print(f"  Migrated {moved} bookmark(s)")

    print("  Refreshing wiki_links from new block contents")
    # Cheap & global: drop user's wiki_links rows for migrated pages and rebuild.
    # The router's per-save refresh handles incremental updates going forward.
    conn.execute("""
        WITH touched AS (
            SELECT DISTINCT page_id FROM wiki_blocks
            WHERE created_at >= NOW() - INTERVAL '1 hour'
        )
        DELETE FROM wiki_links WHERE source_page_id IN (SELECT page_id FROM touched)
    """)
    conn.execute("""
        INSERT INTO wiki_links (user_email, source_page_id, target_title)
        SELECT DISTINCT b.user_email, b.page_id,
               trim(substring(matches[1] FROM '\\[\\[([^\\[\\]\\n]+)\\]\\]'))
        FROM wiki_blocks b,
             regexp_matches(b.content, '\\[\\[([^\\[\\]\\n]+)\\]\\]', 'g') AS matches
        WHERE b.created_at >= NOW() - INTERVAL '1 hour'
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
