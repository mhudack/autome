#!/usr/bin/env python3
"""run_sql_query, list_tables and describe_table take the reader path on
Postgres — checked with no database at all (HUD-86).

On Postgres, SQL the caller wrote runs on a connection that logs in as their
own role, `hh_reader_<id>`, behind row-level security
(backend/services/sql_reader.py). The SQL-shape tests pin the SQLite path on
purpose, so nothing else here would notice if `_run_as_reader` or
`_count_rows` went back to `get_db()` — the app's connection, which owns
every table and so reads past every policy. This file is what notices:

  * the query itself reaches `sql_reader.reader_connection` with the
    caller's id, and never `get_db()` or a bare `psycopg2.connect` (the
    admin connection);
  * `_ensure_reader` opens the admin connection only to apply the schema and
    the role, for that id, and closes it;
  * `reader_connection` logs in as `hh_reader_<id>` with the derived
    password, not the app's credentials, and opens the session read-only;
  * one `InsufficientPrivilege` re-applies the grants (`forget_schema()`)
    and tries once more; a second is the caller's answer.

The real thing — one person's role reading another's rows on a live
Postgres — is backend/services/test_sql_reader_rls.py, which runs in CI.

`python mcp_server/test_sql_reader_dispatch.py`.
"""

import json
import os
import sys
from contextlib import contextmanager

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
os.environ.setdefault("JWT_SECRET_KEY", "test-secret")

import psycopg2  # noqa: E402
import psycopg2.errors  # noqa: E402

import dna_server as D  # noqa: E402
from backend.services import sql_reader  # noqa: E402

PG_URL = "postgresql://app:app-password@db.internal:5432/fulldna"
ME_ID = 41
D.set_caller_email("dispatch@example.com", ME_ID)

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {str(detail)[:300]}")
        failures.append(name)


# --- fakes ----------------------------------------------------------------

