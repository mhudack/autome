"""Regression tests for run_sql_query's read-only enforcement and for the
Postgres connection wrapper's transaction methods.

Two bugs live here:

  * run_sql_query blocklisted the substring "create"/"update"/..., so it
    refused any query mentioning created_at and still allowed writes that a
    keyword scan can't see (data-modifying CTEs, a second statement).
  * PostgresConnectionWrapper had no commit(), so every write tool raised
    AttributeError after its INSERT had already landed.

Pure-stdlib: `python mcp_server/test_sql_safety.py` (also pytest-discoverable).
"""

import json
import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dna_server as D  # noqa: E402

# run_sql_query reads its caller from a ContextVar the transport sets, and
# raises without one — there is no transport here, so bind one for the file.
# It is also whose rows the tool now scopes itself to.
# run_sql_query picks its path by DATABASE_URL: postgres runs as the caller's
# reader role behind RLS (sql_reader), anything else runs read-only on
# get_db(). These tests are about the shape of a statement, so they take the
# get_db() path, which _seed() stubs, whatever the environment says (CI sets
# an unreachable postgres URL on purpose). HUD-83.
D.DATABASE_URL = "sqlite:///:memory:"
# The SQLite path is a development opt-in, refused without it (HUD-101);
# scripts/test.sh sets it, and so does this file, so it runs on its own too.
os.environ["FULLDNA_SQL_ALLOW_SQLITE"] = "1"

ME = "alice@example.com"
ME_ID = 1
D.set_caller_email(ME, ME_ID)


def _seed():
    """Return a connect() factory. On a file, not :memory:, because the tools
    close the connection they were handed — exactly as they do in production,
    where get_db() opens a fresh one per call."""
    path = os.path.join(tempfile.mkdtemp(), "t.db")

    def connect():
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        return conn

    # These tests are about the shape of a statement — comments, literals,
    # CTEs, column names that read like DDL — not about whose rows come back.
    # `notes` stands in for any ordinary table, so register it as shared;
    # without that the scoper now refuses it, which is the correct answer to
    # a table it has never heard of and a different test's business.
    D._SQL_SHARED_TABLES.add("notes")

    seed = connect()
    seed.executescript(
        """
        CREATE TABLE notes (
            id INTEGER PRIMARY KEY, body TEXT, created_at TEXT, updated_at TEXT);
        INSERT INTO notes VALUES (1, 'please update the dose', '2026-01-01', '2026-02-01');
        INSERT INTO notes VALUES (2, 'ordinary note', '2026-03-01', '2026-03-02');
        -- These tests are about statement shape: the caller sees APOE, so
        -- the HUD-66 gate adds nothing (mcp_server/test_apoe_preference.py
        -- covers the gate).
        CREATE TABLE user_preferences (user_id INTEGER, key TEXT, value TEXT, updated_at TEXT);
        INSERT INTO user_preferences VALUES (1, 'genome.apoe_disclosure', '"show"', NULL);
        """
    )
    seed.commit()
    seed.close()
    D.get_db = connect  # tools call get_db() internally
    return connect


def _count(connect):
    conn = connect()
    try:
        return conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
    finally:
        conn.close()


# --- the false negatives: reads that the blocklist used to refuse ---------

def test_created_at_is_a_column_not_a_ddl():
    _seed()
    out = json.loads(D.run_sql_query("SELECT id, created_at FROM notes ORDER BY id"))
    assert out["row_count"] == 2
    assert out["rows"][0]["created_at"] == "2026-01-01"


def test_updated_at_is_a_column_not_a_write():
    _seed()
    out = json.loads(D.run_sql_query("SELECT MAX(updated_at) AS last FROM notes"))
    assert out["rows"][0]["last"] == "2026-03-02"


def test_literal_containing_a_keyword_is_content():
    _seed()
    out = json.loads(D.run_sql_query("SELECT id FROM notes WHERE body LIKE '%update%'"))
    assert out["row_count"] == 1 and out["rows"][0]["id"] == 1


