#!/usr/bin/env python3
"""AI notes on wiki pages (m144), through the real MCP transport.

What has to hold:
  - Claude's notes and Alex's notes are separate sections of one page, and
    get_wiki_page returns them separately and labelled — never merged.
  - The AI-notes tools write only the AI section: Alex's text is untouched.
  - Writing a note to a page that doesn't exist creates it (same ontology:
    the note is about a concept, and the concept is a page).
  - [[links]] in AI notes are wiki links marked author=ai, and rewriting the
    AI section never deletes the human section's links.
  - Tenancy: one caller's notes are invisible and unwritable to another.

    .venv/bin/python mcp_server/test_wiki_ai_notes.py
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

import test_mcp_tenancy as T  # noqa: E402

WIKI = """
CREATE TABLE wiki_pages (
    id INTEGER PRIMARY KEY, user_id INTEGER, title TEXT, content TEXT DEFAULT '',
    mode TEXT DEFAULT 'markdown', mood TEXT, is_daily BOOLEAN DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE wiki_blocks (
    id INTEGER PRIMARY KEY, user_id INTEGER, page_id INTEGER, parent_block_id INTEGER,
    position INTEGER, content TEXT);
CREATE TABLE wiki_aliases (id INTEGER PRIMARY KEY, user_id INTEGER, page_id INTEGER, alias TEXT);
CREATE TABLE wiki_links (
    id INTEGER PRIMARY KEY, user_id INTEGER, source_page_id INTEGER, target_title TEXT,
    author TEXT NOT NULL DEFAULT 'human');
CREATE TABLE wiki_sections (
    user_id INTEGER NOT NULL, page_id INTEGER NOT NULL, author TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '', created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (page_id, author));
CREATE TABLE wiki_ai_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, page_id INTEGER NOT NULL,
    author TEXT NOT NULL DEFAULT 'claude', content TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
"""
ALPHA_HUMAN = "Started [[Alpha]] in 2022 with [[Simon]]."


class _Sqlite(T._KeepOpen):
    """The fixture's connection, with Postgres's ILIKE read as SQLite's LIKE
    (already case-insensitive for ASCII), so the existing backlink and
    listing queries run here as they do in production."""

    def execute(self, query, params=None):
        return super().execute(query.replace(" ILIKE ", " LIKE "), params)


def _fresh():
    T._clear_caller()
    conn = T._seed()
    T.D.get_db = lambda: _Sqlite(conn)  # noqa: E731
    conn.executescript(WIKI)
    conn.execute("INSERT INTO wiki_pages (id, user_id, title, content) VALUES (10, 1, 'Alpha', ?)", (ALPHA_HUMAN,))
    conn.execute("INSERT INTO wiki_links (user_id, source_page_id, target_title) VALUES (1, 10, 'Simon')")
    conn.execute("INSERT INTO wiki_aliases (user_id, page_id, alias) VALUES (1, 10, 'Alpha Notes')")
    conn.commit()
    return conn


def _ok(resp):
    assert "result" in resp, resp
    return T._payload(resp)


def _append_ai(title, note, who=T.ALICE):
    return T._call("update_wiki", {"action": "append_ai_note", "title": title, "content": note}, who)


def _set_ai(title, content, who=T.ALICE):
    return T._call("update_wiki", {"action": "set_ai_notes", "title": title, "content": content}, who)


def _get_page(title, who=T.ALICE):
    return T._call("get_wiki", {"action": "get", "title": title}, who)


def _list_pages(who=T.ALICE):
    return T._call("get_wiki", {"action": "list"}, who)


def _search(query, who=T.ALICE):
    return T._call("get_wiki", {"action": "search", "query": query}, who)


def _backlinks(title, who=T.ALICE):
    return T._call("get_wiki", {"action": "backlinks", "title": title}, who)


def test_appending_creates_the_ai_section_and_leaves_user_notes_alone():
    conn = _fresh()
    r = _ok(_append_ai("Alpha", "Notes linking [[Topic A]] and [[Topic B]].", T.ALICE))
    assert r["stored"] and not r["page_created"] and r["links"] == ["Topic A", "Topic B"], r
    page = _ok(_get_page("Alpha", T.ALICE))
    assert page["human_notes"]["rendered_markdown"] == ALPHA_HUMAN
    assert page["human_notes"]["author"] == "human" and page["ai_notes"]["author"] == "ai"
    assert "Topic A" in page["ai_notes"]["content"] and "Topic A" not in page["human_notes"]["rendered_markdown"]
    assert page["ai_notes"]["content"].startswith("**"), "each entry is dated"
    assert conn.execute("SELECT content FROM wiki_pages WHERE id = 10").fetchone()[0] == ALPHA_HUMAN


def test_a_page_without_ai_notes_says_so():
    _fresh()
    page = _ok(_get_page("Alpha", T.ALICE))
    assert page["ai_notes"] is None and page["human_notes"]["rendered_markdown"] == ALPHA_HUMAN


def test_appends_accumulate_and_set_replaces():
    _fresh()
    _append_ai("Alpha", "First.", T.ALICE)
    _append_ai("Alpha", "Second.", T.ALICE)
    notes = _ok(_get_page("Alpha", T.ALICE))["ai_notes"]["content"]
    assert notes.index("First.") < notes.index("Second."), notes
    _ok(_set_ai("Alpha", "Consolidated.", T.ALICE))
    assert _ok(_get_page("Alpha", T.ALICE))["ai_notes"]["content"] == "Consolidated."
    _ok(_set_ai("Alpha", "", T.ALICE))
    assert _ok(_get_page("Alpha", T.ALICE))["ai_notes"] is None


def test_a_note_about_a_new_concept_creates_its_page():
    conn = _fresh()
    r = _ok(_append_ai("Claude", "Alex prefers US spelling.", T.ALICE))
    assert r["stored"] and r["page_created"] and r["title"] == "Claude"
    page = _ok(_get_page("Claude", T.ALICE))
    assert page["human_notes"]["rendered_markdown"] == "" and "US spelling" in page["ai_notes"]["content"]
    assert conn.execute("SELECT mode FROM wiki_pages WHERE title = 'Claude'").fetchone()[0] == "markdown"


def test_notes_land_on_the_page_an_alias_or_other_case_names():
    conn = _fresh()
    _ok(_append_ai("alpha notes", "Via the alias.", T.ALICE))
    _ok(_append_ai("ALPHA", "Via the case.", T.ALICE))
    assert conn.execute("SELECT COUNT(*) FROM wiki_pages WHERE user_id = 1").fetchone()[0] == 1, "no duplicate page"
    notes = _ok(_get_page("Alpha", T.ALICE))["ai_notes"]["content"]
    assert "Via the alias." in notes and "Via the case." in notes


def test_ai_links_are_marked_and_never_clobber_human_links():
    conn = _fresh()
    _append_ai("Alpha", "See [[Topic A]].", T.ALICE)
    _set_ai("Alpha", "See [[Topic B]].", T.ALICE)
    rows = sorted(tuple(r) for r in conn.execute(
        "SELECT target_title, author FROM wiki_links WHERE source_page_id = 10").fetchall())
    assert rows == [("Simon", "human"), ("Topic B", "ai")], rows
    back = _ok(_backlinks("Topic B", T.ALICE))
    assert [b["author"] for b in back["backlinks"]] == ["ai"] and "Topic B" in back["backlinks"][0]["snippet"]
    human = _ok(_backlinks("Simon", T.ALICE))
    assert [b["author"] for b in human["backlinks"]] == ["human"]


def test_listing_flags_pages_with_ai_notes():
    _fresh()
    _append_ai("Claude", "x", T.ALICE)
    pages = {p["title"]: p["has_ai_notes"] for p in _ok(_list_pages(T.ALICE))["pages"]}
    assert pages == {"Alpha": False, "Claude": True}, pages


def test_bad_writes_are_refused_without_side_effects():
    conn = _fresh()
    for title, note in (("Alpha", "   "), ("", "x"), ("__supp_notes__:1", "x")):
        r = _ok(_append_ai(title, note, T.ALICE))
        assert r["stored"] is False and r["error"], ((title, note), r)
    assert conn.execute("SELECT COUNT(*) FROM wiki_sections").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM wiki_pages").fetchone()[0] == 1


def test_another_caller_can_neither_see_nor_write_these_notes():
    conn = _fresh()
    _append_ai("Alpha", "Alex's secret.", T.ALICE)
    other = T._payload(_get_page("Alpha", T.BOB))
    assert other.get("error") == "page not found", other
    r = _ok(_append_ai("Alpha", "Alice's note.", T.BOB))
    assert r["page_created"], "her Alpha is her own page"
    alex = _ok(_get_page("Alpha", T.ALICE))["ai_notes"]["content"]
    assert "Alice" not in alex
    assert conn.execute("SELECT COUNT(*) FROM wiki_pages WHERE title = 'Alpha'").fetchone()[0] == 2


def test_each_note_is_a_row_and_a_rewrite_keeps_unchanged_times():
    conn = _fresh()
    _append_ai("Alpha", "First.", T.ALICE)
    _append_ai("Alpha", "Second.", T.ALICE)
    rows = conn.execute("SELECT id, content FROM wiki_ai_notes WHERE page_id = 10 ORDER BY id").fetchall()
    assert len(rows) == 2 and "First." in rows[0][1] and "Second." in rows[1][1], [tuple(r) for r in rows]
    assert conn.execute("SELECT COUNT(*) FROM wiki_sections").fetchone()[0] == 0, "the old blob is no longer written"
    conn.execute("UPDATE wiki_ai_notes SET created_at = '2026-01-02 03:04:05' WHERE id = ?", (rows[0][0],))
    conn.execute("UPDATE wiki_ai_notes SET created_at = '2026-02-03 04:05:06' WHERE id = ?", (rows[1][0],))
    conn.commit()
    first, second = rows[0][1], rows[1][1]
    _ok(_set_ai("Alpha", f"{second}\n\n{first}\n\n**Oct 20, 2026** \u2014 New.", T.ALICE))
    got = {r[0]: r[1] for r in conn.execute("SELECT content, created_at FROM wiki_ai_notes WHERE page_id = 10")}
    assert got[first] == "2026-01-02 03:04:05" and got[second] == "2026-02-03 04:05:06", got
    assert got["**Oct 20, 2026** \u2014 New."] not in ("2026-01-02 03:04:05", "2026-02-03 04:05:06"), got
    # Search and backlinks read the rows; one hit per page, not per note.
    res = _ok(_search("e", T.ALICE))
    assert sum(1 for r in res["results"] if r["kind"] == "ai_notes") == 1, res
    assert any(p["has_ai_notes"] for p in _ok(_list_pages(T.ALICE))["pages"])


def test_an_append_inserts_one_row_and_leaves_the_others_alone():
    conn = _fresh()
    # Two undated rows (as a migrated page may have) and one dated.
    for content, created in (("Plain a.", "2026-01-01 01:00:00"), ("Plain b.", "2026-01-02 02:00:00"),
                             ("**Oct 14, 2026** \u2014 Dated.", "2026-10-14 11:00:00")):
        conn.execute("INSERT INTO wiki_ai_notes (user_id, page_id, content, created_at, updated_at) "
                     "VALUES (1, 10, ?, ?, ?)", (content, created, created))
    conn.commit()
    before = [tuple(r) for r in conn.execute("SELECT id, content, created_at, updated_at FROM wiki_ai_notes ORDER BY id")]
    r = _ok(_append_ai("Alpha", "Fresh.", T.ALICE))
    assert r["stored"], r
    after = [tuple(r) for r in conn.execute("SELECT id, content, created_at, updated_at FROM wiki_ai_notes ORDER BY id")]
    assert after[:3] == before and len(after) == 4 and "Fresh." in after[3][1], after
    text = _ok(_get_page("Alpha", T.ALICE))["ai_notes"]["content"]
    assert text.startswith("Plain a.\n\nPlain b.\n\n**Oct 14, 2026** \u2014 Dated.\n\n**"), text
    # An append over the page cap is refused and adds nothing.
    big = _ok(_append_ai("Alpha", "x" * 301, T.ALICE))
    assert big["stored"] is False and conn.execute("SELECT COUNT(*) FROM wiki_ai_notes").fetchone()[0] == 4


def _run():
    tests = [v for k, v in sorted(globals().items())
             if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  ok   {t.__name__}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"  FAIL {t.__name__}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
