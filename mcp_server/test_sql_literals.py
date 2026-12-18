"""run_sql_query hands the caller's text to the database as written (HUD-98).

`SELECT … WHERE title ILIKE '%statin%'` failed with "list index out of
range". The scoper adds `user_id = ?` filters with params, and the reader ran
the result through ConnectionWrapper.execute, which turns every `?` into `%s`
and doubles every `%` *not followed by s* — so the `%s` of `%statin%` became
a placeholder with no param, and a literal `?` (jsonb's `?`, `?|`, `?&` too)
became one as well.

Now the scoper emits SQL for the driver it will run on, and the reader runs it
on a raw cursor:

  * Postgres: every `%` of the caller's text and of the inserted gate clauses
    doubled, the inserted filters `%s`, one per param. psycopg2's formatting
    undoes the doubling exactly, so what reaches the server is the caller's
    text plus our filters. Checked here by formatting the way psycopg2 does
    (Python's `%`, which also raises on a stray `%` or a count mismatch);
    backend/services/test_sql_reader_rls.py runs the same shapes on a real
    Postgres 16.
  * SQLite (development, FULLDNA_SQL_ALLOW_SQLITE=1): `?` placeholders, text
    untouched, run end to end here on a seeded file.

Plain Python, no pytest: `_run()` exits non-zero on any failure.
"""
import json
import os
import sqlite3
import sys
import tempfile
from contextlib import contextmanager

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dna_server as D  # noqa: E402

os.environ["FULLDNA_SQL_ALLOW_SQLITE"] = "1"
ME, THEM = 1, 2
D.set_caller_email("literals@example.com", ME)
PG_URL = "postgresql://app:app-password@db.internal:5432/fulldna"
SQLITE_URL = "sqlite:///:memory:"
SENTINEL = "<<CALLER>>"

# The cases from the issue and around it. Each: (name, sql, owned refs the
# scoper must filter, substrings that must reach the server verbatim).
CASES = [
    ("ILIKE '%statin%'",
     "SELECT food_name FROM food_log WHERE food_name ILIKE '%statin%'", 1, ["'%statin%'"]),
    ("a bare '%s'", "SELECT '%s' AS s FROM food_log", 1, ["'%s' AS s"]),
    ("'50%'", "SELECT '50%' AS pct FROM food_log", 1, ["'50%' AS pct"]),
    ("a literal '?'", "SELECT '?' AS q FROM food_log WHERE food_name <> '?'", 1, ["'?' AS q", "<> '?'"]),
    ("jsonb ?, ?| and ?&",
     "SELECT meta::jsonb ? 'a' AS a, meta::jsonb ?| array['a'] AS b, meta::jsonb ?& array['a'] AS c "
     "FROM food_log", 1, ["::jsonb ? 'a'", "?| array['a']", "?& array['a']"]),
    ("two owned tables",
     "SELECT f.food_name, r.lab_name FROM food_log f JOIN blood_test_reports r ON r.user_id = f.user_id "
     "WHERE f.food_name LIKE '%s%' AND r.lab_name LIKE '%lab'", 2, ["LIKE '%s%'", "LIKE '%lab'"]),
    ("a CTE",
     "WITH x AS (SELECT food_name FROM food_log WHERE food_name LIKE '%sleep%') "
     "SELECT * FROM x WHERE food_name <> '?'", 1, ["LIKE '%sleep%'", "<> '?'"]),
    ("comments with % and ?",
     "SELECT food_name /* 5% ? %s */ FROM food_log -- 10%s ?\nWHERE 1 = 1", 1,
     ["/* 5% ? %s */", "-- 10%s ?\n"]),
    ("a dollar-quoted string",
     "SELECT $$100% ? %s$$ AS dq, $t$%stroke%$t$ AS t FROM food_log", 1,
     ["$$100% ? %s$$", "$t$%stroke%$t$"]),
    ("an APOE-gated table",
     "SELECT title FROM dna_insights WHERE title ILIKE '%statin%' OR title = '?'", 1,
     ["ILIKE '%statin%' OR title = '?'"]),
    ("a parent-owned table",
     "SELECT biomarker_name FROM blood_test_results WHERE biomarker_name LIKE '%s'", 1,
     ["LIKE '%s'"]),
    ("no owned table at all", "SELECT '50%' AS pct, '?' AS q, '%s' AS s", 0, ["'50%' AS pct, '?' AS q, '%s' AS s"]),
]

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {str(detail)[:400]}")
        failures.append(name)


@contextmanager
def _url(url):
    old = D.DATABASE_URL
    D.DATABASE_URL = url
    try:
        yield
    finally:
        D.DATABASE_URL = old


def _as_psycopg2(sql, params):
    """What psycopg2 sends: Python %-formatting with the params' literals."""
    return sql % tuple(SENTINEL for _ in params)


