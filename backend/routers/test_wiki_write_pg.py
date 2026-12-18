#!/usr/bin/env python3
"""MCP diary and wiki writes on a real Postgres (HUD-390).

mcp_server/test_wiki_write.py pins the tools on SQLite. This runs them against
a throwaway database bootstrapped from the code (so m233 is exercised), as a
non-superuser app role, where the SQL, the autocommit connection and the
timestamptz columns are the real ones:

  * append at the end, the start and under a parent; nesting; the stored
    created_at is a timestamptz holding the right UTC instant across a DST day
  * a markdown-mode page is appended to, not converted
  * an edit writes a wiki_block_revisions row with the old text
  * links from written blocks are wiki_links rows at once
  * the 24-hour cap counts writes and edits, per person
  * another person's page, parent block and block id are refused, and the
    composite keys refuse a revision for someone else's block
  * a write that fails part-way leaves nothing behind (the connection is in
    autocommit, so the tool opens its own transaction)

`WIKIW_TEST_DATABASE_URL` names a superuser login on a local throwaway
cluster (CI: the `rls` job's postgres service; locally scripts/pg-suite.sh).
Unset under ./scripts/test.sh it reports and exits 0; unset anywhere else it
fails, like test_sql_reader_rls.py.

    docker run -d --rm --name wk-pg -e POSTGRES_PASSWORD=pw -p 127.0.0.1:55443:5432 postgres:16
    WIKIW_TEST_DATABASE_URL=postgresql://postgres:pw@127.0.0.1:55443/postgres \\
        .venv/bin/python backend/routers/test_wiki_write_pg.py
    docker stop wk-pg
"""

from __future__ import annotations

import io
import json
import os
import sys
import threading
import types
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(1, str(ROOT / "mcp_server"))

URL = os.environ.get("WIKIW_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs WIKIW_TEST_DATABASE_URL; run in CI (tests.yml)")
        sys.exit(0)
    print("FAIL: WIKIW_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres; "
          "see the top of this file. (Under ./scripts/test.sh it reports and exits 0.)")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_wikiw_test"
APP_ROLE = "hh_wikiw_app"
APP_PASSWORD = "hh-wikiw-app"
_dsn = parse_dsn(URL)
if _dsn.get("host", "") not in ("localhost", "127.0.0.1", "::1") or \
        _dsn.get("hostaddr") not in (None, "127.0.0.1", "::1"):
    sys.exit("FAIL: WIKIW_TEST_DATABASE_URL must be a local throwaway cluster.")
for _var in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
    if os.environ.get(_var):
        sys.exit(f"FAIL: {_var} is set; unset it so the URL alone decides where this connects.")
APP_URL = (f"postgresql://{APP_ROLE}:{APP_PASSWORD}@{_dsn.get('host')}:{_dsn.get('port', '5432')}/{TEST_DB}")

os.environ["DATABASE_URL"] = APP_URL
os.environ.setdefault("JWT_SECRET_KEY", "wikiw-pg-test")
os.environ["USAGE_RECORDING"] = "0"
try:
    import sentry_sdk  # noqa: F401
except ImportError:  # pragma: no cover
    sys.modules["sentry_sdk"] = types.ModuleType("sentry_sdk")

A, B = 1301, 1302
LDN = ZoneInfo("Europe/London")
NY = ZoneInfo("America/New_York")
TODAY = datetime.now(LDN).date()
YDAY = TODAY - timedelta(days=1)

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:400]}"))
    if not cond:
        failures.append(name)


def _admin():
    c = psycopg2.connect(URL)
    c.autocommit = True
    return c


def _drop():
    c = _admin()
    cur = c.cursor()
    cur.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    cur.execute(f"DROP ROLE IF EXISTS {APP_ROLE}")
    c.close()


def _reset():
    _drop()
    c = _admin()
    cur = c.cursor()
    # Prod's shape: the app is not a superuser.
    cur.execute(f"CREATE ROLE {APP_ROLE} LOGIN NOSUPERUSER CREATEROLE PASSWORD %s", (APP_PASSWORD,))
    cur.execute(f"CREATE DATABASE {TEST_DB} OWNER {APP_ROLE}")
    c.close()


def _bootstrap():
    from backend import database
    log = io.StringIO()
    with redirect_stdout(log):
        database._get_pool()
    bad = [line for line in log.getvalue().splitlines() if "failed" in line.lower()]
    check("schema and migrations bootstrap as a non-superuser", not bad, bad)


def sql(q, params=None, fetch=True):
    c = psycopg2.connect(APP_URL)
    c.autocommit = True
    cur = c.cursor()
    cur.execute(q, params)
    out = cur.fetchall() if fetch and cur.description else None
    c.close()
    return out


