#!/usr/bin/env python3
"""The wiki arm of CMD+K search: a page named for the thing comes first.

Searching "Alice" returned ten daily notes and not the Alice Example
page. Every block mention scored a flat 0.55; the title scored its trigram
similarity, ~0.4 for a longer name; the top ten were all mentions and the
page was cut. Aliases weren't searched at all.

Now a name match (title or alias) is tiered — exact, prefix, word prefix,
substring — and every tier sits above any body match. Checked against a fake
connection.
"""

import os
import sys

os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from backend.routers import search  # noqa: E402

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


class FakeConn:
    """Answers the three wiki queries by what they read."""

    def __init__(self, named=(), content=(), blocks=()):
        self.calls = []
        self.named, self.content, self.blocks = list(named), list(content), list(blocks)

    def execute(self, sql, params=()):
        self.calls.append((sql, tuple(params)))
        if "wiki_aliases" in sql:
            rows = self.named
        elif "FROM wiki_blocks" in sql:
            rows = self.blocks
        else:
            rows = self.content
        return _Cursor(rows)


class _Cursor:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return list(self.rows)


def page(pid, title, is_daily=False, content="", alias=None):
    return {"id": pid, "title": title, "is_daily": is_daily, "content": content, "alias": alias}


def daily_mentions(n, who):
    return [{"page_id": 100 + i, "title": f"2026-09-{i + 1:02d}", "is_daily": True,
             "content": f"Dinner with [[{who}]]."} for i in range(n)]


def test_title_tiers():
    ts = search._title_score
    check("exact", ts("alice", "Alice") == 1.0)
    check("prefix", ts("Alice", "Alice Example") == 0.95)
    check("word prefix", ts("ex", "Alice Example") == 0.9)
    check("substring", ts("lic", "Alice Example") == 0.8)
    check("no match", ts("sam", "Alice Example") is None)
    check("every tier beats a body match",
          min(ts("lic", "Alice"), 0.8) > search._WIKI_BODY > search._WIKI_DAILY_BODY)


def test_the_named_page_beats_the_daily_notes_that_mention_it():
    conn = FakeConn(named=[page(1, "Alice Example")], blocks=daily_mentions(20, "Alice"))
    r = search._search_wiki(conn, "1", "Alice", 10)
    check("the page is in the results", any(x.title == "Alice Example" for x in r))
    check("and first", r and r[0].title == "Alice Example", [x.title for x in r[:3]])
    check("the limit still holds", len(r) == 10)


def test_an_alias_counts_as_the_name():
    conn = FakeConn(named=[page(1, "Alice Example", alias="Alice")],
                    blocks=daily_mentions(5, "Alice"))
    r = search._search_wiki(conn, "1", "alice", 10)
    check("exact alias scores as exact", r[0].title == "Alice Example" and r[0].relevance == 1.0)


def test_a_page_found_twice_appears_once_at_its_best():
    conn = FakeConn(named=[page(1, "Atlas")],
                    blocks=[{"page_id": 1, "title": "Atlas", "is_daily": False, "content": "Atlas is a sample project."}])
    r = search._search_wiki(conn, "1", "Atlas", 10)
    check("one result", len(r) == 1)
    check("at the title score", r[0].relevance == 1.0)
    check("the block fills an empty snippet", r[0].snippet == "Atlas is a sample project.")


def test_a_written_page_outranks_a_daily_note_on_body_alone():
    conn = FakeConn(blocks=daily_mentions(1, "gardening") +
                    [{"page_id": 7, "title": "plants", "is_daily": False, "content": "[[gardening]] loops"}])
    r = search._search_wiki(conn, "1", "gardening", 10)
    check("plants first", r[0].title == "plants", [x.title for x in r])


def test_the_owner_slot_holds_the_owner():
    conn = FakeConn()
    search._search_wiki(conn, "1", "x", 10)
    for sql, params in conn.calls:
        before = sql.split("%s")[:-1]
        for text, value in zip(before, params):
            if text.rstrip().endswith("user_id ="):
                check("owner bound to the user id", value == "1", repr(value))
        check("every %s has a value", sql.count("%s") == len(params))


def _run():
    for t in (test_title_tiers, test_the_named_page_beats_the_daily_notes_that_mention_it,
              test_an_alias_counts_as_the_name, test_a_page_found_twice_appears_once_at_its_best,
              test_a_written_page_outranks_a_daily_note_on_body_alone,
              test_the_owner_slot_holds_the_owner):
        print(t.__name__)
        t()
    print(f"\n{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
