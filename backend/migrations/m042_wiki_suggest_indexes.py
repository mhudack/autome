"""
Migration 042: trigram GIN indexes for the rest of the wiki suggest
branches.

m006 added trigrams for the universal-search columns and m040 for the
workout branch, but the popover's pages / books / spotify branches
were still doing unindexed ILIKE %x% scans on every keystroke. With
years of books + a long Spotify history that's noticeable.

Indexes:
- wiki_pages.title, wiki_aliases.alias
- books.title, books.author
- spotify_tracks.name, spotify_tracks.album_name
- spotify_artists.name

pg_trgm was enabled by m006; CREATE EXTENSION is idempotent.
"""

MIGRATION_VERSION = 42


def migrate(conn) -> None:
    conn.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")

    print("  Adding trigram GIN indexes on wiki-suggest text columns")
    for idx, table, column in [
        ("idx_wiki_pages_title_trgm",    "wiki_pages",      "title"),
        ("idx_wiki_aliases_alias_trgm",  "wiki_aliases",    "alias"),
        ("idx_books_title_trgm",         "books",           "title"),
        ("idx_books_author_trgm",        "books",           "author"),
        ("idx_spotify_tracks_name_trgm", "spotify_tracks",  "name"),
        ("idx_spotify_tracks_album_trgm","spotify_tracks",  "album_name"),
        ("idx_spotify_artists_name_trgm","spotify_artists", "name"),
    ]:
        # Tables created by feature migrations may not exist on every
        # deployment yet (e.g. fresh install); skip-on-missing keeps
        # this idempotent and tolerant of partial schemas.
        try:
            conn.execute(
                f"CREATE INDEX IF NOT EXISTS {idx} "
                f"ON {table} USING gin ({column} gin_trgm_ops)"
            )
        except Exception as e:
            print(f"    skip {idx}: {e}")
            conn.rollback()

    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
