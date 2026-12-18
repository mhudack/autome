"""
Migration 025: Move daily_diary entries into the wiki.

Adds wiki_pages.mood (so each daily note carries the user's mood for
that day) and migrates every daily_diary row into:
  * the matching daily-note wiki page (creating it if needed)
  * one top-level block per non-empty line of the entry's content
  * setting mood on the wiki page

Idempotent — daily_diary rows track a `migrated_at` timestamp so
re-runs don't duplicate. Old daily_diary rows are preserved for now;
removing the legacy table is a follow-up.
"""

from datetime import date as date_cls

MIGRATION_VERSION = 25


def migrate(conn) -> None:
    print("  Adding wiki_pages.mood")
    conn.execute("""
        ALTER TABLE wiki_pages
        ADD COLUMN IF NOT EXISTS mood VARCHAR(16)
    """)

    print("  Adding daily_diary.migrated_at sentinel")
    conn.execute("""
        ALTER TABLE daily_diary
        ADD COLUMN IF NOT EXISTS migrated_at TIMESTAMP
    """)

    print("  Loading un-migrated diary entries")
    cursor = conn.execute("""
        SELECT id, user_email, entry_date, content, mood, created_at, updated_at
        FROM daily_diary
        WHERE migrated_at IS NULL
        ORDER BY user_email, entry_date
    """)
    rows = cursor.fetchall()
    print(f"  Found {len(rows)} entries")

    moved = 0
    for r in rows:
        d: date_cls = r["entry_date"]
        title = d.isoformat()

        page = conn.execute(
            "SELECT id, mode, content, mood FROM wiki_pages WHERE user_email = %s AND title = %s",
            (r["user_email"], title),
        ).fetchone()

        if not page:
            page = conn.execute(
                """
                INSERT INTO wiki_pages (user_email, title, content, mode, is_daily, mood, created_at, updated_at)
                VALUES (%s, %s, '', 'outline', TRUE, %s, %s, %s)
                RETURNING id, mode, content, mood
                """,
                (r["user_email"], title, r["mood"], r["created_at"] or d, r["updated_at"] or d),
            ).fetchone()
        else:
            # If the page exists in markdown mode with content, promote the
            # markdown body to top-level blocks first so we don't orphan it
            # when we add diary blocks below.
            if page["mode"] == "markdown" and (page["content"] or "").strip():
                lines = [ln for ln in (page["content"] or "").splitlines() if ln.strip()]
                for i, ln in enumerate(lines):
                    conn.execute(
                        "INSERT INTO wiki_blocks (user_email, page_id, parent_block_id, position, content) "
                        "VALUES (%s, %s, NULL, %s, %s)",
                        (r["user_email"], page["id"], i, ln.lstrip("- ").strip()),
                    )
                conn.execute(
                    "UPDATE wiki_pages SET content = '', mode = 'outline' WHERE id = %s",
                    (page["id"],),
                )
            # Set mood if the page doesn't already have one.
            if r["mood"] and not page["mood"]:
                conn.execute(
                    "UPDATE wiki_pages SET mood = %s WHERE id = %s",
                    (r["mood"], page["id"]),
                )

        # Append diary content as new top-level blocks, one per non-empty line.
        diary_lines = [ln for ln in (r["content"] or "").splitlines() if ln.strip()]
        if diary_lines:
            next_pos = conn.execute(
                "SELECT COALESCE(MAX(position), -1) + 1 AS p "
                "FROM wiki_blocks WHERE page_id = %s AND parent_block_id IS NULL",
                (page["id"],),
            ).fetchone()["p"]
            for i, ln in enumerate(diary_lines):
                conn.execute(
                    """
                    INSERT INTO wiki_blocks (user_email, page_id, parent_block_id, position, content,
                                             created_at, updated_at)
                    VALUES (%s, %s, NULL, %s, %s, %s, %s)
                    """,
                    (r["user_email"], page["id"], next_pos + i, ln.strip(),
                     r["created_at"] or d, r["updated_at"] or d),
                )

        conn.execute("UPDATE daily_diary SET migrated_at = NOW() WHERE id = %s", (r["id"],))
        moved += 1

    conn.commit()
    print(f"  Migrated {moved} diary entries")
    print(f"  Migration {MIGRATION_VERSION} complete")
