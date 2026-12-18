#!/usr/bin/env python3
"""Alex's own diary and wiki writing over MCP (HUD-390), through the real
transport: add_wiki_blocks and update_wiki_block.

What has to hold:
  - Blocks land as normal human-notes blocks (source marks them as MCP, the
    UI never shows it), at the end or the start, nested, under a parent.
  - A missing page is created: a YYYY-MM-DD title as a daily outline page.
  - `time` is local time on the page's date, across a DST change.
  - A non-outline page gets markdown appended and is not converted.
  - [[links]] in written blocks are wiki links and backlinks at once.
  - An edit keeps the old text in wiki_block_revisions; nothing deletes.
  - Another person's pages and blocks are unreachable; size and daily caps hold.

    .venv/bin/python mcp_server/test_wiki_write.py
"""

import json
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

import test_mcp_tenancy as T  # noqa: E402
import test_wiki_ai_notes as W  # noqa: E402

EXTRA = """
ALTER TABLE wiki_blocks ADD COLUMN source TEXT;
ALTER TABLE wiki_blocks ADD COLUMN created_at TEXT;
ALTER TABLE wiki_blocks ADD COLUMN updated_at TIMESTAMP;
CREATE TABLE wiki_block_revisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, block_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
    previous_content TEXT NOT NULL, changed_at TEXT, source TEXT);
CREATE TABLE wiki_mcp_write_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, written_at TEXT, n INTEGER NOT NULL);
"""


def _fresh():
    conn = W._fresh()
    conn.executescript(EXTRA)
    conn.commit()
    return conn


def _add(args, who=T.ALICE):
    return W._ok(T._call("update_wiki", {"action": "add_blocks", **args}, who))


def _edit(block_id, content, who=T.ALICE):
    return W._ok(T._call("update_wiki", {"action": "update_block", "block_id": block_id, "content": content}, who))


def _texts(conn, page_id, parent=None):
    q = ("SELECT content FROM wiki_blocks WHERE page_id = ? AND parent_block_id IS NULL ORDER BY position"
         if parent is None else
         "SELECT content FROM wiki_blocks WHERE page_id = ? AND parent_block_id = %d ORDER BY position" % parent)
    return [r[0] for r in conn.execute(q, (page_id,))]


def _page_id(conn, title, user=1):
    return conn.execute("SELECT id FROM wiki_pages WHERE user_id = ? AND title = ?", (user, title)).fetchone()[0]


def test_append_to_an_existing_daily_page_at_the_end():
    conn = _fresh()
    conn.execute("INSERT INTO wiki_pages (id, user_id, title, mode, is_daily) VALUES (20, 1, '2026-10-24', 'outline', 1)")
    conn.execute("INSERT INTO wiki_blocks (user_id, page_id, position, content) VALUES (1, 20, 0, 'First')")
    conn.commit()
    r = _add({"title": "2026-10-24", "blocks": [{"content": "Second"}, {"content": "Third"}]})
    assert r["stored"] and not r["page_created"] and [b["content"] for b in r["blocks"]] == ["Second", "Third"], r
    assert _texts(conn, 20) == ["First", "Second", "Third"]
    assert r["url"].endswith("/wiki/2026-10-24"), r


def test_a_missing_daily_page_is_created_as_a_daily_outline():
    conn = _fresh()
    r = _add({"title": "2026-10-25", "blocks": [{"content": "Hello"}]})
    assert r["page_created"], r
    row = conn.execute("SELECT mode, is_daily FROM wiki_pages WHERE title = '2026-10-25'").fetchone()
    assert tuple(row) == ("outline", 1), tuple(row)


def test_a_missing_normal_page_is_created_as_an_outline():
    conn = _fresh()
    r = _add({"title": "Brighton", "blocks": [{"content": "Windy"}]})
    assert r["page_created"]
    row = conn.execute("SELECT mode, is_daily FROM wiki_pages WHERE title = 'Brighton'").fetchone()
    assert tuple(row) == ("outline", 0), tuple(row)