# --- Postgres: the scoper's output, as psycopg2 would format it -----------

def test_postgres_shapes():
    with _url(PG_URL):
        for name, sql, refs, verbatim in CASES:
            scoped, params = D._scope_sql_tables(sql, ME)
            if scoped is None:
                check(f"pg {name}: scoped", False, params)
                continue
            check(f"pg {name}: one param per owned reference, all the caller",
                  params == [ME] * refs, params)
            try:
                sent = _as_psycopg2(scoped, params)
            except (TypeError, ValueError, IndexError) as e:
                check(f"pg {name}: formats", False, f"{type(e).__name__}: {e} :: {scoped}")
                continue
            check(f"pg {name}: every param binds one of our filters",
                  sent.count(f"user_id = {SENTINEL}") == refs, sent)
            for piece in verbatim:
                check(f"pg {name}: {piece!r} reaches the server as written", piece in sent, sent)
            check(f"pg {name}: no `?` became a placeholder", sent.count("?") == sql.count("?"), sent)


def test_postgres_gate_clause_is_escaped_and_intact():
    """The APOE gate's own LIKE patterns are doubled with the rest, so the
    clause the server evaluates is SQL_GATED's, byte for byte."""
    with _url(PG_URL):
        scoped, params = D._scope_sql_tables("SELECT title FROM dna_insights", ME)
    sent = _as_psycopg2(scoped, params)
    gate = D._SQL_GATED["dna_insights"][0]
    check("pg gate: clause present verbatim after formatting", gate in sent, sent[:300])
    check("pg gate: hh_topic_shown still guards it", "public.hh_topic_shown('apoe')" in sent, sent[:300])
    check("pg gate: schema-qualified", "FROM public.dna_insights WHERE user_id = " in sent, sent[:300])


def test_postgres_refusals_unchanged():
    with _url(PG_URL):
        for sql, why in (("SELECT * FROM oauth_tokens WHERE x LIKE '%s'", "credentials"),
                         ('SELECT * FROM "food_log" WHERE x = \'?\'', "quoted"),
                         ("SELECT * FROM mystery_table WHERE x LIKE '%statin%'", "not a table")):
            scoped, err = D._scope_sql_tables(sql, ME)
            check(f"pg refusal still refuses: {why}", scoped is None and why in err, (scoped, err))


def test_postgres_reader_runs_on_a_raw_cursor_with_params():
    """_run_as_reader passes the scoper's SQL to the cursor untouched and
    always with a param list — psycopg2 skips formatting for None, which
    would send `%%` to the server."""
    seen = []

    class Cur:
        description = [("x",)]

        def execute(self, sql, params=None):
            seen.append((sql, params))
            _as_psycopg2(sql, params)  # raises like psycopg2 on a mismatch

        def fetchall(self):
            return [{"x": 1}]

        def fetchone(self):
            return {"n": 7}

    class Conn:
        def cursor(self, cursor_factory=None):
            return Cur()

        def rollback(self):
            pass

    @contextmanager
    def fake_reader(user_id):
        yield Conn()

    real = D._reader_for
    D._reader_for = fake_reader
    try:
        with _url(PG_URL):
            for sql in ("SELECT '50%' AS pct", "SELECT food_name FROM food_log WHERE food_name ILIKE '%statin%'"):
                scoped, params = D._scope_sql_tables(sql, ME)
                D._run_as_reader(scoped, params, ME)
                check(f"raw cursor got the scoper's SQL unchanged: {sql[:40]}", seen[-1][0] == scoped, seen[-1])
                check(f"params passed as a list: {sql[:40]}", isinstance(seen[-1][1], list), seen[-1])
            out = json.loads(D.run_sql_query("SELECT food_name FROM food_log WHERE food_name ILIKE '%stroke%'"))
            check("run_sql_query with '%stroke%' on the reader path", out["rows"] == [{"x": 1}], out)
            counts = D._count_rows(["dna_insights", "food_log"], ME)
            check("_count_rows runs the scoper's SQL on the raw cursor too (the gate's % intact)",
                  counts == {"dna_insights": 7, "food_log": 7} and all(p == [ME] for _, p in seen[-2:]),
                  (counts, seen[-2:]))
    finally:
        D._reader_for = real


# --- SQLite: the development path, end to end -----------------------------