# ─── Helpers ──────────────────────────────────────────────────────────────

A, B = 1401, 1402
CUR = [A]
D = None


def _setup_module():
    global D
    import dna_server as _D
    D = _D
    D.DATABASE_URL = APP_URL
    D._pg_conn = None
    D.current_user_id = lambda: CUR[0]
    D._local_today = lambda: date(2026, 10, 24)
    D._local_tz_name = lambda day=None: "Europe/London"


def call(tool, uid=A, **kw):
    CUR[0] = uid
    return json.loads(getattr(D, tool)(**kw))


def blocks_of(uid, title):
    return sql("SELECT b.id, b.parent_block_id, b.position, b.content, b.source, b.created_at "
               "FROM wiki_blocks b JOIN wiki_pages p ON p.id = b.page_id "
               "WHERE b.user_id = %s AND p.title = %s ORDER BY b.parent_block_id NULLS FIRST, b.position",
               (uid, title))


def test_add_start_end_and_parent():
    r = call("add_wiki_blocks", title="2026-10-24", blocks=[{"content": "B"}, {"content": "C"}])
    check("a missing daily page is created", r["stored"] and r["page_created"], r)
    row = sql("SELECT mode, is_daily FROM wiki_pages WHERE user_id = %s AND title = '2026-10-24'", (A,))[0]
    check("... as a daily outline page", tuple(row) == ("outline", True), row)
    call("add_wiki_blocks", title="2026-10-24", blocks=[{"content": "A"}], position="start")
    call("add_wiki_blocks", title="2026-10-24", blocks=[{"content": "D", "children": [{"content": "D1", "children": [{"content": "D2"}]}]}])
    top = [b[3] for b in blocks_of(A, "2026-10-24") if b[1] is None]
    check("start and end order", top == ["A", "B", "C", "D"], top)
    d = [b for b in blocks_of(A, "2026-10-24") if b[3] == "D"][0]
    r = call("add_wiki_blocks", title="2026-10-24", blocks=[{"content": "under D"}], parent_block_id=d[0])
    kids = [b[3] for b in blocks_of(A, "2026-10-24") if b[1] == d[0]]
    check("nested under a parent after its first child", kids == ["D1", "under D"], kids)
    check("source marks MCP", {b[4] for b in blocks_of(A, "2026-10-24")} == {"mcp:unknown"})


def test_time_is_a_timestamptz_instant_across_dst():
    call("add_wiki_blocks", title="2026-03-28", blocks=[{"content": "x"}], time="12:30")
    call("add_wiki_blocks", title="2026-03-29", blocks=[{"content": "y", "children": [{"content": "z"}]}], time="12:30")
    a = blocks_of(A, "2026-03-28")[0][5]
    got = [b[5] for b in blocks_of(A, "2026-03-29")]
    check("created_at is a datetime", isinstance(a, datetime), a)
    check("GMT day: 12:30 local is 12:30Z", a == datetime(2026, 3, 28, 12, 30, tzinfo=timezone.utc), a)
    check("BST day: 12:30 local is 11:30Z, children share it",
          got == [datetime(2026, 3, 29, 11, 30, tzinfo=timezone.utc)] * 2, got)
    rec = sql("SELECT recorded_at FROM wiki_blocks WHERE user_id = %s LIMIT 1", (A,))[0][0]
    check("recorded_at keeps the real write time", abs((datetime.now(timezone.utc) - rec).total_seconds()) < 600, rec)


def test_markdown_page_is_appended_not_converted():
    sql("INSERT INTO wiki_pages (user_id, title, content, mode) VALUES (%s, 'Morse', 'Old [[Topic C]].', 'markdown')",
        (A,), fetch=False)
    r = call("add_wiki_blocks", title="alpha", blocks=[{"content": "New [[Topic A]]", "children": [{"content": "kid"}]}])
    row = sql("SELECT mode, content FROM wiki_pages WHERE user_id = %s AND title = 'Morse'", (A,))[0]
    check("appended as markdown, mode unchanged", row[0] == "markdown" and row[1] == "Old [[Topic C]].\n\nNew [[Topic A]]\n- kid", row)
    links = sorted(x[0] for x in sql("SELECT l.target_title FROM wiki_links l JOIN wiki_pages p ON p.id = l.source_page_id "
                                     "WHERE p.user_id = %s AND p.title = 'Morse' AND l.author = 'human'", (A,)))
    check("links refreshed", links == ["Topic A", "Topic C"], links)
    check("no blocks created", not blocks_of(A, "Morse"), r)