def test_blocks_are_stored_as_human_with_an_mcp_source_and_nest():
    conn = _fresh()
    r = _add({"title": "2026-10-24", "blocks": [
        {"content": "Top", "children": [{"content": "Kid", "children": [{"content": "Grandkid"}]}]}]})
    pid = _page_id(conn, "2026-10-24")
    top = r["blocks"][0]
    assert _texts(conn, pid) == ["Top"] and _texts(conn, pid, top["id"]) == ["Kid"]
    kid = top["children"][0]
    assert _texts(conn, pid, kid["id"]) == ["Grandkid"]
    sources = {row[0] for row in conn.execute("SELECT source FROM wiki_blocks WHERE page_id = ?", (pid,))}
    assert sources == {"mcp:unknown"}, sources
    page = W._ok(T._call("get_wiki", {"action": "get", "title": "2026-10-24"}, T.ALICE))
    assert "- Top" in page["human_notes"]["rendered_markdown"] and "    - Grandkid" in page["human_notes"]["rendered_markdown"]
    r = _add({"title": "x", "blocks": [{"content": "1", "children": [{"content": "2", "children": [
        {"content": "3", "children": [{"content": "5-deep... 4th level", "children": [{"content": "too deep"}]}]}]}]}]})
    assert r["stored"] is False and "levels" in r["error"], r


def test_append_under_a_parent_block_and_position_start():
    conn = _fresh()
    r = _add({"title": "Plans", "blocks": [{"content": "A"}, {"content": "B"}]})
    a, pid = r["blocks"][0]["id"], _page_id(conn, "Plans")
    _add({"title": "Plans", "blocks": [{"content": "Under A"}], "parent_block_id": a})
    _add({"title": "Plans", "blocks": [{"content": "Zero"}, {"content": "Zero b"}], "position": "start"})
    assert _texts(conn, pid) == ["Zero", "Zero b", "A", "B"], _texts(conn, pid)
    assert _texts(conn, pid, a) == ["Under A"]
    bad = _add({"title": "Plans", "blocks": [{"content": "x"}], "parent_block_id": 99999})
    assert bad["stored"] is False and "parent" in bad["error"]


def test_time_is_local_across_a_dst_change():
    conn = _fresh()
    r = _add({"title": "2026-03-28", "blocks": [{"content": "before"}], "time": "12:30"})
    assert r["recorded_at"] == "2026-03-28T12:30:00+00:00", r["recorded_at"]
    r = _add({"title": "2026-03-29", "blocks": [{"content": "after", "children": [{"content": "kid"}]}], "time": "12:30"})
    assert r["recorded_at"] == "2026-03-29T11:30:00+00:00", r["recorded_at"]
    stamps = {row[0] for row in conn.execute(
        "SELECT created_at FROM wiki_blocks WHERE page_id = ?", (_page_id(conn, "2026-03-29"),))}
    assert stamps == {"2026-03-29T11:30:00+00:00"}, "the child shares its parent's time"
    now = _add({"title": "2026-03-29", "blocks": [{"content": "now"}]})
    assert abs((datetime.fromisoformat(now["recorded_at"]) - datetime.now(timezone.utc)).total_seconds()) < 60
    assert _add({"title": "2026-03-29", "blocks": [{"content": "x"}], "time": "25:99:xx"})["stored"] is False


def test_a_non_outline_page_gets_markdown_and_is_not_converted():
    conn = _fresh()
    r = _add({"title": "Alpha", "blocks": [{"content": "Met [[Topic B]]", "children": [{"content": "kid", "children": [{"content": "grandkid"}]}]},
                                           {"content": "Next"}]})
    assert r["stored"] and r["mode"] == "markdown" and "blocks" not in r, r
    content, mode = conn.execute("SELECT content, mode FROM wiki_pages WHERE id = 10").fetchone()
    assert mode == "markdown"
    assert content == W.ALPHA_HUMAN + "\n\nMet [[Topic B]]\n- kid\n  - grandkid\n\nNext", repr(content)
    assert conn.execute("SELECT COUNT(*) FROM wiki_blocks").fetchone()[0] == 0
    assert _add({"title": "Alpha", "blocks": [{"content": "x"}], "parent_block_id": 1})["stored"] is False
    links = {x[0] for x in conn.execute("SELECT target_title FROM wiki_links WHERE source_page_id = 10 AND author = 'human'")}
    assert links == {"Alpha", "Simon", "Topic B"}, links