def _seed(preference='"show"'):
    path = os.path.join(tempfile.mkdtemp(), "t.db")

    def connect():
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        # The APOE text conditions call Postgres' regexp_like/regexp_replace.
        from backend.services.disclosure import sqlite_functions
        return sqlite_functions(conn)

    c = connect()
    c.executescript("""
        CREATE TABLE food_log (id INTEGER PRIMARY KEY, user_id INTEGER, food_name TEXT, meta TEXT);
        CREATE TABLE blood_test_reports (id INTEGER PRIMARY KEY, user_id INTEGER, lab_name TEXT);
        CREATE TABLE blood_test_results (id INTEGER PRIMARY KEY, report_id INTEGER, biomarker_name TEXT);
        CREATE TABLE dna_insights (id INTEGER PRIMARY KEY, user_id INTEGER, title TEXT, verdict TEXT,
            body TEXT, action TEXT, sources TEXT, summary TEXT, technical_detail TEXT,
            what_would_change TEXT, data_refs TEXT, apoe_disclosure_at_generation TEXT);
        CREATE TABLE user_preferences (user_id INTEGER, key TEXT, value TEXT, updated_at TEXT);
    """)
    for uid, tag in ((ME, "me"), (THEM, "them")):
        c.execute("INSERT INTO food_log (user_id, food_name, meta) VALUES (?, ?, '{}')", (uid, f"{tag} statins"))
        c.execute("INSERT INTO food_log (user_id, food_name, meta) VALUES (?, ?, '{}')", (uid, f"{tag} 50% rye?"))
        c.execute("INSERT INTO blood_test_reports (id, user_id, lab_name) VALUES (?, ?, ?)", (uid, uid, f"{tag} lab"))
        c.execute("INSERT INTO blood_test_results (report_id, biomarker_name) VALUES (?, ?)", (uid, f"{tag}s"))
        c.execute("INSERT INTO dna_insights (user_id, title) VALUES (?, ?)", (uid, f"{tag} statin response"))
        c.execute("INSERT INTO dna_insights (user_id, title) VALUES (?, ?)", (uid, f"{tag} APOE e4 and Alzheimer's"))
    if preference:
        c.execute("INSERT INTO user_preferences VALUES (?, 'genome.apoe_disclosure', ?, NULL)", (ME, preference))
    c.commit()
    c.close()
    D.get_db = connect


def _rows(sql):
    out = D.run_sql_query(sql)
    try:
        return json.loads(out)["rows"]
    except Exception:
        return out


def test_sqlite_end_to_end():
    with _url(SQLITE_URL):
        _seed()
        # SQLite has no jsonb operators or dollar quotes; the rest run as is.
        for name, sql, refs, _ in CASES:
            if "jsonb" in sql or "$" in sql:
                continue
            scoped, params = D._scope_sql_tables(sql.replace("ILIKE", "LIKE"), ME)
            check(f"sqlite {name}: `?` placeholders, one per owned reference",
                  params == [ME] * refs and scoped.count("user_id = ?") == refs, (scoped, params))

        check("sqlite '%statin%': my row only",
              _rows("SELECT food_name FROM food_log WHERE food_name LIKE '%statin%'") == [{"food_name": "me statins"}])
        check("sqlite '%s', '50%', '?' come back as written",
              _rows("SELECT '%s' AS s, '50%' AS pct, '?' AS q FROM food_log WHERE food_name LIKE '%50%%'")
              == [{"s": "%s", "pct": "50%", "q": "?"}])
        check("sqlite two owned tables: only mine",
              _rows("SELECT f.food_name, r.lab_name FROM food_log f JOIN blood_test_reports r "
                    "ON r.user_id = f.user_id WHERE f.food_name LIKE '%s%' AND r.lab_name LIKE '%lab'")
              == [{"food_name": "me statins", "lab_name": "me lab"}])
        check("sqlite CTE + comments with % and ?: mine",
              _rows("WITH x AS (SELECT food_name FROM food_log /* 5% ? %s */ WHERE food_name LIKE '%?') "
                    "SELECT * FROM x -- 10%s ?\n") == [{"food_name": "me 50% rye?"}])
        check("sqlite parent-owned with '%s': mine",
              _rows("SELECT biomarker_name FROM blood_test_results WHERE biomarker_name LIKE '%s'")
              == [{"biomarker_name": "mes"}])
        check("sqlite gated table, shown: both of my insights",
              _rows("SELECT title FROM dna_insights WHERE title LIKE '%s%' ORDER BY id")
              == [{"title": "me statin response"}, {"title": "me APOE e4 and Alzheimer's"}])

        _seed(preference=None)  # APOE not chosen: hidden
        check("sqlite gated table, hidden: the APOE insight is gone, the statin one is there",
              _rows("SELECT title FROM dna_insights WHERE title LIKE '%s%' OR title = '?' ORDER BY id")
              == [{"title": "me statin response"}])


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        print(t.__name__)
        try:
            t()
        except Exception as e:  # a crash is a failure, not a skip
            import traceback
            traceback.print_exc()
            failures.append(f"{t.__name__} raised {type(e).__name__}: {e}")
    print(f"\n{len(failures)} failed" if failures else "\nall passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
