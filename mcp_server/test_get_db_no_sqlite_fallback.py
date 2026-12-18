#!/usr/bin/env python3
"""get_db() never reads the local SQLite file in production (HUD-107).

It used to fall back to `DB_PATH` whenever the Postgres connection failed.
On Fly that meant a database blip answered MCP tools from a stale or empty
local file, silently, and since HUD-66 the APOE preference was read from
there too: a "hide" in Postgres could come back as whatever the file said.

Checked here, with a SQLite file at DB_PATH that would give itself away
(an APOE preference of "show" and an ε3/ε4 call):

  * on Fly, a Postgres failure raises DatabaseUnavailable, even with the
    development opt-in set, and the file is never opened;
  * off Fly without FULLDNA_SQL_ALLOW_SQLITE=1, the same;
  * with no Postgres at all (DATABASE_URL unset or sqlite) and no opt-in,
    get_db() refuses rather than opening the file;
  * the error carries the generic message: not the host and port from the
    psycopg2 error, not the file's path, and nothing on stdout (over stdio,
    stdout is the protocol);
  * get_apoe_status under a database failure is a tool error, not a
    preference read from the file, and the SQL tool's APOE gate fails closed;
  * local development with the opt-in still gets the SQLite file, both as
    the fallback and with DATABASE_URL unset.

`python mcp_server/test_get_db_no_sqlite_fallback.py`. No pytest.
"""

import asyncio
import io
import os
import sqlite3
import sys
import tempfile
from contextlib import contextmanager, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
os.environ.setdefault("JWT_SECRET_KEY", "test-secret")

import psycopg2  # noqa: E402

import dna_server as D  # noqa: E402

# get_db logs each failure with its traceback (the detail the caller never
# sees); here that is noise.
import logging  # noqa: E402
logging.getLogger(D.__name__).setLevel(logging.CRITICAL)
logging.getLogger("backend.services.disclosure").setLevel(logging.CRITICAL)

PG_URL = "postgresql://app:app-password@db-secret-host.internal:5432/fulldna"
ME_ID = 7
D.set_caller_email("nofallback@example.com", ME_ID)

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {str(detail)[:300]}")
        failures.append(name)


def _seed(path: str) -> None:
    """A file that would give itself away if read: APOE shown, ε3/ε4."""
    c = sqlite3.connect(path)
    c.executescript(f"""
        CREATE TABLE user_preferences (user_id INTEGER, key TEXT, value TEXT);
        INSERT INTO user_preferences VALUES ({ME_ID}, 'genome.apoe_disclosure', '"show"');
        CREATE TABLE marker (v TEXT);
        INSERT INTO marker VALUES ('from-the-sqlite-file');
        CREATE TABLE user_apoe (
            user_id INTEGER PRIMARY KEY, rs429358_genotype TEXT, rs429358_depth INTEGER,
            rs429358_basis TEXT, rs7412_genotype TEXT, rs7412_depth INTEGER, rs7412_basis TEXT,
            diplotype TEXT, status TEXT, note TEXT, called_at TEXT);
        INSERT INTO user_apoe VALUES ({ME_ID}, 'T/C', 32, 'variant', 'C/C', 35, 'depth',
                                      'e3/e4', 'called', NULL, '2026-10-10');
    """)
    c.commit()
    c.close()


class World:
    def __init__(self):
        self.pg_attempts = 0
        self.sqlite_opened = []