class ReaderCursor:
    """A RealDictCursor stand-in: rows are dicts."""

    def __init__(self, world):
        self.world, self._rows, self.description = world, [], None

    def execute(self, sql, params=None):
        self.world.reader_sql.append((sql, params))
        refuse = self.world.refuse_next
        if refuse:
            self.world.refuse_next -= 1
            raise psycopg2.errors.InsufficientPrivilege("permission denied for table food_log")
        if "COUNT(*)" in sql:
            self._rows, self.description = [{"n": 7}], [("n",)]
        else:
            self._rows, self.description = [{"marker": "from-the-reader"}], [("marker",)]

    def fetchall(self):
        return list(self._rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None


class ReaderConn:
    autocommit = False

    def __init__(self, world):
        self.world = world

    def cursor(self, cursor_factory=None):
        return ReaderCursor(self.world)

    def rollback(self):
        pass


class AppConn:
    """What get_db() hands out: the app's own connection. Records every
    statement so the test can say what did — and did not — run on it."""

    def __init__(self, world):
        self.world = world

    def execute(self, sql, params=None):
        self.world.app_sql.append(sql)

        class _R:
            def fetchall(_self):
                if "information_schema.columns" in sql:
                    return [{"column_name": "id", "data_type": "integer", "is_nullable": "NO"}]
                return []

            def fetchone(_self):
                return None
        return _R()

    def rollback(self):
        pass

    def close(self):
        pass


class World:
    def __init__(self, refuse=0):
        self.reader_calls = []     # (database_url, user_id)
        self.reader_sql = []       # (sql, params) run on a reader connection
        self.ensure_calls = []     # user ids _ensure_reader was asked for
        self.forgets = 0
        self.get_db_calls = 0
        self.app_sql = []          # statements run on get_db()'s connection
        self.connects = []         # bare psycopg2.connect calls
        self.refuse_next = refuse


_real = {
    "reader_connection": sql_reader.reader_connection,
    "forget_schema": sql_reader.forget_schema,
    "ensure_schema": sql_reader.ensure_schema,
    "ensure_role": sql_reader.ensure_role,
    "_ensure_reader": D._ensure_reader,
    "get_db": D.get_db,
    "connect": psycopg2.connect,
    "DATABASE_URL": D.DATABASE_URL,
}


def _install(world):
    """Point every way out of the process at `world`."""
    D.DATABASE_URL = PG_URL
    # Every read tool's response is stamped with the annotation-set version,
    # read from shared tables on get_db() and cached for a minute. That is
    # not the query under test; hold the cache so get_db() traffic is the
    # tool's own and the same whichever test runs first.
    D._dv_cache.update(at=float("inf"), value={"data_version": "test"})

    @contextmanager
    def fake_reader_connection(database_url, user_id):
        world.reader_calls.append((database_url, user_id))
        yield ReaderConn(world)

    def fake_forget():
        world.forgets += 1

    def fake_ensure(user_id):
        world.ensure_calls.append(user_id)

    def fake_get_db():
        world.get_db_calls += 1
        return AppConn(world)

    def fake_connect(*a, **kw):
        world.connects.append((a, kw))
        raise AssertionError("psycopg2.connect called directly")

    sql_reader.reader_connection = fake_reader_connection
    sql_reader.forget_schema = fake_forget
    D._ensure_reader = fake_ensure
    D.get_db = fake_get_db
    psycopg2.connect = fake_connect


def _restore():
    sql_reader.reader_connection = _real["reader_connection"]
    sql_reader.forget_schema = _real["forget_schema"]
    sql_reader.ensure_schema = _real["ensure_schema"]
    sql_reader.ensure_role = _real["ensure_role"]
    D._ensure_reader = _real["_ensure_reader"]
    D.get_db = _real["get_db"]
    psycopg2.connect = _real["connect"]
    D.DATABASE_URL = _real["DATABASE_URL"]


def _with_world(refuse=0):
    def wrap(fn):
        def run():
            world = World(refuse)
            _install(world)
            try:
                fn(world)
            finally:
                _restore()
        run.__name__ = fn.__name__
        return run
    return wrap


# --- the dispatch ---------------------------------------------------------

@_with_world()
def test_run_sql_query_runs_on_the_callers_reader(w):
    out = D.run_sql_query("SELECT * FROM food_log")
    check("run_sql_query returns what the reader connection returned",
          '"from-the-reader"' in out, out[:200])
    check("reader_connection opened once, for the caller's id, on DATABASE_URL",
          w.reader_calls == [(PG_URL, ME_ID)], w.reader_calls)
    check("_ensure_reader asked for the caller", w.ensure_calls == [ME_ID], w.ensure_calls)
    check("get_db() never called", w.get_db_calls == 0, w.get_db_calls)
    check("no bare psycopg2.connect (the admin connection) for the query",
          w.connects == [], w.connects)
    sql, params = w.reader_sql[-1]
    check("the reader ran the scoped query, filtered to the caller",
          "food_log" in sql and params == [ME_ID], (sql, params))
    check("no retry without a refusal", w.forgets == 0, w.forgets)


@_with_world()
def test_a_keyword_style_url_takes_the_reader_path_too(w):
    # The path is chosen by recognizing SQLite, never by recognizing
    # Postgres: a "postgres" prefix test sent this form to the owner's
    # connection, past every row-level policy (HUD-86).
    D.DATABASE_URL = "host=127.0.0.1 port=5432 dbname=fulldna user=fulldna"
    out = D.run_sql_query("SELECT * FROM food_log")
    check("keyword URL: the reader connection ran it", '"from-the-reader"' in out, out[:200])
    check("keyword URL: never on get_db()", w.get_db_calls == 0, w.get_db_calls)


def test_only_sqlite_or_nothing_is_the_local_path():
    saved = D.DATABASE_URL
    try:
        for url, local in (("", True), ("sqlite:///:memory:", True), ("sqlite:////tmp/x.db", True),
                           ("postgresql://u@h/db", False), ("postgres://u@h/db", False),
                           ("host=h dbname=db", False), ("PostgreSQL://u@h/db", False)):
            D.DATABASE_URL = url
            check(f"_on_sqlite({url!r}) is {local}", D._on_sqlite() is local)
    finally:
        D.DATABASE_URL = saved


@_with_world()
def test_list_tables_counts_on_the_callers_reader(w):
    out = json.loads(D.list_tables())
    check("list_tables counted on one reader connection for the caller",
          w.reader_calls == [(PG_URL, ME_ID)], w.reader_calls)
    check("_ensure_reader asked for the caller", w.ensure_calls == [ME_ID], w.ensure_calls)
    counted = [s for s, _ in w.reader_sql if "COUNT(*)" in s]
    check("every listed table was counted on the reader",
          len(counted) == out["count"] and out["count"] > 0, (len(counted), out["count"]))
    check("nothing ran on get_db()'s connection", w.app_sql == [], w.app_sql)
    check("no bare psycopg2.connect", w.connects == [], w.connects)
    food = next(t for t in out["tables"] if t["table"] == "food_log")
    check("the count shown is the reader's", food["row_count"] == 7, food)


@_with_world()
def test_describe_table_counts_on_the_callers_reader(w):
    out = json.loads(D.describe_table("food_log"))
    check("describe_table counted on the caller's reader",
          w.reader_calls == [(PG_URL, ME_ID)], w.reader_calls)
    check("the count shown is the reader's", out["row_count"] == 7 and out["your_rows"] == 7, out)
    # get_db() is allowed here for one thing: the column list from
    # information_schema, which says nothing about anyone's rows.
    check("get_db() used for the column list only",
          all("information_schema.columns" in s for s in w.app_sql) and w.app_sql, w.app_sql)
    check("no bare psycopg2.connect", w.connects == [], w.connects)


# --- the retry ------------------------------------------------------------

@_with_world(refuse=1)
def test_one_refusal_reapplies_grants_and_retries(w):
    out = D.run_sql_query("SELECT * FROM clinvar_annotations")
    check("the retry's rows come back", '"from-the-reader"' in out, out[:200])
    check("forget_schema() called once", w.forgets == 1, w.forgets)
    check("_ensure_reader ran before each attempt", w.ensure_calls == [ME_ID, ME_ID], w.ensure_calls)
    check("two reader connections, both for the caller",
          w.reader_calls == [(PG_URL, ME_ID)] * 2, w.reader_calls)
    check("get_db() never called", w.get_db_calls == 0, w.get_db_calls)


@_with_world(refuse=2)
def test_a_second_refusal_is_the_answer(w):
    out = D.run_sql_query("SELECT * FROM clinvar_annotations")
    check("the refusal reaches the caller", out.startswith("SQL Error") and "permission denied" in out, out)
    check("exactly one retry", len(w.reader_calls) == 2 and w.forgets == 1, (w.reader_calls, w.forgets))
    check("no fallback to get_db()", w.get_db_calls == 0, w.get_db_calls)


# --- the two halves the fakes stood in for --------------------------------

@_with_world()
def test_ensure_reader_uses_the_admin_connection_only_for_setup(w):
    D._ensure_reader = _real["_ensure_reader"]
    calls = []

    class Admin:
        closed = False

        def close(self):
            Admin.closed = True

    admin = Admin()

    def connect(*a, **kw):
        calls.append((a, kw))
        return admin
    psycopg2.connect = connect
    sql_reader.ensure_schema = lambda conn, *a, **k: calls.append(("schema", conn))
    sql_reader.ensure_role = lambda conn, uid: calls.append(("role", conn, uid))
    D._ensure_reader(ME_ID)
    check("admin connection opened on DATABASE_URL", calls[0] == ((PG_URL,), {}), calls[0])
    check("schema, then the caller's role, on that connection",
          calls[1:] == [("schema", admin), ("role", admin, ME_ID)], calls[1:])
    check("admin connection closed", Admin.closed)


def test_reader_connection_logs_in_as_the_person_read_only():
    from psycopg2.extensions import parse_dsn
    seen = {}

    class Conn:
        def set_session(self, **kw):
            seen["session"] = kw

        def rollback(self):
            seen["rolled_back"] = True

        def close(self):
            seen["closed"] = True

    def connect(dsn, **kw):
        seen["dsn"], seen["kw"] = parse_dsn(dsn), kw
        return Conn()

    psycopg2.connect = connect
    try:
        with _real["reader_connection"](PG_URL, ME_ID):
            pass
    finally:
        psycopg2.connect = _real["connect"]
    dsn = seen.get("dsn", {})
    check("logs in as hh_reader_<id>", dsn.get("user") == f"hh_reader_{ME_ID}", dsn)
    check("with the derived password, not the app's",
          dsn.get("password") == sql_reader._password(ME_ID) and dsn.get("password") != "app-password")
    check("same host and database as DATABASE_URL",
          dsn.get("host") == "db.internal" and dsn.get("dbname") == "fulldna", dsn)
    check("session opened read-only", seen.get("session", {}).get("readonly") is True, seen.get("session"))
    check("rolled back and closed on the way out", seen.get("rolled_back") and seen.get("closed"), seen)


# --- refusals and what a failure reveals (HUD-93) ------------------------

HOST_ERROR = ('connection to server at "fulldna-db.flycast" (fdaa:0:1::3), port 5433 failed: '
              'Connection refused')


def _leaks(out):
    return [s for s in ("fulldna-db", "flycast", "fdaa", "5433", "connection to server") if s in out]


class _Logged:
    """Collects what dna_server logs, so a test can see the detail went to
    the log and not to the caller."""

    def __enter__(self):
        import logging
        self.records = []
        outer = self

        class H(logging.Handler):
            def emit(self, record):
                outer.records.append(self.format(record))
        self.h = H()
        self.logger = logging.getLogger(D.__name__)
        self.logger.addHandler(self.h)
        return self

    def __exit__(self, *exc):
        self.logger.removeHandler(self.h)

    def text(self):
        return "\n".join(self.records)


class _Env:
    """Set or clear FLY_APP_NAME and FULLDNA_SQL_ALLOW_SQLITE for one test,
    and put back whatever the shell had."""
    NAMES = ("FLY_APP_NAME", "FULLDNA_SQL_ALLOW_SQLITE")

    def __enter__(self):
        self.saved = {n: os.environ.get(n) for n in self.NAMES}
        return self

    def set(self, fly=None, opt_in=None):
        for name, value in (("FLY_APP_NAME", fly), ("FULLDNA_SQL_ALLOW_SQLITE", opt_in)):
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    def __exit__(self, *exc):
        for n, v in self.saved.items():
            if v is None:
                os.environ.pop(n, None)
            else:
                os.environ[n] = v


def _all_refused(w, label, log_says):
    """Every SQL tool refuses the SQLite path, logs why, and opens nothing."""
    for url in ("", "sqlite:////data/dna.db"):
        D.DATABASE_URL = url
        # food_log is plain; variants and user_apoe are APOE-gated, whose
        # scoping reads the caller's choice and must not reach the file
        # either.
        for table in ("food_log", "variants", "user_apoe"):
            with _Logged() as log:
                out = D.run_sql_query(f"SELECT * FROM {table}")
            check(f"{label}: run_sql_query on {table} refused (DATABASE_URL={url!r})",
                  out == f"SQL Error: {D.SqlUnavailable.MESSAGE}", out)
            check(f"{label}: the refusal is logged with its reason",
                  "refusing the SQLite path" in log.text() and log_says in log.text(), log.text())
        out = D.list_tables()
        check(f"{label}: list_tables refused", out == f"Error: {D.SqlUnavailable.MESSAGE}", out[:200])
        out = D.describe_table("food_log")
        check(f"{label}: describe_table refused", out == f"Error: {D.SqlUnavailable.MESSAGE}", out[:200])
        for fn, args in ((D._run_as_reader, ("SELECT 1", [], ME_ID)), (D._count_rows, (["food_log"], ME_ID))):
            try:
                fn(*args)
                raised = False
            except D.SqlUnavailable:
                raised = True
            check(f"{label}: {fn.__name__} raises SqlUnavailable", raised)
    check(f"{label}: the local file was never opened (get_db() not called)",
          w.get_db_calls == 0 and w.app_sql == [], (w.get_db_calls, w.app_sql))
    check(f"{label}: no reader connection either", w.reader_calls == [], w.reader_calls)


@_with_world()
def test_sqlite_path_refused_without_the_opt_in(w):
    # Fail closed (HUD-101): off Fly and with no opt-in, the SQLite path is
    # refused. It used to be refused only when FLY_APP_NAME was set, so a
    # production process without it would have read the local file.
    with _Env() as env:
        env.set(fly=None, opt_in=None)
        _all_refused(w, "no opt-in, off Fly", "FULLDNA_SQL_ALLOW_SQLITE not set")
        # Only "1" opts in: a stray value is not consent to the local path.
        for value in ("", "0", "true", "yes", " 1"):
            env.set(fly=None, opt_in=value)
            check(f"opt-in {value!r} is not the opt-in", D._sqlite_allowed() is False)


@_with_world()
def test_sqlite_path_refused_in_production_even_with_the_opt_in(w):
    with _Env() as env:
        env.set(fly="autome-app", opt_in=None)
        _all_refused(w, "on Fly", "FLY_APP_NAME set")
        # A stray FULLDNA_SQL_ALLOW_SQLITE in production secrets opens nothing.
        env.set(fly="autome-app", opt_in="1")
        _all_refused(w, "on Fly with the opt-in", "FLY_APP_NAME set")


@_with_world()
def test_the_opt_in_allows_sqlite_off_fly_only(w):
    with _Env() as env:
        env.set(fly=None, opt_in="1")
        D.DATABASE_URL = ""
        try:
            D._refuse_sqlite_unless_allowed()
            ok = True
        except D.SqlUnavailable:
            ok = False
        check("opt-in, off Fly: SQLite is allowed", ok)


@_with_world()
def test_postgres_is_never_refused(w):
    # The opt-in is about the SQLite path only: with Postgres the reader path
    # runs whatever these two say.
    with _Env() as env:
        for fly, opt_in in ((None, None), ("autome-app", None), ("autome-app", "1"), (None, "1")):
            env.set(fly=fly, opt_in=opt_in)
            D.DATABASE_URL = PG_URL
            out = D.run_sql_query("SELECT * FROM food_log")
            check(f"Postgres (FLY_APP_NAME={fly}, opt-in={opt_in}): the reader path runs",
                  '"from-the-reader"' in out, out[:200])


def _failing_world(w, where):
    """Make the reader connection (or the policy upkeep before it) fail the
    way psycopg2 does: with a message naming the host and port."""
    if where == "connect":
        @contextmanager
        def broken(database_url, user_id):
            w.reader_calls.append((database_url, user_id))
            raise psycopg2.OperationalError(HOST_ERROR)
            yield  # noqa: unreachable — makes this a generator
        sql_reader.reader_connection = broken
    else:
        def broken_ensure(user_id):
            w.ensure_calls.append(user_id)
            raise psycopg2.OperationalError(HOST_ERROR)
        D._ensure_reader = broken_ensure


def _connection_failure_is_generic(where):
    @_with_world()
    def t(w):
        _failing_world(w, where)
        with _Logged() as log:
            out = D.run_sql_query("SELECT * FROM food_log")
        check(f"{where}: run_sql_query gives the generic error",
              out == f"SQL Error: {D.SqlUnavailable.MESSAGE}", out)
        check(f"{where}: no host or port in the reply", _leaks(out) == [], _leaks(out))
        # The log says what failed, but since HUD-108 not where: the host,
        # address and port stay out of logs and Sentry too.
        check(f"{where}: the detail is in the log",
              "OperationalError" in log.text() and "Connection refused" in log.text(), log.text()[:300])
        check(f"{where}: …without the host or port", "fulldna-db.flycast" not in log.text()
              and "fdaa:" not in log.text() and "5433" not in log.text(), log.text()[:300])
        check(f"{where}: no retry, no fallback to get_db()",
              w.forgets == 0 and w.get_db_calls == 0, (w.forgets, w.get_db_calls))
        out = D.list_tables()
        check(f"{where}: list_tables gives the generic error",
              out == f"Error: {D.SqlUnavailable.MESSAGE}" and _leaks(out) == [], out[:200])
        out = D.describe_table("food_log")
        check(f"{where}: describe_table gives the generic error",
              out == f"Error: {D.SqlUnavailable.MESSAGE}" and _leaks(out) == [], out[:200])
    t.__name__ = f"test_connection_failure_is_generic_{where}"
    return t


test_connection_failure_is_generic_connect = _connection_failure_is_generic("connect")
test_connection_failure_is_generic_ensure = _connection_failure_is_generic("ensure")


@_with_world()
def test_query_errors_still_reach_the_caller(w):
    # Only the connection is hidden: a mistake in the caller's own SQL is
    # theirs to see and fix.
    class Bad(ReaderCursor):
        def execute(self, sql, params=None):
            raise psycopg2.errors.UndefinedColumn('column "nope" does not exist')
    ReaderConn.cursor = lambda self, cursor_factory=None: Bad(self.world)
    try:
        out = D.run_sql_query("SELECT nope FROM food_log")
    finally:
        ReaderConn.cursor = lambda self, cursor_factory=None: ReaderCursor(self.world)
    check("the query's own error comes back", 'column "nope" does not exist' in out, out)


def _run():
    tests = [
        test_run_sql_query_runs_on_the_callers_reader,
        test_a_keyword_style_url_takes_the_reader_path_too,
        test_only_sqlite_or_nothing_is_the_local_path,
        test_list_tables_counts_on_the_callers_reader,
        test_describe_table_counts_on_the_callers_reader,
        test_one_refusal_reapplies_grants_and_retries,
        test_a_second_refusal_is_the_answer,
        test_ensure_reader_uses_the_admin_connection_only_for_setup,
        test_reader_connection_logs_in_as_the_person_read_only,
        test_sqlite_path_refused_without_the_opt_in,
        test_sqlite_path_refused_in_production_even_with_the_opt_in,
        test_the_opt_in_allows_sqlite_off_fly_only,
        test_postgres_is_never_refused,
        test_connection_failure_is_generic_connect,
        test_connection_failure_is_generic_ensure,
        test_query_errors_still_reach_the_caller,
    ]
    for t in tests:
        print(t.__name__)
        try:
            t()
        except Exception as e:  # a crash is a failure, not a skip
            print(f"  FAIL {t.__name__} raised {type(e).__name__}: {e}")
            failures.append(t.__name__)
    print(f"\n{len(failures)} failed" if failures else "\nall passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
