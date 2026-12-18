"""
Migration 203: a wiki row's owner is its page's owner, enforced (HUD-240, B3).

wiki_blocks, wiki_sections, wiki_links and wiki_aliases each carry their own
user_id beside page_id, and nothing said the two agreed. Every query filters
on the caller's user_id, so a row whose owner differs from its page's was
invisible to one side and visible to the other: an alias owned by X on Y's
page resolved Y's page for X (routers/wiki._resolve_alias_to_page joins the
page without checking whose it is). With agents writing their own wikis into
the same tables (HUD-240), "same owner as the page" has to be the database's
rule, not each query's.

So:

  * wiki_pages gets UNIQUE (id, user_id), and each child gets a composite
    foreign key (page_id, user_id) -> wiki_pages (id, user_id), cascading
    on delete like the plain page_id key it sits beside;
  * wiki_blocks gets UNIQUE (id, user_id) and (parent_block_id, user_id) ->
    wiki_blocks (id, user_id): a block's parent has the same owner;
  * the child user_id columns become NOT NULL where no row is null (a NULL
    would satisfy a composite key without being checked).

Existing rows are repaired first, in the same transaction, and every count
is printed (zero included). No row is deleted except an alias that would
duplicate one its page's owner already has:

  * a page with no owner whose rows all name one person is given that
    person (unless they already have a page with that title);
  * a page that still has no owner keeps its rows, owned by nobody like the
    page (a null owner satisfies the composite key, and every query filters
    on an owner, so they stay as unreachable as they were);
  * a block, section or link whose owner differs from its page's is given
    the page's owner (it already shows on that page, and only there);
  * an alias whose owner differs from its page's is given the page's owner,
    or dropped if that owner already has the same alias;
  * a block whose parent now has another owner or page is lifted to the top
    level of its page.

Then it checks that nothing inconsistent is left and raises if anything is:
a migration that can't be applied must say so on every boot, not be
skipped by a validation error the runner swallows.

Idempotent: constraints are added only when missing.
"""

MIGRATION_VERSION = 203

LOCK_TIMEOUT = "SET LOCAL lock_timeout = '10s'"

CHILDREN = ("wiki_blocks", "wiki_sections", "wiki_links", "wiki_aliases")
PAGE_COLUMN = {"wiki_blocks": "page_id", "wiki_sections": "page_id",
               "wiki_links": "source_page_id", "wiki_aliases": "page_id"}


def _has_constraint(conn, table: str, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM pg_constraint WHERE conname = %s AND conrelid = %s::regclass",
        (name, table)).fetchone() is not None


def _count(cur) -> int:
    return getattr(cur, "rowcount", 0) or 0


# (label, query counting rows that would break a key). Zero each, or raise.
_CHECKS = tuple(
    (f"{t} rows whose owner differs from their page's",
     f"SELECT count(*) AS n FROM {t} c JOIN wiki_pages p ON p.id = c.{PAGE_COLUMN[t]} "
     f"WHERE c.user_id IS NOT NULL AND c.user_id IS DISTINCT FROM p.user_id")
    for t in CHILDREN
) + (
    ("wiki_blocks whose parent has another owner",
     "SELECT count(*) AS n FROM wiki_blocks c JOIN wiki_blocks parent ON parent.id = c.parent_block_id "
     "WHERE c.user_id IS NOT NULL AND parent.user_id IS DISTINCT FROM c.user_id"),
)


def verify(conn) -> None:
    """Raise if any row would break a key; the message lists what and how many."""
    bad = [(label, n) for label, q in _CHECKS if (n := conn.execute(q).fetchone()["n"])]
    if bad:
        raise RuntimeError("m203: wiki rows still inconsistent after repair, nothing applied: "
                           + "; ".join(f"{n} {label}" for label, n in bad))