@contextmanager
def env(*, database_url, fly, opt_in):
    """Run with these settings; psycopg2.connect fails (naming its host, as
    the real error does), and every sqlite3.connect is recorded."""
    world = World()
    saved_env = {k: os.environ.get(k) for k in ("FLY_APP_NAME", D.SQLITE_OPT_IN)}
    saved = (D.DATABASE_URL, D._pg_conn, psycopg2.connect, D.sqlite3.connect)
    real_sqlite_connect = D.sqlite3.connect

    def fake_pg(*a, **k):
        world.pg_attempts += 1
        raise psycopg2.OperationalError(
            'connection to server at "db-secret-host.internal" (10.0.0.9), port 5432 failed: '
            "Connection refused")

    def spy_sqlite(path, *a, **k):
        world.sqlite_opened.append(str(path))
        return real_sqlite_connect(path, *a, **k)

    try:
        for k, v in (("FLY_APP_NAME", "autome-app" if fly else None),
                     (D.SQLITE_OPT_IN, "1" if opt_in else None)):
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        D.DATABASE_URL = database_url
        D._pg_conn = None
        psycopg2.connect = fake_pg
        D.sqlite3.connect = spy_sqlite
        yield world
    finally:
        D.DATABASE_URL, D._pg_conn, psycopg2.connect, D.sqlite3.connect = saved
        for k, v in saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _get_db_outcome():
    """(connection or None, exception or None, stdout)."""
    out = io.StringIO()
    conn, err = None, None
    with redirect_stdout(out):
        try:
            conn = D.get_db()
        except Exception as e:  # noqa: BLE001
            err = e
    return conn, err, out.getvalue()


def _leaks(text: str) -> list:
    return [s for s in ("db-secret-host", "10.0.0.9", "5432", "app-password",
                        str(D.DB_PATH), "dna.db", "from-the-sqlite-file", "e3/e4", "show")
            if s in text]


def test_refusals():
    print("get_db refuses the SQLite file where it isn't opted into")
    cases = [
        ("Fly, Postgres down, opt-in set anyway", PG_URL, True, True, True),
        ("Fly, Postgres down, no opt-in", PG_URL, True, False, True),
        ("off Fly, Postgres down, no opt-in", PG_URL, False, False, True),
        ("off Fly, DATABASE_URL unset, no opt-in", "", False, False, False),
        ("off Fly, DATABASE_URL sqlite, no opt-in", "sqlite:///x.db", False, False, False),
        ("Fly, DATABASE_URL unset, opt-in set anyway", "", True, True, False),
    ]
    for label, url, fly, opt_in, tries_pg in cases:
        with env(database_url=url, fly=fly, opt_in=opt_in) as w:
            conn, err, stdout = _get_db_outcome()
        check(f"{label}: raises DatabaseUnavailable",
              isinstance(err, D.DatabaseUnavailable) and conn is None, (conn, repr(err)))
        check(f"{label}: is a SqlUnavailable (the SQL tools' handlers catch it)",
              isinstance(err, D.SqlUnavailable))
        check(f"{label}: never opens the SQLite file", w.sqlite_opened == [], w.sqlite_opened)
        check(f"{label}: tried Postgres iff DATABASE_URL names it",
              (w.pg_attempts > 0) == tries_pg, w.pg_attempts)
        check(f"{label}: the generic message, no host or path",
              str(err) == D.SqlUnavailable.MESSAGE and _leaks(str(err)) == [], str(err))
        check(f"{label}: nothing on stdout", stdout == "", stdout)


def test_log_carries_no_password():
    print("the failure is logged without a traceback or the DSN")
    records = []

    class Grab(logging.Handler):
        def emit(self, record):
            records.append(record)

    lg = logging.getLogger(D.__name__)
    h = Grab(level=logging.DEBUG)
    old_level, old_prop = lg.level, lg.propagate
    lg.addHandler(h)
    lg.setLevel(logging.DEBUG)
    lg.propagate = False
    try:
        with env(database_url=PG_URL, fly=True, opt_in=False):
            _get_db_outcome()
    finally:
        lg.removeHandler(h)
        lg.setLevel(old_level)
        lg.propagate = old_prop
    errors = [r for r in records if r.levelno >= logging.ERROR]
    check("one error record", len(errors) == 1, [r.getMessage() for r in records])
    # Sentry attaches each frame's locals to an event made from a record
    # with exc_info; psycopg2.connect's frame holds the DSN.
    check("…with no exc_info (no frames, no locals)", all(not r.exc_info for r in errors))
    check("…and no password in the message",
          all("app-password" not in r.getMessage() for r in errors))