def test_links_in_written_blocks_show_up_as_backlinks_at_once():
    _fresh()
    _add({"title": "2026-10-24", "blocks": [{"content": "Lunch with [[Simon]] and [[Nobody Yet]]"}]})
    back = W._ok(T._call("get_wiki", {"action": "backlinks", "title": "Nobody Yet"}, T.ALICE))
    assert back["backlinks"], back
    assert "Nobody Yet" in json.dumps(back) and "2026-10-24" in json.dumps(back), back


def test_update_a_block_keeps_the_old_text_and_refreshes_links():
    conn = _fresh()
    bid = _add({"title": "2026-10-24", "blocks": [{"content": "Saw [[Simon]]"}]})["blocks"][0]["id"]
    r = _edit(bid, "Saw [[Alpha]]", T.ALICE)
    assert r["stored"] and r["old_content"] == "Saw [[Simon]]" and r["new_content"] == "Saw [[Alpha]]", r
    rev = [tuple(x) for x in conn.execute("SELECT block_id, user_id, previous_content, source FROM wiki_block_revisions")]
    assert rev == [(bid, 1, "Saw [[Simon]]", "mcp:unknown")], rev
    pid = _page_id(conn, "2026-10-24")
    links = {x[0] for x in conn.execute("SELECT target_title FROM wiki_links WHERE source_page_id = ?", (pid,))}
    assert links == {"Alpha"}, links
    assert _edit(bid, "  ", T.ALICE)["stored"] is False


def test_the_client_name_is_recorded_in_source():
    conn = _fresh()
    import backend.routers.mcp as M
    M._mcp_client[T.ALICE] = ("Claude", "1.0")
    try:
        _add({"title": "2026-10-24", "blocks": [{"content": "hi"}]})
    finally:
        M._mcp_client.pop(T.ALICE, None)
    assert conn.execute("SELECT DISTINCT source FROM wiki_blocks").fetchall()[0][0] == "mcp:Claude"


def test_there_is_no_delete_or_move_tool():
    from backend.routers.mcp import TOOLS
    assert {"get_wiki", "update_wiki"} <= set(TOOLS)
    assert not [n for n in TOOLS if "wiki" in n and any(w in n for w in ("delete", "remove", "move"))]


def test_another_person_cannot_write_to_or_edit_users_pages():
    conn = _fresh()
    mine = _add({"title": "2026-10-24", "blocks": [{"content": "Private"}]})["blocks"][0]["id"]
    # Her "Alpha" is her own new page; Alex's page 10 is untouched.
    r = _add({"title": "Alpha", "blocks": [{"content": "Hers"}]}, T.BOB)
    assert r["page_created"]
    assert conn.execute("SELECT content FROM wiki_pages WHERE id = 10").fetchone()[0] == W.ALPHA_HUMAN
    assert conn.execute("SELECT COUNT(*) FROM wiki_blocks WHERE user_id = 1 AND content = 'Hers'").fetchone()[0] == 0
    # Nesting under, or editing, his block by id is refused.
    assert _add({"title": "Hers", "blocks": [{"content": "x"}], "parent_block_id": mine}, T.BOB)["stored"] is False
    e = _edit(mine, "pwned", T.BOB)
    assert e["stored"] is False
    assert conn.execute("SELECT content FROM wiki_blocks WHERE id = ?", (mine,)).fetchone()[0] == "Private"
    assert conn.execute("SELECT COUNT(*) FROM wiki_block_revisions").fetchone()[0] == 0


def test_size_limits_and_empty_blocks_are_refused_without_side_effects():
    conn = _fresh()
    for blocks in ([{"content": "x" * 10_001}], [], [{"content": " "}], [{"content": "a"}] * 51, [{"nope": 1}]):
        r = _add({"title": "2026-10-24", "blocks": blocks})
        assert r["stored"] is False and r["error"], (blocks if len(str(blocks)) < 80 else "big", r)
    bad_type = T._call("update_wiki", {"action": "add_blocks", "title": "2026-10-24", "blocks": "nope"}, T.ALICE)
    assert bad_type["result"].get("isError") is True and "Error:" in bad_type["result"]["content"][0]["text"], bad_type
    assert _add({"title": "2026-10-24", "blocks": [{"content": "x" * 10_000}]})["stored"]
    assert _edit(1, "x" * 10_001, T.ALICE)["stored"] is False
    assert conn.execute("SELECT COUNT(*) FROM wiki_blocks").fetchone()[0] == 1


