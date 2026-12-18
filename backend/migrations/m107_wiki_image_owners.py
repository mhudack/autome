"""
Migration 107: wiki images get an owner.

`/wiki-images/{filename}` has required a session since the first audit closed
anonymous access, but any signed-in account could still fetch any image by
name. The reason it stopped there was real: images are stored flat, named by
content hash, with no record of which page or person they came from, so there
was nothing to check against (tenancy audit II, finding 4).

There is something to check against — it is just not in a table yet. Every
image reaches a reader through a page or a block that references its URL, and
those rows are owned. So this reads the references back out of the content and
records what it finds.

Ownership is a grant table rather than a column because storage is
content-addressed: two people pasting the same screenshot get one file on
disk, and both of them own it. `(filename, user_id)` is the key.

A file nobody references is left unattributed and therefore unreachable. That
is the right answer — an image no page points at is not something anyone is
about to open — and the count is printed rather than swallowed so the number
is visible if it looks wrong.
"""

import os
import re
from pathlib import Path

MIGRATION_VERSION = 107

# `![](/wiki-images/<sha256>.<ext>)`, and anything else pointing at the same URL
_REF = re.compile(r"wiki-images/([0-9a-fA-F]{16,64}\.[a-zA-Z0-9]{1,5})")


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS wiki_images (
            filename   TEXT NOT NULL,
            user_id    INTEGER NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (filename, user_id)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_wiki_images_user "
                 "ON wiki_images (user_id)")
    conn.commit()

    already = conn.execute("SELECT COUNT(*) AS n FROM wiki_images").fetchone()["n"]
    if already:
        print(f"  wiki_images: {already} grant(s) already recorded, skipping backfill")
        return

    grants = set()
    for table, col in (("wiki_pages", "content"), ("wiki_blocks", "content")):
        rows = conn.execute(
            f"SELECT user_id, {col} AS body FROM {table} "
            f"WHERE user_id IS NOT NULL AND {col} LIKE '%wiki-images/%'"
        ).fetchall()
        for r in rows:
            for name in _REF.findall(r["body"] or ""):
                grants.add((name.lower(), r["user_id"]))

    for name, uid in sorted(grants):
        conn.execute(
            "INSERT INTO wiki_images (filename, user_id) VALUES (%s, %s) "
            "ON CONFLICT (filename, user_id) DO NOTHING", (name, uid))
    conn.commit()

    owners = len({u for _, u in grants})
    print(f"  wiki_images: {len(grants)} grant(s) recovered from page and block "
          f"content, across {owners} owner(s)")

    # How much of what is on disk that accounts for. Directory resolution
    # matches routers/wiki.py: the volume when it exists, the checkout locally.
    upload_root = Path(os.getenv("UPLOAD_DIR", "/data/uploads"))
    default = (upload_root / "wiki-images" if upload_root.is_dir()
               else Path(__file__).resolve().parent.parent.parent / "data" / "wiki-images")
    images_dir = Path(os.getenv("WIKI_IMAGES_DIR", str(default)))
    if images_dir.is_dir():
        on_disk = {p.name.lower() for p in images_dir.iterdir() if p.is_file()}
        named = {n for n, _ in grants}
        print(f"  on disk: {len(on_disk)} file(s); "
              f"{len(on_disk & named)} referenced, "
              f"{len(on_disk - named)} unreferenced (left unreachable)")
    else:
        print(f"  on disk: {images_dir} not present here, nothing to compare")

    print(f"  Migration {MIGRATION_VERSION} complete")