def test_tools_error_on_fly():
    print("tools under a Postgres failure on Fly")
    with env(database_url=PG_URL, fly=True, opt_in=False) as w:
        out = io.StringIO()
        raised = None
        with redirect_stdout(out):
            try:
                D.get_apoe_status()
            except Exception as e:  # noqa: BLE001
                raised = e
        check("get_apoe_status raises DatabaseUnavailable, not a preference read",
              isinstance(raised, D.DatabaseUnavailable), repr(raised))

        # Through the MCP layer, the way a client calls it: an error result.
        err_text = None
        with redirect_stdout(out):
            try:
                asyncio.run(D.mcp.call_tool("get_apoe_status", {}))
            except Exception as e:  # noqa: BLE001
                err_text = str(e)
        check("over MCP, get_apoe_status is a tool error",
              err_text is not None and D.SqlUnavailable.MESSAGE in err_text, err_text)
        check("over MCP, the error names no host, path or file content",
              err_text is not None and _leaks(err_text) == [], err_text)

        check("no stdout from the tools", out.getvalue() == "", out.getvalue())
        check("the SQLite file was never opened", w.sqlite_opened == [], w.sqlite_opened)

    # On SQLite the SQL tool's scoper reads the APOE preference through
    # get_db() (on Postgres the policy does it in SQL). Without the opt-in
    # that read fails, and the gate must hide APOE, not read the file.
    with env(database_url="", fly=False, opt_in=False) as w:
        sql, _params = D._scope_sql_tables("SELECT * FROM variants", ME_ID)
    check("the SQL scoper's APOE gate fails closed (APOE rows dropped)",
          sql is not None and "NOT COALESCE" in sql, sql)
    check("…without opening the SQLite file", w.sqlite_opened == [], w.sqlite_opened)
    with env(database_url="", fly=False, opt_in=True) as w:
        sql, _params = D._scope_sql_tables("SELECT * FROM variants", ME_ID)
    check("with the opt-in, the gate reads the file's \"show\"",
          sql is not None and "NOT COALESCE" not in sql and w.sqlite_opened, sql)


def test_development_opt_in():
    print("local development with the opt-in still reads the SQLite file")
    with env(database_url=PG_URL, fly=False, opt_in=True) as w:
        conn, err, stdout = _get_db_outcome()
        check("Postgres down, opt-in: falls back to SQLite", err is None and conn is not None, repr(err))
        if conn is not None:
            row = conn.execute("SELECT v FROM marker").fetchone()
            check("…and it is the DB_PATH file", row and row[0] == "from-the-sqlite-file", row)
            conn.close()
        check("…opened at DB_PATH", w.sqlite_opened == [str(D.DB_PATH)], w.sqlite_opened)
        check("…with nothing on stdout", stdout == "", stdout)
        out = io.StringIO()
        with redirect_stdout(out):
            got = D.get_apoe_status()
        check("get_apoe_status reads the development file's preference", '"e3/e4"' in got, got[:200])

    with env(database_url="", fly=False, opt_in=True) as w:
        conn, err, _ = _get_db_outcome()
        check("DATABASE_URL unset, opt-in: SQLite", err is None and conn is not None
              and w.pg_attempts == 0, repr(err))
        if conn is not None:
            conn.close()


def _run():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "dna.db")
        _seed(path)
        saved_path = D.DB_PATH
        D.DB_PATH = type(saved_path)(path)
        try:
            test_refusals()
            test_log_carries_no_password()
            test_tools_error_on_fly()
            test_development_opt_in()
        finally:
            D.DB_PATH = saved_path
    if failures:
        print(f"\n{len(failures)} FAILED")
        sys.exit(1)
    print("\nall passed")


if __name__ == "__main__":
    _run()