def test_the_daily_cap_is_enforced_per_person_and_counts_edits():
    import dna_server as D
    conn = _fresh()
    old = D._WIKI_DAILY_CAP
    D._WIKI_DAILY_CAP = 5
    try:
        bid = _add({"title": "A", "blocks": [{"content": "1"}, {"content": "2"}, {"content": "3"}]})["blocks"][0]["id"]
        over = _add({"title": "A", "blocks": [{"content": "4"}, {"content": "5"}, {"content": "6"}]})
        assert over["stored"] is False and "Daily limit" in over["error"], over
        assert _edit(bid, "one", T.ALICE)["stored"]
        assert _add({"title": "A", "blocks": [{"content": "4"}]})["stored"]
        assert _add({"title": "A", "blocks": [{"content": "5"}]})["stored"] is False
        assert _add({"title": "B", "blocks": [{"content": "hers"}]}, T.BOB)["stored"], "her own allowance"
        # Writes older than 24 hours stop counting.
        conn.execute("UPDATE wiki_mcp_write_log SET written_at = '2020-01-01T00:00:00+00:00' WHERE user_id = 1")
        conn.commit()
        assert _add({"title": "A", "blocks": [{"content": "6"}]})["stored"]
    finally:
        D._WIKI_DAILY_CAP = old


def test_tool_descriptions_carry_the_rules():
    import backend.routers.mcp as M
    d = M.TOOL_DESCRIPTIONS["update_wiki"]["description"]
    assert "Only call this when the user has asked" in d, d
    assert "append_ai_note" in d and "Never use it for your own memory" in d, d
    assert "first person" in d, d


def test_an_impossible_diary_date_is_not_a_daily_page():
    conn = _fresh()
    for extra in ({}, {"time": "09:00"}):
        r = _add({"title": "2026-02-31", "blocks": [{"content": "x"}], **extra})
        assert r["stored"] is False and "isn't one" in r["error"], r
    assert conn.execute("SELECT COUNT(*) FROM wiki_pages WHERE title = '2026-02-31'").fetchone()[0] == 0


def test_four_levels_is_the_limit_and_the_per_call_node_cap_holds():
    _fresh()
    deep = {"content": "1", "children": [{"content": "2", "children": [{"content": "3", "children": [{"content": "4"}]}]}]}
    assert _add({"title": "Deep", "blocks": [deep]})["stored"]
    deep["children"][0]["children"][0]["children"][0]["children"] = [{"content": "5"}]
    assert _add({"title": "Deep", "blocks": [deep]})["stored"] is False
    wide = [{"content": str(i), "children": [{"content": "k"}] * 4} for i in range(41)]
    r = _add({"title": "Wide", "blocks": wide})
    assert r["stored"] is False and "per call" in r["error"], r


def test_a_failed_write_logs_the_error_class_and_never_the_text():
    import logging
    import dna_server as D
    _fresh()
    seen = []

    class H(logging.Handler):
        def emit(self, record):
            seen.append(record.getMessage() + (record.exc_text or ""))

    h, log = H(), logging.getLogger("backend.routers.mcp")
    log.addHandler(h)
    real = D.get_db

    def boom():
        raise RuntimeError("Failing row contains (CANARY-DIARY-TEXT)")
    D.get_db = boom
    try:
        for args in ({"action": "add_blocks", "title": "2026-10-24", "blocks": [{"content": "CANARY-DIARY-TEXT"}]},
                     {"action": "update_block", "block_id": 1, "content": "CANARY-DIARY-TEXT"}):
            r = T._call("update_wiki", args, T.ALICE)
            assert "error" in r and "CANARY" not in json.dumps(r), r
    finally:
        D.get_db = real
        log.removeHandler(h)
    assert seen and not any("CANARY" in m for m in seen), seen


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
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