def test_cte_read_is_allowed():
    _seed()
    out = json.loads(D.run_sql_query(
        "WITH recent AS (SELECT * FROM notes WHERE id > 1) SELECT COUNT(*) AS n FROM recent"))
    assert out["rows"][0]["n"] == 1


def test_leading_comment_and_trailing_semicolon():
    _seed()
    out = json.loads(D.run_sql_query("-- how many?\nSELECT COUNT(*) AS n FROM notes;"))
    assert out["rows"][0]["n"] == 2


# --- the false positives: writes that used to get through -----------------

def test_plain_write_is_refused():
    connect = _seed()
    assert D.run_sql_query("INSERT INTO notes (body) VALUES ('x')").startswith("Error:")
    assert _count(connect) == 2


def test_data_modifying_cte_is_refused():
    """Opens with WITH, so the old first-word check passed it. SQLite has no
    data-modifying CTE and rejects this as syntax; on Postgres the READ ONLY
    transaction is what refuses it. Either way nothing is deleted."""
    connect = _seed()
    out = D.run_sql_query(
        "WITH gone AS (DELETE FROM notes WHERE id = 1 RETURNING id) SELECT * FROM gone")
    assert "rror" in out, out
    assert _count(connect) == 2


def test_authorizer_denies_a_write_the_shape_check_let_through():
    """The second line of defence, exercised directly: the shape check only
    reads the first word, so the database has to be the thing that says no."""
    connect = _seed()
    conn = connect()
    try:
        with D._read_only(conn):
            denied = False
            try:
                conn.execute("INSERT INTO notes (body) VALUES ('x')")
            except sqlite3.DatabaseError:
                denied = True
            assert denied, "authorizer let a write through"
    finally:
        conn.close()
    assert _count(connect) == 2


def test_second_statement_is_refused():
    connect = _seed()
    out = D.run_sql_query("SELECT 1; DELETE FROM notes")
    assert out.startswith("Error:") and "one statement" in out
    assert _count(connect) == 2


def test_semicolon_inside_a_literal_is_not_a_second_statement():
    _seed()
    out = json.loads(D.run_sql_query("SELECT 'a;b' AS s"))
    assert out["rows"][0]["s"] == "a;b"


def test_authorizer_is_released_after_the_query():
    """A read must not leave the connection read-only for the writers."""
    connect = _seed()
    conn = connect()
    try:
        with D._read_only(conn):
            conn.execute("SELECT COUNT(*) FROM notes").fetchone()
        conn.execute("INSERT INTO notes (body) VALUES ('written after')")
        conn.commit()
    finally:
        conn.close()
    assert _count(connect) == 3


# --- the wrapper's missing commit() ---------------------------------------

class _FakeCursor:
    def __init__(self, conn):
        self._conn = conn
        self.description = None

    def execute(self, query, params=None):
        self._conn.statements.append(query)

    def close(self):
        pass


class _FakePgConn:
    """Just enough psycopg2 connection to exercise the wrapper's own logic."""

    def __init__(self):
        self.autocommit = True
        self.closed = False
        self.commits = 0
        self.rollbacks = 0
        self.statements = []

    def cursor(self, cursor_factory=None):
        return _FakeCursor(self)

    def commit(self):
        assert not self.autocommit, "commit() inside autocommit is a no-op, don't call it"
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


def test_commit_exists_and_is_a_noop_under_autocommit():
    """The bug: no commit() at all, so writes raised AttributeError."""
    raw = _FakePgConn()
    wrapper = D.PostgresConnectionWrapper(raw)
    wrapper.commit()          # used to be AttributeError
    wrapper.rollback()
    assert raw.commits == 0 and raw.rollbacks == 0


def test_transaction_commits_once_and_restores_autocommit():
    raw = _FakePgConn()
    wrapper = D.PostgresConnectionWrapper(raw)
    with D._write_transaction(wrapper):
        pass
    assert raw.commits == 1 and raw.rollbacks == 0
    assert raw.autocommit is True


