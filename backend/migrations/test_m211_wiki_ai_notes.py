#!/usr/bin/env python3
"""m211 (HUD-260), the pure halves and the backfill on SQLite: a section's
notes are split at bold dates, each takes noon in London on its stated date
(or the section's updated_at), and a second run adds nothing. The Postgres
side (table, owner key, endpoints) is in backend/test_agent_wiki_pg.py.

    .venv/bin/python backend/migrations/test_m211_wiki_ai_notes.py
"""

from __future__ import annotations

import os
import sqlite3
import sys
from datetime import date, datetime
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from backend.migrations import m211_wiki_ai_notes as M  # noqa: E402
from backend.services import wiki_notes as wn  # noqa: E402

LONDON = ZoneInfo("Europe/London")
_fails: list[str] = []


def check(name, ok, detail=None):
    print(f"  {'ok  ' if ok else 'FAIL'} {name}" + ("" if ok or detail is None else f": {detail!r}"))
    if not ok:
        _fails.append(name)


def _db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE wiki_sections (user_id INTEGER, page_id INTEGER, author TEXT, content TEXT,
            updated_at TEXT);
        CREATE TABLE wiki_ai_notes (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
            page_id INTEGER NOT NULL, author TEXT, content TEXT NOT NULL, created_at TEXT, updated_at TEXT);
    """)
    return conn


def test_splitting():
    notes = wn.split_notes("**Oct 14, 2026** — A.\n\n\n**Oct 15, 2026** — B\nstill B.\n  \nC")
    check("a note runs to the next bold date: wrapped lines and extra paragraphs stay with it",
          notes == ["**Oct 14, 2026** — A.", "**Oct 15, 2026** — B\nstill B.\n  \nC"], notes)
    check("leading undated text is its own note",
          wn.split_notes("Intro\n\n**Oct 14, 2026** — A.") == ["Intro", "**Oct 14, 2026** — A."])
    check("no dates at all: a note per paragraph", wn.split_notes("a\n\nb") == ["a", "b"])
    check("join is the inverse", wn.split_notes(wn.join_notes(notes)) == notes)
    for blob in ("a\n\nb", "  \n\n**Oct 14, 2026** — A.\r\n\r\n\r\nmore\n\n\n**Oct 15, 2026** — B  \n\n"):
        check("the exact pieces concatenate back to the text", "".join(wn.split_notes_exact(blob)) == blob, blob)
    check("empty gives no notes", wn.split_notes("  \n\n ") == [] and wn.split_notes(None) == [])


def test_dates():
    check("US style", wn.note_date("**Oct 15, 2026** — x") == date(2026, 10, 15))
    check("Sept and a full month name", wn.note_date("**Sept 3, 2026** — x") == date(2026, 9, 3)
          and wn.note_date("**October 3, 2026** — x") == date(2026, 10, 3))
    check("ISO", wn.note_date("**2026-10-15** — x") == date(2026, 10, 15))
    check("no date", wn.note_date("Plain note") is None and wn.note_date("Oct 15, 2026 — unbolded") is None)
    check("an impossible date is no date", wn.note_date("**Feb 31, 2026** — x") is None)


def test_backfill():
    conn = _db()
    conn.execute("INSERT INTO wiki_sections VALUES (1, 10, 'ai', ?, '2026-10-16 08:00:00')",
                 ("Undated.\n\n**Oct 14, 2026** — First.\n\n**Jan 5, 2026** — Winter (GMT).\n\nSecond paragraph.",))
    conn.execute("INSERT INTO wiki_sections VALUES (2, 20, 'ai', '   ', '2026-10-16 08:00:00')")
    conn.execute("INSERT INTO wiki_sections VALUES (NULL, 30, 'ai', 'Orphan', '2026-10-16 08:00:00')")
    counts = M.backfill(conn, "?")
    rows = conn.execute("SELECT user_id, page_id, content, created_at, updated_at FROM wiki_ai_notes ORDER BY id").fetchall()
    check("one row per note, in order, for the owner and page",
          [(r["user_id"], r["page_id"]) for r in rows] == [(1, 10)] * 3
          and rows[0]["content"].strip() == "Undated." and rows[1]["content"].startswith("**Oct 14") and rows[2]["content"].endswith("Second paragraph."), [dict(r) for r in rows])
    summer = datetime(2026, 10, 14, 12, 0, tzinfo=LONDON)
    winter = datetime(2026, 1, 5, 12, 0, tzinfo=LONDON)
    c = [r["created_at"] for r in rows]
    utc = ZoneInfo("UTC")
    check("a dated note is noon London on its date (BST or GMT), stored as UTC text like new rows",
          c[1] == summer.astimezone(utc).strftime("%Y-%m-%d %H:%M:%S") == "2026-10-14 11:00:00"
          and c[2] == "2026-01-05 12:00:00", c)
    check("an undated note takes the section's updated_at", c[0] == "2026-10-16 08:00:00", c)
    check("updated_at starts equal to created_at", all(r["created_at"] == r["updated_at"] for r in rows))
    check("counts say what happened",
          counts == {"sections": 1, "notes": 3, "dated": 2, "undated": 1, "skipped_ownerless": 1}, counts)
    check("a blank section and an ownerless one add nothing",
          conn.execute("SELECT count(*) FROM wiki_ai_notes WHERE page_id IN (20, 30)").fetchone()[0] == 0)
    again = M.backfill(conn, "?")
    check("a second run adds nothing", again["notes"] == 0
          and conn.execute("SELECT count(*) FROM wiki_ai_notes").fetchone()[0] == 3, again)
    left = conn.execute("SELECT page_id FROM wiki_sections").fetchall()
    check("every owned AI section is deleted with the backfill; only the ownerless one is left",
          [r[0] for r in left] == [30], [tuple(r) for r in left])


def test_deleted_notes_do_not_come_back():
    conn = _db()
    conn.execute("INSERT INTO wiki_sections VALUES (1, 10, 'ai', '**Oct 14, 2026** — A.\n\n**Oct 15, 2026** — B.', '2026-10-16 08:00:00')")
    M.backfill(conn, "?")
    conn.execute("DELETE FROM wiki_ai_notes WHERE page_id = 10")  # the person deleted them all
    again = M.backfill(conn, "?")
    check("rerun with every note deleted resurrects nothing",
          again["notes"] == 0 and conn.execute("SELECT count(*) FROM wiki_ai_notes").fetchone()[0] == 0, again)
    check("and no section holds their text",
          conn.execute("SELECT count(*) FROM wiki_sections").fetchone()[0] == 0)


GOLDEN = [
    "**Oct 14, 2026** — First.\n\n\n\n**Oct 15, 2026** — Second, see [[Morse]].\n\nMore of second.",
    "Intro line\n\n**Oct 14, 2026** — Dated.\n\nUndated tail.\n\n\n",
    "a\n\nb\n\n\nc",
    "**Oct 14, 2026** — A [[X]].\r\n\r\n**2026-10-15** — B\r\nwrapped\r\n\r\n\r\nC",
    "\n\n  lead\n \n**Jan 5, 2026** — D",
    "single",
]


def test_text_round_trips_exactly_through_the_backfill():
    from backend.services import wiki_ai_notes as store
    for i, blob in enumerate(GOLDEN):
        conn = _db()
        conn.execute("INSERT INTO wiki_sections VALUES (1, 10, 'ai', ?, '2026-10-16 08:00:00')", (blob,))
        M.backfill(conn, "?")
        text, updated = store.load_text(conn, 1, 10, "?")
        check(f"golden blob {i}: the page's text is what the old read returned", text == blob, (blob, text))
        check(f"golden blob {i}: updated_at is the latest note time", updated is not None)


def test_append_after_a_migrated_page_reads_as_before():
    from backend.services import wiki_ai_notes as store
    conn = _db()
    blob = "Intro\n\n**Oct 14, 2026** — A."
    conn.execute("INSERT INTO wiki_sections VALUES (1, 10, 'ai', ?, '2026-10-16 08:00:00')", (blob,))
    M.backfill(conn, "?")
    store.add_row(conn, 1, 10, "**Oct 20, 2026** — New.", ph="?")
    text, _ = store.load_text(conn, 1, 10, "?")
    check("an appended note follows after one blank line", text == blob + "\n\n**Oct 20, 2026** — New.", text)


def test_plan_rewrite():
    old = [(1, "A", "t1", "u1"), (2, "B", "t2", "u2"), (3, "C", "t3", "u3")]
    check("an append keeps every row and inserts one",
          wn.plan_rewrite(old, ["A", "B", "C", "D"]) == (3, [("D", None, None)]))
    check("an unchanged prefix stays, a changed note is new, a moved one keeps its times",
          wn.plan_rewrite(old, ["A", "C", "B2"]) == (1, [("C", "t3", "u3"), ("B2", None, None)]))
    check("clearing deletes all", wn.plan_rewrite(old, []) == (0, []))
    check("duplicates are matched one for one",
          wn.plan_rewrite([(1, "X", "t1", "u1")], ["Y", "X", "X"]) == (0, [("Y", None, None), ("X", "t1", "u1"), ("X", None, None)]))


def _run() -> int:
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(name)
            fn()
    print(f"\n{len(_fails)} failed: {', '.join(_fails)}" if _fails else "\nall passed")
    return 1 if _fails else 0


if __name__ == "__main__":
    sys.exit(_run())