def _repair(conn) -> dict:
    counts = {}
    # Pages with no owner whose rows all name one person, and where that
    # person has no page of the same title, become that person's.
    owners_sql = " UNION ALL ".join(
        f"SELECT {PAGE_COLUMN[t]} AS page_id, user_id FROM {t} WHERE user_id IS NOT NULL" for t in CHILDREN)
    counts["ownerless pages given their rows' one owner"] = _count(conn.execute(f"""
        UPDATE wiki_pages p SET user_id = o.owner
        FROM (SELECT page_id, min(user_id) AS owner FROM ({owners_sql}) x
              GROUP BY page_id HAVING count(DISTINCT user_id) = 1) o
        WHERE p.id = o.page_id AND p.user_id IS NULL
          AND NOT EXISTS (SELECT 1 FROM wiki_pages q WHERE q.user_id = o.owner AND q.title = p.title)"""))
    for t in CHILDREN:
        col = PAGE_COLUMN[t]
        counts[f"{t} rows on ownerless pages, kept with no owner"] = _count(conn.execute(
            f"UPDATE {t} c SET user_id = NULL FROM wiki_pages p "
            f"WHERE p.id = c.{col} AND p.user_id IS NULL AND c.user_id IS NOT NULL"))
    for t in ("wiki_blocks", "wiki_sections", "wiki_links"):
        col = PAGE_COLUMN[t]
        counts[f"{t} rows given their page's owner"] = _count(conn.execute(
            f"UPDATE {t} c SET user_id = p.user_id FROM wiki_pages p "
            f"WHERE p.id = c.{col} AND p.user_id IS NOT NULL AND c.user_id IS DISTINCT FROM p.user_id"))
    counts["wiki_aliases dropped as duplicates of the page owner's own"] = _count(conn.execute(
        "DELETE FROM wiki_aliases a USING wiki_pages p "
        "WHERE p.id = a.page_id AND p.user_id IS NOT NULL AND a.user_id IS DISTINCT FROM p.user_id "
        "AND EXISTS (SELECT 1 FROM wiki_aliases b WHERE b.user_id = p.user_id AND b.alias = a.alias "
        "AND b.id <> a.id)"))
    counts["wiki_aliases given their page's owner"] = _count(conn.execute(
        "UPDATE wiki_aliases a SET user_id = p.user_id FROM wiki_pages p "
        "WHERE p.id = a.page_id AND p.user_id IS NOT NULL AND a.user_id IS DISTINCT FROM p.user_id"))
    counts["wiki_blocks lifted from another owner's or page's parent"] = _count(conn.execute(
        "UPDATE wiki_blocks c SET parent_block_id = NULL FROM wiki_blocks parent "
        "WHERE parent.id = c.parent_block_id "
        "AND (parent.user_id IS DISTINCT FROM c.user_id OR parent.page_id <> c.page_id)"))
    return counts


def migrate(conn) -> None:
    conn.execute(LOCK_TIMEOUT)

    # ── Repair, then prove it ──
    for what, n in _repair(conn).items():
        print(f"  repaired: {n} {what}")
    verify(conn)

    # ── NOT NULL where it holds ──
    for t in ("wiki_pages",) + CHILDREN:
        nulls = conn.execute(f"SELECT count(*) AS n FROM {t} WHERE user_id IS NULL").fetchone()["n"]
        if nulls:
            # Rows nobody can reach (every query filters on user_id). New
            # rows are held to an owner by a check that skips the old ones.
            print(f"  {t}: {nulls} row(s) with no owner kept; user_id stays nullable, new rows checked")
            name = f"{t}_user_id_present"
            if not _has_constraint(conn, t, name):
                conn.execute(f"ALTER TABLE {t} ADD CONSTRAINT {name} CHECK (user_id IS NOT NULL) NOT VALID")
        else:
            conn.execute(f"ALTER TABLE {t} ALTER COLUMN user_id SET NOT NULL")

    # ── The keys ──
    if not _has_constraint(conn, "wiki_pages", "wiki_pages_id_user_key"):
        conn.execute("ALTER TABLE wiki_pages ADD CONSTRAINT wiki_pages_id_user_key UNIQUE (id, user_id)")
    if not _has_constraint(conn, "wiki_blocks", "wiki_blocks_id_user_key"):
        conn.execute("ALTER TABLE wiki_blocks ADD CONSTRAINT wiki_blocks_id_user_key UNIQUE (id, user_id)")
    for t in CHILDREN:
        name = f"{t}_page_owner_fkey"
        if not _has_constraint(conn, t, name):
            conn.execute(
                f"ALTER TABLE {t} ADD CONSTRAINT {name} FOREIGN KEY ({PAGE_COLUMN[t]}, user_id) "
                f"REFERENCES wiki_pages (id, user_id) ON DELETE CASCADE NOT VALID")
            conn.execute(f"ALTER TABLE {t} VALIDATE CONSTRAINT {name}")
    if not _has_constraint(conn, "wiki_blocks", "wiki_blocks_parent_owner_fkey"):
        conn.execute(
            "ALTER TABLE wiki_blocks ADD CONSTRAINT wiki_blocks_parent_owner_fkey "
            "FOREIGN KEY (parent_block_id, user_id) REFERENCES wiki_blocks (id, user_id) "
            "ON DELETE CASCADE NOT VALID")
        conn.execute("ALTER TABLE wiki_blocks VALIDATE CONSTRAINT wiki_blocks_parent_owner_fkey")
    conn.commit()
    print("  wiki rows now share their page's owner, by foreign key")
    print(f"  Migration {MIGRATION_VERSION} complete")