def test_transaction_rolls_back_and_restores_autocommit():
    raw = _FakePgConn()
    wrapper = D.PostgresConnectionWrapper(raw)
    try:
        with D._write_transaction(wrapper):
            raise RuntimeError("a set failed")
    except RuntimeError:
        pass
    assert raw.commits == 0 and raw.rollbacks == 1
    assert raw.autocommit is True


def test_readonly_opens_a_read_only_transaction_and_cleans_up():
    raw = _FakePgConn()
    wrapper = D.PostgresConnectionWrapper(raw)
    with D._read_only(wrapper):
        pass
    assert "SET TRANSACTION READ ONLY" in raw.statements
    assert any("statement_timeout" in s for s in raw.statements)
    assert raw.rollbacks == 1          # the read transaction is ended
    assert raw.autocommit is True      # and autocommit restored


def test_readonly_restores_autocommit_when_the_query_raises():
    raw = _FakePgConn()
    wrapper = D.PostgresConnectionWrapper(raw)
    try:
        with D._read_only(wrapper):
            raise RuntimeError("syntax error at or near")
    except RuntimeError:
        pass
    assert raw.autocommit is True


# --- shape checks in isolation -------------------------------------------

def test_shape_errors():
    assert D._read_shape_error("SELECT 1") is None
    assert D._read_shape_error("  with x as (select 1) select * from x") is None
    assert D._read_shape_error("VALUES (1), (2)") is None
    assert D._read_shape_error("") is not None
    assert D._read_shape_error("DROP TABLE notes") is not None
    assert D._read_shape_error("/* c */ UPDATE notes SET body = 'x'") is not None
    assert D._read_shape_error("SELECT 1 -- ; DELETE FROM notes") is None


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  ok   {t.__name__}")
        except Exception as e:
            failed += 1
            print(f"  FAIL {t.__name__}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


# ─── What run_sql_query may read, and whose rows (tenancy audit, finding 2) ──
#
# The write guard was the only guard. The tool could read any table, so
# `SELECT user_email, access_token, refresh_token FROM oauth_tokens` handed
# over live Oura and Withings credentials — reaching data that isn't even in
# this database.

_SHAPE_DB = None


def _scope(sql):
    # run_sql_query scopes by person id now, not by address. On a seeded
    # database, so the APOE gate reads Alex's "show" (HUD-66).
    global _SHAPE_DB
    if _SHAPE_DB is None:
        _SHAPE_DB = _seed()
    D.get_db = _SHAPE_DB
    return D._scope_sql_tables(sql, ME_ID)


def test_credential_tables_are_refused():
    for table in ("oauth_tokens", "oauth_clients", "mcp_tokens", "users",
                  "user_sessions", "spotify_tokens", "oauth_refresh_tokens"):
        sql, err = _scope(f"SELECT * FROM {table}")
        assert sql is None, f"{table} was not refused"
        assert table in err


def test_an_owned_table_is_filtered_before_the_query_sees_it():
    sql, params = _scope("SELECT * FROM food_log WHERE meal = 'lunch'")
    assert "FROM (SELECT * FROM food_log WHERE user_id = ?)" in sql
    assert params == [ME_ID]


def test_the_callers_own_where_cannot_widen_it():
    """The reason the filter goes at the table reference and not onto the
    caller's WHERE: they write the WHERE."""
    sql, params = _scope("SELECT * FROM food_log f WHERE f.id > 0 OR 1=1")
    assert "(SELECT * FROM food_log WHERE user_id = ?) f" in sql
    # The scope is inside the subquery, above their OR.
    assert sql.index("user_id = ?") < sql.index("OR 1=1")


def test_an_alias_is_kept_and_a_missing_one_supplied():
    aliased, _ = _scope("SELECT * FROM food_log f")
    assert aliased.rstrip().endswith(") f")
    bare, _ = _scope("SELECT * FROM food_log")
    assert bare.rstrip().endswith(") AS food_log")


def test_a_table_owned_through_its_parent_reaches_the_parent():
    sql, params = _scope("SELECT COUNT(*) FROM blood_test_results WHERE flag = 'H'")
    assert "report_id IN (SELECT id FROM blood_test_reports WHERE user_id = ?)" in sql
    assert params == [ME_ID]


def test_reference_data_is_left_alone():
    sql, params = _scope("SELECT COUNT(*) FROM snpedia_annotations")
    assert sql == "SELECT COUNT(*) FROM snpedia_annotations"
    assert params == []


def test_a_join_scopes_only_the_owned_side():
    sql, params = _scope(
        "SELECT * FROM variants v JOIN snpedia_annotations s ON v.rsid = s.rsid")
    assert "(SELECT * FROM variants WHERE user_id = ?) v" in sql
    assert "JOIN snpedia_annotations s" in sql
    assert len(params) == 1


def test_a_cte_name_is_not_mistaken_for_a_table():
    sql, params = _scope("WITH recent AS (SELECT * FROM food_log) SELECT * FROM recent")
    assert params == [ME_ID]          # the real table inside the CTE, once
    assert "FROM (SELECT * FROM recent" not in sql


def test_every_owned_reference_gets_its_own_filter():
    sql, params = _scope(
        "SELECT * FROM food_log a JOIN food_goals b ON a.user_email = b.user_email")
    assert params == [ME_ID, ME_ID]
    assert sql.count("user_id = ?") == 2


def test_a_denied_table_is_refused_even_when_joined_to_a_legal_one():
    sql, err = _scope("SELECT * FROM food_log f JOIN oauth_tokens t ON 1=1")
    assert sql is None and "oauth_tokens" in err


# ─── A literal % in SQL, once params are passed ──────────────────────────
#
# psycopg2 does printf-style substitution the moment params are given, so
# every literal % in the statement becomes a format character. Nothing had
# params AND a literal % until the tenancy fixes added user filters
# everywhere — then `LIKE '%athogenic%'` started raising IndexError and
# run_sql_query rejected every LIKE anyone wrote.

def _pg_render(query, params):
    """What PostgresConnectionWrapper hands psycopg2."""
    import re as _re
    query = query.replace("?", "%s")
    query = query.replace("rowid %", "(id) %")
    if params:
        query = _re.sub(r"%(?!s)", "%%", query)
    return query


def test_a_like_pattern_survives_being_parameterised():
    out = _pg_render("SELECT * FROM v WHERE user_id = ? AND c LIKE '%athogenic%'",
                     ["me"])
    assert "%%athogenic%%" in out          # literal, escaped
    assert out.count("%s") == 1            # exactly one placeholder
    assert out % tuple(["'me'"]) == \
        "SELECT * FROM v WHERE user_id = 'me' AND c LIKE '%athogenic%'"


def test_modulo_survives_too():
    out = _pg_render("SELECT * FROM t WHERE user_id = ? AND rowid % ? = 0", ["me", 5])
    assert out.count("%s") == 2
    assert (out % ("'me'", 5)) == "SELECT * FROM t WHERE user_id = 'me' AND (id) % 5 = 0"


def test_nothing_is_escaped_without_params():
    """A query with no params is sent verbatim, so escaping would put a
    literal %% into the SQL."""
    out = _pg_render("SELECT * FROM t WHERE c LIKE '%x%'", [])
    assert out == "SELECT * FROM t WHERE c LIKE '%x%'"


def test_a_user_written_like_reaches_the_database_intact():
    sql, params = _scope("SELECT * FROM food_log WHERE food_name LIKE '%coffee%'")
    rendered = _pg_render(sql, params)
    assert rendered.count("%s") == 1
    assert "'%%coffee%%'" in rendered


def test_a_table_the_scoper_has_never_heard_of_is_refused():
    """The default for an unlisted table is "no", not "everyone's".

    It used to be the opposite — an unrecognised name was assumed to be
    shared reference data and returned unscoped. Three tables walked through
    that: `user_identities`, which holds every account's address and Google
    subject, and the two genome materialized views. None of them existed when
    the allowlist was written, which is the whole problem with a hand-kept
    allowlist that fails open.
    """
    _seed()
    out = D.run_sql_query("SELECT * FROM some_table_added_next_year")
    assert "not a table this tool knows how to scope" in out, out


def test_the_identity_table_is_refused_outright():
    _seed()
    out = D.run_sql_query("SELECT email FROM user_identities")
    assert "credentials or session state" in out, out


def test_the_genome_matviews_are_scoped_not_shared():
    """Both carry user_id, so they are rewritten like any owned table."""
    for view in ("user_clinvar_variants", "variant_density_1mb"):
        assert view in D._SQL_OWNED_TABLES, view
    sql, params = D._scope_sql_tables(
        "SELECT COUNT(*) FROM user_clinvar_variants", 7)
    assert "WHERE user_id = ?" in sql, sql
    assert params == [7], params


# ─── Genetics audit C3: the scoper saw only the first table of a FROM list ──
#
# `FROM snpedia_annotations s, variants v` scoped nothing: the regex was
# anchored on FROM and JOIN, and a comma is neither. The same shape let a
# denied table through on the right of the comma. And `name AS (` was taken
# for a CTE wherever it appeared, which is also how a WINDOW clause is
# spelled, so naming a window after a table un-scoped the table.

def test_an_owned_table_on_the_right_of_a_comma_join_is_scoped():
    sql, params = _scope(
        "SELECT * FROM snpedia_annotations s, variants v WHERE s.rsid = v.rsid")
    assert "(SELECT * FROM variants WHERE user_id = ?) v" in sql, sql
    assert "FROM snpedia_annotations s," in sql
    assert params == [ME_ID]


def test_every_table_of_a_comma_list_is_scoped():
    sql, params = _scope("SELECT * FROM food_log a, food_goals b, variants c")
    assert params == [ME_ID] * 3
    assert sql.count("user_id = ?") == 3


def test_a_denied_table_on_the_right_of_a_comma_join_is_refused():
    sql, err = _scope("SELECT * FROM food_log f, oauth_tokens t")
    assert sql is None and "oauth_tokens" in err


def test_a_comma_after_a_join_condition_still_starts_a_table():
    """`FROM a JOIN b ON a.x = b.y, c` — the comma follows an ON expression,
    not a table name, and c is still a table."""
    sql, err = _scope(
        "SELECT * FROM food_log a JOIN food_goals b ON a.id = b.id, oauth_tokens c")
    assert sql is None and "oauth_tokens" in err


def test_a_window_clause_does_not_unscope_a_table():
    sql, params = _scope(
        "SELECT rsid, ROW_NUMBER() OVER w FROM variants "
        "WINDOW variants AS (PARTITION BY chrom ORDER BY pos)")
    assert "(SELECT * FROM variants WHERE user_id = ?) AS variants" in sql, sql
    assert params == [ME_ID]
    assert sql.endswith("WINDOW variants AS (PARTITION BY chrom ORDER BY pos)")


def test_cte_names_come_only_from_the_leading_with():
    """A real CTE is still skipped, a CTE-shaped thing elsewhere is not."""
    def names(sql):
        # The scoper hands it masked text, where comments are blank.
        return D._leading_cte_names(D._mask_literals(sql))
    assert names("WITH a AS (SELECT 1), b(x) AS (SELECT 2) SELECT 1") == {"a", "b"}
    assert names("WITH RECURSIVE r AS (SELECT 1) SELECT 1") == {"r"}
    assert names("SELECT 1 FROM t WINDOW w AS (PARTITION BY x)") == set()
    assert names("  -- note\n  with x as (select 1) select 1") == {"x"}
    assert names("WITH a AS (SELECT 1) SELECT * FROM a WINDOW b AS (PARTITION BY x)") == {"a"}


def test_an_as_alias_produces_valid_sql():
    """`FROM t AS v` used to come out as `(...) AS t AS v`."""
    sql, params = _scope("SELECT f.meal FROM food_log AS f")
    assert sql == "SELECT f.meal FROM (SELECT * FROM food_log WHERE user_id = ?) AS f", sql
    assert params == [ME_ID]


def test_the_rewritten_sql_runs():
    """SQLite is the judge of validity, not a string assertion."""
    connect = _seed()
    conn = connect()
    try:
        conn.execute("CREATE TABLE food_log (id INTEGER, user_id INTEGER, meal TEXT)")
        conn.execute("INSERT INTO food_log VALUES (1, 1, 'lunch'), (2, 2, 'dinner')")
        conn.commit()
    finally:
        conn.close()
    for q in ("SELECT f.meal FROM food_log AS f",
              "SELECT n.id, f.meal FROM notes n, food_log f WHERE n.id = f.id",
              "SELECT meal FROM food_log WINDOW food_log AS (PARTITION BY meal)",
              "TABLE food_log"):
        out = json.loads(D.run_sql_query(q))
        assert out["row_count"] == 1, (q, out)
        assert out["rows"][0]["meal"] == "lunch", (q, out)


def test_a_quoted_table_name_is_refused_not_ignored():
    """`FROM "oauth_tokens"` matched nothing in the old scan — the regex
    wanted a bare word after FROM — so the query ran unscoped and returned
    everyone's tokens. Found while rewriting the scanner, not by the audit."""
    for q in ('SELECT * FROM "oauth_tokens"',
              'SELECT * FROM food_log f JOIN "variants" v ON 1=1',
              'SELECT * FROM "public"."food_log"'):
        sql, err = _scope(q)
        assert sql is None, q
        assert "quoted" in err
    # A quoted column or string is not a table and is left alone.
    sql, _ = _scope('SELECT "meal" FROM food_log WHERE meal = \'x\'')
    assert sql.startswith('SELECT "meal" FROM (SELECT * FROM food_log')


def test_a_table_statement_is_scoped_or_refused():
    """TABLE t is SELECT * FROM t, the shape check admits it, and the old
    scanner never looked at it."""
    sql, params = _scope("TABLE food_log")
    assert sql == "SELECT * FROM (SELECT * FROM food_log WHERE user_id = ?) AS food_log"
    assert params == [ME_ID]
    sql, err = _scope("TABLE oauth_tokens")
    assert sql is None and "oauth_tokens" in err
    sql, _ = _scope("TABLE snpedia_annotations")
    assert sql == "TABLE snpedia_annotations"


def test_from_inside_an_expression_is_not_a_table():
    sql, params = _scope("SELECT EXTRACT(YEAR FROM created_at) AS y FROM food_log")
    assert params == [ME_ID]
    assert "EXTRACT(YEAR FROM created_at)" in sql
    sql, _ = _scope("SELECT * FROM food_log WHERE meal IS DISTINCT FROM notes")
    assert sql.endswith("WHERE meal IS DISTINCT FROM notes")


def test_a_literal_naming_a_table_is_not_rewritten():
    sql, params = _scope("SELECT 'from oauth_tokens' AS s FROM food_log")
    assert sql.startswith("SELECT 'from oauth_tokens' AS s FROM (SELECT")
    assert params == [ME_ID]


# ─── The three lists name each table once ─────────────────────────────────

def test_the_allowlists_are_pairwise_disjoint():
    """`user_identities` was denied AND owned; `task_project_members` was
    shared AND owned. Which check ran first decided what happened. A table
    in two lists is a table whose treatment is an accident of ordering."""
    denied, shared, owned = D._SQL_DENIED_TABLES, D._SQL_SHARED_TABLES, D._SQL_OWNED_TABLES
    parent = set(D._SQL_PARENT_OWNED)
    assert not (denied & shared), denied & shared
    assert not (denied & owned), denied & owned
    assert not (shared & owned), shared & owned
    assert not (parent & (denied | shared | owned)), parent & (denied | shared | owned)
    assert "user_identities" in denied and "user_identities" not in owned
    assert "task_project_members" in owned and "task_project_members" not in shared


if __name__ == "__main__":
    sys.exit(_run())