def test_update_keeps_the_old_text_and_links_follow():
    call("add_wiki_blocks", title="Lunch", blocks=[{"content": "with [[Topic C]]"}])
    bid = blocks_of(A, "Lunch")[0][0]
    r = call("update_wiki_block", block_id=bid, content="with [[Topic B]]")
    check("old and new returned", r["old_content"] == "with [[Topic C]]" and r["new_content"] == "with [[Topic B]]", r)
    rev = sql("SELECT block_id, user_id, previous_content, source FROM wiki_block_revisions")
    check("a revision row holds the old text", [tuple(x) for x in rev] == [(bid, A, "with [[Topic C]]", "mcp:unknown")], rev)
    links = [x[0] for x in sql("SELECT l.target_title FROM wiki_links l JOIN wiki_pages p ON p.id = l.source_page_id "
                               "WHERE p.user_id = %s AND p.title = 'Lunch'", (A,))]
    check("links rebuilt from the new text", links == ["Topic B"], links)
    back = json.loads(D.get_wiki_backlinks("Topic B"))
    check("visible as a backlink", "Lunch" in json.dumps(back), back)


def test_another_person_is_refused_everywhere():
    mine = blocks_of(A, "Lunch")[0][0]
    check("can't edit my block", call("update_wiki_block", B, block_id=mine, content="pwn")["stored"] is False)
    check("can't nest under my block",
          call("add_wiki_blocks", B, title="Lunch", blocks=[{"content": "x"}], parent_block_id=mine)["stored"] is False)
    r = call("add_wiki_blocks", B, title="Lunch", blocks=[{"content": "hers"}])
    check("same title is her own new page", r["page_created"] and not [x for x in blocks_of(A, "Lunch") if x[3] == "hers"], r)
    try:
        sql("INSERT INTO wiki_block_revisions (block_id, user_id, previous_content) VALUES (%s, %s, 'x')", (mine, B), fetch=False)
        check("the composite key refuses a revision for another person's block", False)
    except psycopg2.errors.ForeignKeyViolation:
        check("the composite key refuses a revision for another person's block", True)


def test_cap_counts_writes_and_edits_per_person():
    old = D._WIKI_DAILY_CAP
    D._WIKI_DAILY_CAP = 4
    try:
        sql("DELETE FROM wiki_mcp_write_log", fetch=False)
        check("3 fit", call("add_wiki_blocks", title="Cap", blocks=[{"content": str(i)} for i in range(3)])["stored"])
        r = call("add_wiki_blocks", title="Cap", blocks=[{"content": "a"}, {"content": "b"}])
        check("2 more are refused", r["stored"] is False and "Daily limit" in r["error"], r)
        bid = blocks_of(A, "Cap")[0][0]
        check("an edit counts and fits", call("update_wiki_block", block_id=bid, content="e")["stored"])
        check("the next edit does not", call("update_wiki_block", block_id=bid, content="f")["stored"] is False)
        check("another person has her own allowance", call("add_wiki_blocks", B, title="Cap", blocks=[{"content": "x"}])["stored"])
    finally:
        D._WIKI_DAILY_CAP = old


def test_a_failure_part_way_leaves_nothing():
    before = sql("SELECT (SELECT count(*) FROM wiki_blocks), (SELECT count(*) FROM wiki_pages), "
                 "(SELECT count(*) FROM wiki_mcp_write_log)")[0]
    # A NUL byte in the second block is refused by Postgres after the page
    # and the first block were inserted.
    try:
        call("add_wiki_blocks", title="Half", blocks=[{"content": "fine"}, {"content": "bad\x00byte"}])
        check("the bad write raised", False)
    except Exception:
        check("the bad write raised", True)
    after = sql("SELECT (SELECT count(*) FROM wiki_blocks), (SELECT count(*) FROM wiki_pages), "
                "(SELECT count(*) FROM wiki_mcp_write_log)")[0]
    check("no page, block or log row survived", tuple(before) == tuple(after), (before, after))


def _run():
    _reset()
    try:
        _bootstrap()
        for uid in (A, B):
            sql("INSERT INTO users (id, email) VALUES (%s, %s)", (uid, f"w{uid}@wikiw.test"), fetch=False)
        _setup_module()
        for name, fn in list(globals().items()):
            if name.startswith("test_") and callable(fn):
                print(name)
                try:
                    fn()
                except Exception as e:  # noqa: BLE001
                    import traceback
                    traceback.print_exc()
                    check(f"{name} raised", False, repr(e))
    finally:
        try:
            from backend import database
            if database._pool is not None:
                database._pool.closeall()
                database._pool = None
        except Exception:
            pass
        try:
            import dna_server as _D
            if _D._pg_conn is not None:
                _D._pg_conn.close()
        except Exception:
            pass
        _drop()
    if failures:
        print(f"{len(failures)} failed")
        sys.exit(1)
    print("all passed")


if __name__ == "__main__":
    _run()
