#!/usr/bin/env python3
"""A wikilink that differs from a page's title only in case opens that page.

Renaming "business ideas" to "Business Ideas" keeps no alias — rename skips
case-only changes, on the grounds that titles match in any case. The page
lookup didn't: it matched the title exactly, then aliases, so the leftover
[[business ideas]] link 404'd and offered to create a duplicate page.

`python backend/routers/test_wiki_title_case.py`.
"""

import contextlib
import datetime
import os
import sys

os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from backend.routers import wiki  # noqa: E402

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


PAGE = {"id": 357, "title": "Business Ideas", "content": "- one", "mode": "markdown",
        "mood": None, "is_daily": False,
        "created_at": datetime.datetime(2026, 1, 1), "updated_at": datetime.datetime(2026, 10, 8)}


class FakeConn:
    """One page titled "Business Ideas", no aliases. Answers the exact-title,
    case-insensitive-title and alias lookups the way Postgres would."""

    def __init__(self):
        self.calls = []

    def execute(self, sql, params=()):
        self.calls.append(sql)
        if "FROM wiki_aliases a" in sql or "FROM wiki_aliases WHERE page_id" in sql:
            return _Cursor([])
        if "FROM wiki_pages" in sql:
            wanted = params[1]
            if "lower(title) = lower(%s)" in sql:
                hit = PAGE["title"].lower() == wanted.lower()
            else:
                hit = PAGE["title"] == wanted
            return _Cursor([PAGE] if hit else [])
        return _Cursor([])


class _Cursor:
    def __init__(self, rows):
        self.rows = rows

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return list(self.rows)


class U:
    user_id = 1


def open_page(title):
    @contextlib.contextmanager
    def ctx():
        yield FakeConn()
    saved = wiki.get_db_context
    wiki.get_db_context = ctx
    try:
        return wiki.get_page(title, U())
    except Exception as e:  # HTTPException for a 404
        return e
    finally:
        wiki.get_db_context = saved


def test_exact_title():
    p = open_page("Business Ideas")
    check("exact title opens the page", isinstance(p, dict) and p["id"] == 357, repr(p))


def test_old_case_after_a_rename():
    p = open_page("business ideas")
    check("lower-case link opens the page", isinstance(p, dict) and p["id"] == 357, repr(p))
    check("and returns the canonical title, so the client redirects",
          isinstance(p, dict) and p["title"] == "Business Ideas")


def test_a_different_title_still_misses():
    p = open_page("business plans")
    check("an unrelated title is still a 404", getattr(p, "status_code", None) == 404, repr(p))


def _run():
    for t in (test_exact_title, test_old_case_after_a_rename, test_a_different_title_still_misses):
        print(t.__name__)
        t()
    print(f"\n{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
