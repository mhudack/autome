#!/usr/bin/env python3
"""The per-transaction person reaches Postgres and can't leak between transactions (HUD-438 a1).

On a real Postgres bootstrapped from the code (so m241 runs as it would in
production, as a non-superuser owner with CREATEROLE), with a probe table
policed exactly as the app's tables will be (`hh_app_own_rows`), and the app
side connecting as `hh_app` through `db_context.HHConnection` in bound mode:

  context     no person gives zero rows (strict: NoDbContext); A sees only A's
              rows; WITH CHECK refuses writing B's user_id or moving a row to B.
  carry-over  a session-level set_config(..., false) left behind doesn't reach
              the next transaction (explicit empty binding), and DISCARD ALL on
              return to the pool clears it; savepoint revert is impossible
              because a principal change inside a transaction raises; a named
              cursor keeps its binding to FETCH; WITH HOLD is refused.
  types       autocommit, bytes (execute_values), Composable, executemany.
  COPY        COPY FROM a policed table is refused by Postgres; copy_via_temp
              goes through WITH CHECK.
  definer     hh_admin.ensure_reader: a temp table named pg_roles can't shadow
              the catalog; only the bound person's own reader; whole SCRAM
              verifiers only; nobody but hh_app may execute it.
  m241        roles with the wanted attributes; the context functions are not
              executable by PUBLIC or readers.

`APP_RLS_TEST_DATABASE_URL` names a superuser login on a local throwaway
cluster (scripts/pg-suite.sh). Unset under ./scripts/test.sh
(FULLDNA_TEST_SUITE=1) it reports and exits 0; unset anywhere else it fails.

  docker run -d --rm -e POSTGRES_PASSWORD=pw -p 127.0.0.1:55471:5432 postgres:16
  APP_RLS_TEST_DATABASE_URL=postgresql://postgres:pw@127.0.0.1:55471/postgres \\
      .venv/bin/python backend/test_app_rls_pg.py
"""

from __future__ import annotations

import io
import os
import sys
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "mcp_server"))

URL = os.environ.get("APP_RLS_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs APP_RLS_TEST_DATABASE_URL; run scripts/pg-suite.sh")
        sys.exit(0)
    print("FAIL: APP_RLS_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres.")
    sys.exit(1)

import psycopg2  # noqa: E402
import psycopg2.extensions  # noqa: E402
import psycopg2.extras  # noqa: E402
import psycopg2.sql  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_app_rls_test"
OWNER = "hh_app_rls_owner"
OWNER_PASSWORD = "hh-app-rls-owner"
APP_PASSWORD = "hh-app-rls-app"     # test only: m241 leaves hh_app NOLOGIN
TABLE = "rls_probe_notes"
MARKER = "created by backend/test_app_rls_pg.py"
A, B = 7001, 7002
_d = parse_dsn(URL)
HOST, PORT = _d.get("host"), _d.get("port", "5432")
OWNER_URL = f"postgresql://{OWNER}:{OWNER_PASSWORD}@{HOST}:{PORT}/{TEST_DB}"
APP_URL = f"postgresql://hh_app:{APP_PASSWORD}@{HOST}:{PORT}/{TEST_DB}"
os.environ["DATABASE_URL"] = OWNER_URL
os.environ["HH_DB_CONTEXT"] = "bound"
os.environ.setdefault("JWT_SECRET_KEY", "test-app-rls-jwt-secret")

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:800]}"))
    if not cond:
        failures.append(name)


def _admin(db=None):
    c = psycopg2.connect(dbname=db, user=_d.get("user", "postgres"), password=_d.get("password", ""),
                         host=HOST, port=PORT) if db else psycopg2.connect(URL)
    c.autocommit = True
    return c


def _refuse_unless_throwaway():
    for var in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
        if os.environ.get(var):
            sys.exit(f"FAIL: {var} is set; unset it so the URL alone decides where this connects.")
    if HOST not in ("localhost", "127.0.0.1", "::1"):
        sys.exit("FAIL: APP_RLS_TEST_DATABASE_URL must be a local throwaway cluster.")
    c = _admin()
    cur = c.cursor()
    cur.execute("SELECT shobj_description(oid, 'pg_authid') FROM pg_roles WHERE rolname = 'hh_app'")
    row = cur.fetchone()
    if row and row[0] not in (None, MARKER):
        sys.exit("FAIL: this cluster has an hh_app role something else made; refusing to touch it.")
    cur.execute("SELECT datname FROM pg_database WHERE datname NOT IN ('postgres', 'template0', 'template1', %s)",
                (TEST_DB,))
    other = [r[0] for r in cur.fetchall()]
    c.close()
    if other:
        sys.exit(f"FAIL: the cluster holds other databases ({other}); refusing to touch it.")


def _drop_all():
    c = _admin()
    cur = c.cursor()
    cur.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    for role in (f"hh_reader_{A}", f"hh_reader_{B}", "hh_readers", "hh_app", "hh_auth", "hh_ops", OWNER):
        cur.execute(f"DROP ROLE IF EXISTS {role}")
    c.close()


def _reset():
    _drop_all()
    c = _admin()
    cur = c.cursor()
    cur.execute(f"CREATE ROLE {OWNER} LOGIN CREATEROLE NOSUPERUSER PASSWORD %s", (OWNER_PASSWORD,))
    cur.execute(f"CREATE DATABASE {TEST_DB} OWNER {OWNER}")
    c.close()


def _bootstrap():
    from backend import database
    log = io.StringIO()
    with redirect_stdout(log):
        database._get_pool()
    bad = [ln for ln in log.getvalue().splitlines() if "failed" in ln.lower()]
    check("schema and migrations (m241 included) bootstrap as a non-superuser owner", not bad, bad)
    check("m241 is applied", database.schema_version() is not None and database.schema_version() >= 241,
          database.schema_version())


def _probe_table():
    """A table policed the way HUD-438 a2 will police the app's: one
    permissive FOR ALL policy for hh_app on user_id."""
    c = psycopg2.connect(OWNER_URL)
    cur = c.cursor()
    me = "(SELECT public.hh_app_user_id())"
    cur.execute(f"CREATE TABLE {TABLE} (id serial PRIMARY KEY, user_id integer NOT NULL, "
                f"body text NOT NULL, day date)")
    cur.execute(f"INSERT INTO {TABLE} (user_id, body, day) VALUES (%s, 'a-note', '2026-01-02'), "
                f"(%s, 'b-note', '2026-01-03')", (A, B))
    cur.execute(f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY")
    cur.execute(f"CREATE POLICY hh_app_own_rows ON {TABLE} FOR ALL TO hh_app "
                f"USING (user_id = {me}) WITH CHECK (user_id = {me})")
    cur.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {TABLE} TO hh_app")
    cur.execute(f"GRANT USAGE ON SEQUENCE {TABLE}_id_seq TO hh_app")
    cur.execute("INSERT INTO users (id, email, kind) VALUES (%s, 'a@app-rls.test', 'person'), "
                "(%s, 'b@app-rls.test', 'person') ON CONFLICT DO NOTHING", (A, B))
    c.commit()
    c.close()
    a = _admin()
    a.cursor().execute("ALTER ROLE hh_app LOGIN PASSWORD %s", (APP_PASSWORD,))
    a.cursor().execute("ALTER ROLE hh_ops LOGIN PASSWORD %s", (APP_PASSWORD,))
    a.cursor().execute("ALTER ROLE hh_auth LOGIN PASSWORD %s", (APP_PASSWORD,))
    a.cursor().execute(f"COMMENT ON ROLE hh_app IS '{MARKER}'")
    a.close()


def _app(autocommit=False):
    from backend.services.db_context import HHConnection
    c = psycopg2.connect(APP_URL, connection_factory=HHConnection)
    c.autocommit = autocommit
    return c


def _bodies(conn):
    cur = conn.cursor()
    cur.execute(f"SELECT body FROM {TABLE} ORDER BY body")
    out = [r[0] for r in cur.fetchall()]
    return out


def _session_value(raw):
    """hh.user_id as the session holds it, read past the hook (which would
    bind this transaction and so mask it), then rolled back."""
    plain = psycopg2.extensions.cursor(raw)
    psycopg2.extensions.cursor.execute(plain, "SELECT current_setting('hh.user_id', true)")
    v = plain.fetchone()[0]
    plain.close()
    raw.rollback()
    if hasattr(raw, "_hh_txn"):
        from backend.services import db_context as D
        raw._hh_txn = D._UNBOUND
    return v


def _err(fn) -> str:
    try:
        fn()
    except Exception as e:  # noqa: BLE001
        return f"{type(e).__name__}: {e}"
    return ""


def test_m241():
    a = _admin(TEST_DB)
    cur = a.cursor()
    cur.execute("SELECT rolname, rolsuper, rolinherit, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls "
                "FROM pg_roles WHERE rolname IN ('hh_app','hh_auth','hh_ops') ORDER BY 1")
    rows = cur.fetchall()
    check("m241 made hh_app, hh_auth and hh_ops", [r[0] for r in rows] == ["hh_app", "hh_auth", "hh_ops"], rows)
    check("none is a superuser, inherits, or holds CREATEROLE, CREATEDB, REPLICATION or BYPASSRLS",
          all(not any(r[1:]) for r in rows), rows)
    cur.execute("SELECT count(*) FROM pg_class c JOIN pg_roles r ON r.oid = c.relowner "
                "WHERE r.rolname IN ('hh_app','hh_auth','hh_ops')")
    check("they own nothing", cur.fetchone()[0] == 0)
    for fn, who in (("public.hh_app_user_id()", "hh_app"), ("public.hh_principal_kind()", "hh_app"),
                    ("public.hh_ops_reason()", "hh_ops"),
                    ("hh_admin.ensure_reader(integer, text)", "hh_app")):
        cur.execute("SELECT has_function_privilege('hh_readers', %s, 'EXECUTE'), "
                    "has_function_privilege('hh_auth', %s, 'EXECUTE'), "
                    "has_function_privilege(%s, %s, 'EXECUTE')", (fn, fn, who, fn))
        readers, auth, mine = cur.fetchone()
        check(f"{fn}: executable by {who}, not by readers or hh_auth (PUBLIC revoked)",
              mine and not readers and (not auth or who == "hh_auth"), (readers, auth, mine))
    cur.execute("SELECT p.prosecdef, p.proconfig FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                "WHERE n.nspname = 'hh_admin' AND p.proname = 'ensure_reader'")
    secdef, config = cur.fetchone()
    check("ensure_reader is SECURITY DEFINER with search_path pg_catalog, pg_temp",
          secdef and config == ["search_path=pg_catalog, pg_temp"], config)
    a.close()


def test_context():
    from backend.services import db_context as D
    c = _app()
    check("no person: zero rows (explicit empty binding)", _bodies(c) == [])
    c.rollback()
    with D.as_user(A):
        check("as A: only A's rows", _bodies(c) == ["a-note"])
        c.rollback()
        cur = c.cursor()
        e = _err(lambda: cur.execute(f"INSERT INTO {TABLE} (user_id, body) VALUES (%s, 'x')", (B,)))
        check("as A: inserting a row for B is refused by WITH CHECK", "row-level security" in e, e)
        c.rollback()
        e = _err(lambda: cur.execute(f"UPDATE {TABLE} SET user_id = %s WHERE user_id = %s", (B, A)))
        check("as A: moving A's row to B is refused", "row-level security" in e, e)
        c.rollback()
        cur.execute(f"UPDATE {TABLE} SET body = body WHERE user_id = %s", (B,))
        check("as A: B's rows can't even be matched by an UPDATE", cur.rowcount == 0)
        c.rollback()
    D.configure(strict=True)
    try:
        e = _err(lambda: _bodies(c))
        check("strict: no person raises NoDbContext", "NoDbContext" in e, e)
    finally:
        D.configure(strict=False)
        c.rollback()
    c.close()


def test_carry_over():
    from backend.services import db_context as D
    c = _app()
    with D.as_user(A):
        cur = c.cursor()
        # A bug: a session-level setting naming B (lint bans it in code).
        cur.execute("SELECT set_config('hh.user_id', %s, false)", (str(B),))
        c.commit()
    check("a session-level setting left behind doesn't reach a person-less transaction",
          _bodies(c) == [])
    c.rollback()
    with D.as_user(A):
        check("nor A's next transaction: A sees A's rows, not B's", _bodies(c) == ["a-note"])
        c.rollback()
    D.discard(c)
    plain = psycopg2.extensions.cursor(c)
    psycopg2.extensions.cursor.execute(plain, "SELECT current_setting('hh.user_id', true)")
    check("DISCARD ALL clears the session-level setting", plain.fetchone()[0] in (None, ""))
    c.rollback()

    # The real pool's return path runs DISCARD ALL (database.return_raw_connection).
    from backend import database
    with D.as_user(A):
        conn = database.get_db_connection()
        raw = conn._conn
        conn.execute("SELECT set_config('hh.user_id', %s, false)", (str(B),))
        conn.commit()
        conn.release()
    # Read past the hook, so only the session value can answer: DISCARD ALL
    # on return must have cleared it.
    again = database.get_db_connection()
    same = again._conn is raw
    v = _session_value(again._conn)
    with D.as_user(A):
        d = again.execute("SELECT '2026-01-02'::date AS d").fetchone()["d"]
    again.release()
    import datetime
    check("the pool hands the same connection back (LIFO), so the next check means something", same)
    check("the pool's return path cleared the session-level setting (DISCARD ALL)", v in (None, ""), v)
    check("dates still parse after DISCARD ALL resets the session", d == datetime.date(2026, 1, 2), d)

    # The thread-local reuse path (database.get_connection) DISCARDs too.
    with D.as_user(A):
        tl = database.get_connection()
        tl.execute("SELECT set_config('hh.user_id', %s, false)", (str(B),))
        tl.commit()
        check("the session value really was left behind (so the next check means something)",
              _session_value(tl._conn) == str(B))
        tl2 = database.get_connection()
        check("get_connection hands this thread the same connection back", tl2 is tl)
        check("and its reuse path cleared the session-level setting (DISCARD ALL)",
              _session_value(tl2._conn) in (None, ""), _session_value(tl2._conn))
    database.release_thread_connection()

    # Savepoints: never re-bound inside a transaction, so nothing to revert.
    with D.as_user(A):
        cur = c.cursor()
        cur.execute(f"SELECT count(*) FROM {TABLE}")
        cur.execute("SAVEPOINT s")
    token = D._principal.set(D.Person(B))
    try:
        e = _err(lambda: c.cursor().execute(f"SELECT body FROM {TABLE}"))
        check("a different person inside A's open transaction raises PrincipalChanged (finding 1)",
              "PrincipalChanged" in e, e)
    finally:
        D._principal.reset(token)
    with D.as_user(A):
        cur = c.cursor()
        cur.execute("ROLLBACK TO SAVEPOINT s")
        cur.execute("SELECT current_setting('hh.user_id')")
        check("after ROLLBACK TO SAVEPOINT the server is still bound to A", cur.fetchone()[0] == str(A))
        check("and A still sees only A's rows", _bodies(c) == ["a-note"])
    c.rollback()

    # Named cursors: bound before DECLARE; FETCH can't see another binding.
    with D.as_user(A):
        nc = c.cursor(name="probe_nc")
        nc.execute(f"SELECT body FROM {TABLE} ORDER BY body")
    token = D._principal.set(D.Person(B))
    try:
        e = _err(lambda: c.cursor().execute("SELECT 2"))
        check("switching person while a named cursor is open raises", "PrincipalChanged" in e, e)
    finally:
        D._principal.reset(token)
    check("the named cursor FETCHes A's rows only", [r[0] for r in nc.fetchall()] == ["a-note"])
    nc.close()
    c.rollback()

    e = _err(lambda: c.cursor(name="held", withhold=True))
    check("WITH HOLD is refused (keyword)", "WITH HOLD" in e, e)
    e = _err(lambda: c.cursor("held2", None, None, True))
    check("WITH HOLD is refused (positional)", "WITH HOLD" in e, e)
    c.close()


def test_types():
    from backend.services import db_context as D
    ac = _app(autocommit=True)
    with D.as_user(A):
        check("autocommit: every statement bound, A sees A's rows", _bodies(ac) == ["a-note"])
    check("autocommit: no person, zero rows", _bodies(ac) == [])
    ac.close()

    ac = _app(autocommit=True)
    with D.as_user(A):
        cur = ac.cursor()
        cur.executemany(f"INSERT INTO {TABLE} (user_id, body) VALUES (%s, %s)", [(A, "a-acem1"), (A, "a-acem2")])
        cur.execute(f"SELECT count(*) FROM {TABLE} WHERE body LIKE 'a-acem%%'")
        check("bound + autocommit executemany: each row bound, A's rows go in", cur.fetchone()[0] == 2)
        cur.execute(f"DELETE FROM {TABLE} WHERE body LIKE 'a-acem%%'")
        e = _err(lambda: cur.executemany(f"INSERT INTO {TABLE} (user_id, body) VALUES (%s, %s)", [(B, "b-acem")]))
        check("bound + autocommit executemany: B's row refused", "row-level security" in e, e)
    ac.close()

    c = _app()
    q_a = psycopg2.sql.SQL("SELECT body FROM {} WHERE user_id = {}").format(
        psycopg2.sql.Identifier(TABLE), psycopg2.sql.Literal(A))
    q_b = psycopg2.sql.SQL("SELECT body FROM {} WHERE user_id = {}").format(
        psycopg2.sql.Identifier(TABLE), psycopg2.sql.Literal(B))
    with D.as_user(A):
        for factory in (psycopg2.extras.RealDictCursor, psycopg2.extras.DictCursor, None):
            name = factory.__name__ if factory else "default cursor"
            cur = c.cursor(cursor_factory=factory) if factory else c.cursor()
            cur.execute(q_a)
            got = [r["body"] if factory else r[0] for r in cur.fetchall()]
            check(f"Composable, {name}: A's own rows come back to A", got == ["a-note"], got)
            cur.execute(q_b)
            check(f"Composable, {name}: B's rows invisible to A", cur.fetchall() == [])
        c.rollback()
        cur = c.cursor()
        psycopg2.extras.execute_values(cur, f"INSERT INTO {TABLE} (user_id, body) VALUES %s",
                                       [(A, "a-ev1"), (A, "a-ev2")])
        check("execute_values (bytes) inserts A's rows", cur.rowcount == 2)
        c.rollback()
        e = _err(lambda: psycopg2.extras.execute_values(cur, f"INSERT INTO {TABLE} (user_id, body) VALUES %s",
                                                        [(B, "b-ev")]))
        check("execute_values can't insert B's row", "row-level security" in e, e)
        c.rollback()
        cur.executemany(f"INSERT INTO {TABLE} (user_id, body) VALUES (%s, %s)", [(A, "a-em1"), (A, "a-em2")])
        cur.execute(f"SELECT count(*) FROM {TABLE} WHERE body LIKE 'a-em%%'")
        check("executemany is bound", cur.fetchone()[0] == 2)
        c.rollback()
        e = _err(lambda: cur.execute(42))
        check("an unknown query type raises TypeError", "TypeError" in e, e)
        c.rollback()
    c.close()


def test_copy():
    from backend.services import db_context as D
    c = _app()
    with D.as_user(A):
        cur = c.cursor()
        e = _err(lambda: cur.copy_from(io.StringIO(f"{A}\ta-copy\n"), TABLE, columns=("user_id", "body")))
        check("COPY FROM straight into a policed table is refused by Postgres (finding 3)",
              "row-level security" in e.lower() or "not supported" in e.lower(), e)
        c.rollback()
        n = D.copy_via_temp(cur, TABLE, ("user_id", "body"), io.StringIO(f"{A}\ta-copy1\n{A}\ta-copy2\n"))
        cur.execute(f"SELECT count(*) FROM {TABLE} WHERE body LIKE 'a-copy%%'")
        check("copy_via_temp loads A's rows through INSERT … SELECT", n == 2 and cur.fetchone()[0] == 2)
        c.rollback()
        e = _err(lambda: D.copy_via_temp(cur, TABLE, ("user_id", "body"), io.StringIO(f"{B}\tb-copy\n")))
        check("copy_via_temp refuses a row for B (WITH CHECK)", "row-level security" in e, e)
        c.rollback()
    ac = _app(autocommit=True)
    with D.as_user(A):
        e = _err(lambda: ac.cursor().copy_expert(f"COPY {TABLE} (user_id, body) FROM STDIN",
                                                  io.StringIO(f"{A}\tx\n")))
        check("COPY on an autocommit connection is refused (the binding can't reach it)",
              "need a transaction" in e, e)
    ac.close()
    c.close()


def test_ensure_reader():
    from backend.services import db_context as D
    from backend.services.sql_reader import scram_verifier
    good = scram_verifier("a" * 64)
    c = _app()
    with D.as_user(A):
        cur = c.cursor()
        cur.execute("CREATE TEMP TABLE pg_roles (rolname text)")
        cur.execute("INSERT INTO pg_roles VALUES (%s)", (f"hh_reader_{A}",))
        cur.execute("SELECT hh_admin.ensure_reader(%s, %s)", (A, good))
        c.commit()
    a = _admin(TEST_DB)
    ac = a.cursor()
    ac.execute("SELECT rolcanlogin, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = %s", (f"hh_reader_{A}",))
    row = ac.fetchone()
    check("ensure_reader made A's reader despite a temp pg_roles claiming it exists (pg_temp last)",
          row == (True, False, False), row)
    ac.execute("SELECT pg_has_role(%s, 'hh_readers', 'MEMBER')", (f"hh_reader_{A}",))
    check("and put it in hh_readers", ac.fetchone()[0])
    with D.as_user(A):
        cur = c.cursor()
        e = _err(lambda: cur.execute("SELECT hh_admin.ensure_reader(%s, %s)", (B, good)))
        check("bound to A, B's reader is refused", "own reader" in e, e)
        c.rollback()
        for bad in ("SCRAM-SHA-256$4096:x$y:z", good + "x", good.replace("SCRAM-SHA-256", "md5"),
                    good + "' SUPERUSER --"):
            e = _err(lambda: cur.execute("SELECT hh_admin.ensure_reader(%s, %s)", (A, bad)))
            check(f"a malformed verifier is refused ({bad[:24]}…)", "not a SCRAM-SHA-256 verifier" in e, e)
            c.rollback()
    e = _err(lambda: c.cursor().execute("SELECT hh_admin.ensure_reader(%s, %s)", (A, good)))
    check("with no person bound, refused", "own reader" in e, e)
    c.rollback()
    c.close()
    a.close()


def test_pool_and_rls_state():
    from backend import database
    from backend.services import db_context as D
    conn = database.get_db_connection()
    check("the pool hands out HHConnections (connection_factory)", isinstance(conn._conn, D.HHConnection),
          type(conn._conn).__name__)
    with D.as_user(A):
        v = conn.execute("SELECT current_setting('hh.user_id', true) AS v").fetchone()["v"]
        check("a pool connection bound as A carries hh.user_id = A (the pool is the owner, so RLS "
              "itself is proven on hh_app above)", v == str(A), v)
    conn.rollback()
    v = conn.execute("SELECT current_setting('hh.user_id', true) AS v").fetchone()["v"]
    check("and with nobody, the empty value", v in (None, ""), v)
    conn.release()
    check("/health's rls for this pool (the owner) reads bypassed", database.rls_state() == "bypassed",
          database.rls_state())
    c = _app()
    check("read_rls_state on hh_app reads applies", database.read_rls_state(c) == "applies")
    c.close()
    o = psycopg2.connect(OWNER_URL)
    check("read_rls_state on the owner reads bypassed", database.read_rls_state(o) == "bypassed")
    o.close()


def test_threads():
    """One connection, two threads (the MCP tools' shape): a statement from
    another thread inside an open transaction raises; the lock spans decide
    and execute, so a decision can't be overtaken (security a1 review)."""
    import threading
    from backend.services import db_context as D
    c = _app(autocommit=True)
    result = {}

    def b_statement():
        with D.as_user(B):
            result["b"] = _err(lambda: c.cursor().execute(f"SELECT body FROM {TABLE}"))
    with c._hh_lock:                                  # A holds the connection, as a statement would
        c.autocommit = False                          # A enters transaction()
        with D.as_user(A):
            first = _bodies(c)                        # BEGIN, bound to A
        t = threading.Thread(target=b_statement)
        t.start()
        t.join(0.3)
        check("B's statement waits for the connection while A holds it", t.is_alive())
    t.join(5)
    check("B's statement, landing inside A's open transaction, raises", "PrincipalChanged" in result.get("b", ""),
          result)
    with D.as_user(A):
        second = _bodies(c)
        cur = c.cursor()
        cur.execute("SELECT current_setting('hh.user_id')")
        bound = cur.fetchone()[0]
    check("A's transaction stays bound to A and sees only A's rows",
          first == second == ["a-note"] and bound == str(A), (first, second, bound))

    def same_person_other_thread():
        with D.as_user(A):
            result["a2"] = _err(lambda: c.cursor().execute("SELECT 2"))
    t = threading.Thread(target=same_person_other_thread)
    t.start()
    t.join(5)
    check("even the same person, from another thread, can't join A's open transaction",
          "another thread" in result.get("a2", ""), result.get("a2"))
    c.rollback()
    c.autocommit = True

    def after():
        with D.as_user(B):
            result["b2"] = _bodies(c)
    t = threading.Thread(target=after)
    t.start()
    t.join(5)
    check("once A's transaction is over, B's statement runs as B", result.get("b2") == ["b-note"], result)
    c.close()

    # MCP's wrapper takes the transaction lock for a plain statement too.
    import dna_server as M
    w = M.PostgresConnectionWrapper(_app(autocommit=True))
    done = threading.Event()

    def plain():
        with D.as_user(A):
            w.execute(f"SELECT body FROM {TABLE}")
        done.set()
    with M._pg_tx_lock:
        t = threading.Thread(target=plain)
        t.start()
        waited = not done.wait(0.3)
    t.join(5)
    check("PostgresConnectionWrapper.execute waits for _pg_tx_lock (an open transaction())",
          waited and done.is_set())
    w._conn.close()


def test_mcp_wrapper_locks():
    """MCP's wrapper: tool B's commit()/rollback() can't end tool A's open
    transaction(), and get_db's liveness probe waits for it instead of
    failing (a1 re-review)."""
    import threading
    import time
    import dna_server as M
    from backend.services import db_context as D

    def run(a_raises, b_call):
        w = M.PostgresConnectionWrapper(_app(autocommit=True))
        order, in_txn, b_started = [], threading.Event(), threading.Event()

        def a_work():
            with D.as_user(A):
                try:
                    with w.transaction():
                        w.execute(f"INSERT INTO {TABLE} (user_id, body) VALUES (?, 'a-tx1')", (A,))
                        in_txn.set()
                        b_started.wait(2)
                        time.sleep(0.3)
                        w.execute(f"INSERT INTO {TABLE} (user_id, body) VALUES (?, 'a-tx2')", (A,))
                        # Still holding the lock: after it, B can finish first
                        # on a loaded machine without anything being wrong.
                        order.append("a-done")
                        if a_raises:
                            raise RuntimeError("A's transaction fails at its end")
                except RuntimeError:
                    pass

        def b_work():
            in_txn.wait(2)
            b_started.set()
            with D.as_user(B):
                getattr(w, b_call)()
            order.append(f"b-{b_call}")
        ta, tb = threading.Thread(target=a_work), threading.Thread(target=b_work)
        ta.start()
        tb.start()
        ta.join(30)
        tb.join(30)
        with D.as_user(A):
            n = w.execute(f"SELECT count(*) AS n FROM {TABLE} WHERE body LIKE 'a-tx%'").fetchone()["n"]
            w.execute(f"DELETE FROM {TABLE} WHERE body LIKE 'a-tx%'")
        w._conn.close()
        return order, n

    order, n = run(a_raises=True, b_call="commit")
    check("tool B's commit() waits until tool A's transaction() has ended",
          order == ["a-done", "b-commit"], order)
    check("and can't commit A's half-done work: A's failed transaction leaves nothing", n == 0, n)
    order, n = run(a_raises=False, b_call="rollback")
    check("tool B's rollback() waits too", order == ["a-done", "b-rollback"], order)
    check("and can't undo A's work: both of A's rows are there", n == 2, n)

    # get_db's liveness probe, from tool B, while tool A is inside transaction().
    saved = M._pg_conn
    M._pg_conn = _app(autocommit=True)
    try:
        in_txn, result = threading.Event(), {}

        def a_hold():
            with D.as_user(A):
                w = M.get_db()
                with w.transaction():
                    w.execute(f"SELECT body FROM {TABLE}")
                    in_txn.set()
                    time.sleep(0.4)
            result["a_done"] = time.monotonic()

        def b_get_db():
            in_txn.wait(2)
            with D.as_user(B):
                try:
                    M.get_db()
                    result["b"] = "ok"
                except Exception as e:  # noqa: BLE001
                    result["b"] = type(e).__name__
            result["b_done"] = time.monotonic()
        ta, tb = threading.Thread(target=a_hold), threading.Thread(target=b_get_db)
        ta.start()
        tb.start()
        ta.join(5)
        tb.join(5)
        check("get_db's probe from tool B during A's transaction() waits and succeeds "
              "(not DatabaseUnavailable)", result.get("b") == "ok" and result.get("b_done", 0) >= result.get("a_done", 1),
              result)
    finally:
        M._pg_conn.close()
        M._pg_conn = saved


def test_autocommit_flip():
    """Decided in autocommit, autocommit turned off before the statement ran:
    the transaction psycopg2 opened still gets an owner thread (a1 re-review)."""
    import threading
    from backend.services import db_context as D
    c = _app(autocommit=True)
    orig = D._HookMixin._hh_decide

    def flip(self, text):
        d = orig(self, text)
        if "flip_probe" in str(text):
            self.connection.autocommit = False
        return d
    D._HookMixin._hh_decide = flip
    try:
        with D.as_user(A):
            c.cursor().execute("SELECT 'flip_probe'")
    finally:
        D._HookMixin._hh_decide = orig
    check("the flipped statement opened a transaction", not c.autocommit
          and c.info.transaction_status != psycopg2.extensions.TRANSACTION_STATUS_IDLE)
    check("and this thread owns it", c._hh_thread == threading.get_ident(), c._hh_thread)
    result = {}

    def other():
        with D.as_user(A):
            result["e"] = _err(lambda: c.cursor().execute("SELECT 2"))
    t = threading.Thread(target=other)
    t.start()
    t.join(5)
    check("so another thread's statement inside it is refused", "another thread" in result.get("e", ""), result)
    c.rollback()
    c.close()


def _upkeep():
    """app_rls upkeep with dna_server's real lists, as startup runs it."""
    import dna_server as M
    from backend.services import app_rls
    o = psycopg2.connect(OWNER_URL)
    try:
        r = app_rls.ensure(o, M.reader_lists())
    finally:
        o.close()
    return r


def test_real_tables():
    """The app's policies on the real tables (HUD-438 a2), read as hh_app."""
    from backend.services import db_context as D
    r = _upkeep()
    check("app upkeep applies with nothing failed", not r["failed"] and r["skipped"] is None and r["changed"], r)
    check("and a second run changes nothing", _upkeep()["changed"] == [])
    o = psycopg2.connect(OWNER_URL)
    oc = o.cursor()
    oc.execute("INSERT INTO clinvar_annotations (rsid, chrom, pos, ref, alt, clinical_significance) "
               "VALUES ('rs9001', '1', 100, 'A', 'G', 'Pathogenic')")
    for uid, gt in ((A, "A/T"), (B, "A/T")):
        oc.execute("INSERT INTO variants (user_id, rsid, chrom, pos, ref, alt, genotype) "
                   "VALUES (%s, 'rs9001', '1', 100, 'A', 'T', %s)", (uid, gt))
    oc.execute("INSERT INTO blood_test_reports (user_id, test_date) VALUES (%s, '2026-01-01') RETURNING id", (A,))
    report_a = oc.fetchone()[0]
    oc.execute("INSERT INTO blood_test_reports (user_id, test_date) VALUES (%s, '2026-01-01') RETURNING id", (B,))
    report_b = oc.fetchone()[0]
    oc.execute("INSERT INTO blood_test_results (report_id, biomarker_name) VALUES (%s, 'a-marker'), (%s, 'b-marker')",
               (report_a, report_b))
    oc.execute("INSERT INTO tasks (title) VALUES ('team-task')")
    o.commit()

    c = _app()
    with D.as_user(A):
        cur = c.cursor()
        cur.execute("SELECT DISTINCT user_id FROM variants")
        check("as A, variants (a real owned table) shows only A's rows", [r[0] for r in cur.fetchall()] == [A])
        cur.execute("SELECT DISTINCT user_id FROM user_clinvar_rsid_decoys")
        check("the owner-owned decoys view, now security_invoker, shows only A's rows to A",
              [r[0] for r in cur.fetchall()] == [A])
        cur.execute("SELECT biomarker_name FROM blood_test_results ORDER BY 1")
        check("a parent-owned child shows only rows under A's own parent",
              [r[0] for r in cur.fetchall()] == ["a-marker"])
        c.rollback()
        e = _err(lambda: c.cursor().execute(
            "INSERT INTO blood_test_results (report_id, biomarker_name) VALUES (%s, 'x')", (report_b,)))
        check("as A, a child can't be attached to B's parent (WITH CHECK through the parent)",
              "row-level security" in e, e)
        c.rollback()
        cur = c.cursor()
        cur.execute("SELECT count(*) FROM tasks")
        check("a person's request sees none of the team workspace", cur.fetchone()[0] == 0)
        c.rollback()
        e = _err(lambda: c.cursor().execute("SELECT count(*) FROM user_clinvar_variants"))
        check("a materialized view isn't granted to hh_app at all", "permission denied" in e, e)
        c.rollback()
        e = _err(lambda: c.cursor().execute("SELECT count(*) FROM biomarker_review_queue"))
        check("nor is an auth table without a user_id", "permission denied" in e, e)
        c.rollback()
        cur = c.cursor()
        cur.execute("SELECT id FROM users")
        check("users: A's own row only", [r[0] for r in cur.fetchall()] == [A])
        c.rollback()
        e = _err(lambda: c.cursor().execute("DELETE FROM users WHERE id = %s", (A,)))
        check("users: hh_app can't delete even its own row (deletion is a cross-user reason)",
              "permission denied" in e, e)
        c.rollback()
        cur = c.cursor()
        cur.execute("UPDATE users SET activated_at = now() WHERE id = %s", (A,))
        check("users: hh_app may update the columns the app writes", cur.rowcount == 1)
        c.rollback()
        for col, val in (("kind", "agent"), ("email", "someone@else.test"), ("slug", "a1"), ("id", 999)):
            e = _err(lambda: c.cursor().execute(f"UPDATE users SET {col} = %s WHERE id = %s", (val, A)))
            check(f"users: but not {col} (a person can't make themselves an agent or someone else)",
                  "permission denied" in e, e)
            c.rollback()
        e = _err(lambda: c.cursor().execute(
            "INSERT INTO users (id, email, kind) VALUES (%s, 'new@app-rls.test', 'person')", (A + 50,)))
        check("users: hh_app can't create a row for another id", "permission denied" in e
              or "row-level security" in e, e)
        c.rollback()
        cur = c.cursor()
        cur.execute("SELECT pg_get_expr(polqual, polrelid), pg_get_expr(polwithcheck, polrelid) FROM pg_policy "
                    "WHERE polrelid = 'public.users'::regclass AND polname = 'hh_app_own_rows'")
        qual, withcheck = cur.fetchone()
        check("users' stored policy checks writes on id = me, exactly as it filters reads (QA Q2)",
              withcheck == qual and "hh_app_user_id" in (withcheck or ""), (qual, withcheck))
        c.rollback()
        cur = c.cursor()
        cur.execute("INSERT INTO geocode_cache (lat_key, lon_key, place) VALUES (51.5, -0.1, 'probe') "
                    "ON CONFLICT (lat_key, lon_key) DO NOTHING")
        cur.execute("SELECT place FROM geocode_cache WHERE lat_key = 51.5 AND lon_key = -0.1")
        check("geocode_cache: hh_app reads and inserts a cell", cur.fetchone()[0] == "probe")
        c.commit()
        for stmt in ("UPDATE geocode_cache SET place = 'x' RETURNING *", "DELETE FROM geocode_cache"):
            e = _err(lambda: c.cursor().execute(stmt))
            check(f"geocode_cache: but can't {stmt.split()[0]} (a grid of places people have been)",
                  "permission denied" in e, e)
            c.rollback()
        e = _err(lambda: c.cursor().execute("SELECT count(*) FROM snpedia_annotations"))
        check("carried reference tables: hh_app reads them", "permission denied" not in e, e)
        c.rollback()
        cur = c.cursor()
        cur.execute("SELECT view_name, refreshed FROM hh_admin.refresh_genome_views()")
        rows = cur.fetchall()
        check("hh_app can refresh the genome views through the fixed-list definer",
              rows and all(r[1] for r in rows), rows)
        from backend.services.genome_views import GENOME_VIEWS
        check("the function refreshes exactly genome_views.GENOME_VIEWS, in order (QA Q7)",
              [r[0] for r in rows] == list(GENOME_VIEWS), [r[0] for r in rows])
        c.rollback()
        # Concurrent SELECTs do NOT block CONCURRENTLY refresh (HUD-529 / m259).
        reader = psycopg2.connect(OWNER_URL)
        reader.cursor().execute("SELECT count(*) FROM public.variant_density_1mb")
        cur = c.cursor()
        cur.execute("SET LOCAL lock_timeout = '500ms'")
        cur.execute("SELECT view_name, refreshed, error FROM hh_admin.refresh_genome_views()")
        got_concurrent = {r[0]: (r[1], r[2]) for r in cur.fetchall()}
        reader.rollback()
        reader.close()
        c.rollback()
        check("concurrent SELECT does not block refresh_genome_views (CONCURRENTLY)",
              got_concurrent and all(v[0] for v in got_concurrent.values()), got_concurrent)

        # One view whose refresh errors (held by another session's exclusive
        # refresh past the lock timeout): reported as not refreshed, the others
        # still rebuild.
        holder = psycopg2.connect(OWNER_URL)
        # An uncommitted REFRESH holds ACCESS EXCLUSIVE on variant_density_1mb,
        # which conflicts even with CONCURRENTLY's EXCLUSIVE lock.
        holder.cursor().execute("REFRESH MATERIALIZED VIEW public.variant_density_1mb")
        cur = c.cursor()
        cur.execute("SET LOCAL lock_timeout = '200ms'")
        cur.execute("SELECT view_name, refreshed, error FROM hh_admin.refresh_genome_views()")
        got = {r[0]: (r[1], r[2]) for r in cur.fetchall()}
        holder.rollback()
        holder.close()
        c.rollback()
        check("a view whose refresh fails is reported failed, with the others still refreshed",
              got.get("variant_density_1mb", (True,))[0] is False
              and all(v[0] for k, v in got.items() if k != "variant_density_1mb"), got)
    # A missing view, through the Python path every caller uses: None, not success.
    oc.execute("ALTER MATERIALIZED VIEW public.genome_clinvar_hits RENAME TO genome_clinvar_hits_away")
    o.commit()
    from backend.services.genome_views import refresh_genome_views
    with D.as_user(A):
        res = refresh_genome_views()
    oc.execute("ALTER MATERIALIZED VIEW public.genome_clinvar_hits_away RENAME TO genome_clinvar_hits")
    o.commit()
    check("refresh_genome_views skips a view that no longer exists (it holds nobody's rows), not a failure",
          res.get("genome_clinvar_hits") is not None and res.get("user_clinvar_variants") is not None, res)
    with D.as_user(9001, "agent"):
        cur = c.cursor()
        cur.execute("SELECT title FROM tasks")
        check("an agent principal sees the team workspace", [r[0] for r in cur.fetchall()] == ["team-task"])
        c.rollback()
    c.close()

    # A policy with no TO clause is stored as PUBLIC and applies to hh_app:
    # shown to leak the team workspace to a person, and named by upkeep.
    from backend.services import app_rls
    import dna_server as M
    oc.execute("CREATE POLICY hh_probe_public ON public.tasks FOR SELECT USING (true)")
    o.commit()
    c = _app()
    with D.as_user(A):
        cur = c.cursor()
        cur.execute("SELECT title FROM tasks")
        leaked = [r[0] for r in cur.fetchall()]
    c.rollback()
    c.close()
    check("a PUBLIC policy hands a person the team workspace (why the catalog fails on it)",
          leaked == ["team-task"], leaked)
    st = app_rls.read(oc)
    o.rollback()
    want = app_rls.desired_from_lists({n: {"kind": r["kind"], "has_user_id": r["has_user_id"], "columns": r["columns"]}
                                       for n, r in st["relations"].items()}, M.reader_lists())
    check("app_rls.open_policies names it", ("tasks", "hh_probe_public", ("public",)) in app_rls.open_policies(st, want))
    import logging

    class _Catch(logging.Handler):
        def __init__(self):
            super().__init__(logging.ERROR)
            self.lines = []

        def emit(self, record):
            self.lines.append(record.getMessage())
    catch = _Catch()
    logging.getLogger("backend.services.app_rls").addHandler(catch)
    try:
        _upkeep()
    finally:
        logging.getLogger("backend.services.app_rls").removeHandler(catch)
    check("and upkeep says so at ERROR (it doesn't drop what it didn't make)",
          any("tasks.hh_probe_public" in line for line in catch.lines), catch.lines)
    oc.execute("DROP POLICY hh_probe_public ON public.tasks")
    o.commit()

    # The owner-owned view, shown to leak without security_invoker.
    oc.execute("ALTER VIEW user_clinvar_rsid_decoys RESET (security_invoker)")
    o.commit()
    c = _app()
    with D.as_user(A):
        cur = c.cursor()
        cur.execute("SELECT DISTINCT user_id FROM user_clinvar_rsid_decoys ORDER BY 1")
        leaked = [r[0] for r in cur.fetchall()]
    c.rollback()
    c.close()
    check("without security_invoker the same view hands A B's rows too (why m244 sets it)",
          leaked == [A, B], leaked)
    oc.execute("ALTER VIEW user_clinvar_rsid_decoys SET (security_invoker = true)")
    o.commit()
    o.close()


def test_upkeep_under_a_held_lock():
    """An idle transaction elsewhere holding a lock on one policed table (QA
    Q5): app upkeep must not hang past its lock_timeout, must report that
    table as not updated, carry on with the rest, and never fail startup.
    The same backoff sql_reader has (HUD-91)."""
    import threading
    import time
    import dna_server as M
    from backend.services import app_rls
    o = psycopg2.connect(OWNER_URL)
    oc = o.cursor()
    # Give upkeep work on two tables: one we'll hold, one we won't.
    oc.execute("DROP POLICY hh_app_own_rows ON public.daily_diary")
    oc.execute("DROP POLICY hh_app_own_rows ON public.food_log")
    o.commit()
    holder = psycopg2.connect(OWNER_URL)
    holder.cursor().execute("SELECT count(*) FROM public.daily_diary")   # ACCESS SHARE, held while idle
    saved = app_rls.LOCK_TIMEOUT
    app_rls.LOCK_TIMEOUT = "300ms"
    # If upkeep ever waits without a timeout, end the wait: the checks below
    # then fail on how long it took, instead of this test hanging for good.
    watchdog = threading.Timer(20.0, holder.rollback)
    watchdog.start()
    try:
        t0 = time.monotonic()
        r = _upkeep()
        took = time.monotonic() - t0
        check("upkeep with a held table doesn't hang past its lock timeout", took < 10, took)
        check("the held table is reported as not updated", "daily_diary" in r["failed"]
              and "lock" in r["failed"]["daily_diary"].lower(), r["failed"])
        check("and the rest carries on: the other table was fixed", "food_log" in r["changed"], r["changed"])
        t0 = time.monotonic()
        retried = []
        real_retry = app_rls.retry_failed
        app_rls.retry_failed = lambda conn, lists, failed: retried.append(sorted(failed)) or []
        try:
            err = _err(M.prepare_sql_readers)
        finally:
            app_rls.retry_failed = real_retry
        check("startup upkeep (prepare_sql_readers) returns, it doesn't raise, while the lock is held",
              err == "" and time.monotonic() - t0 < 30, (err, time.monotonic() - t0))
        check("and it goes back for the table it couldn't reach", retried == [["daily_diary"]], retried)
    finally:
        watchdog.cancel()
        watchdog.join()
        app_rls.LOCK_TIMEOUT = saved
        holder.rollback()
        holder.close()
    # The boot's own retries, with nobody running upkeep by hand: the holder
    # lets go between tries, as a long query would.
    relock = psycopg2.connect(OWNER_URL)
    relock.cursor().execute("SELECT count(*) FROM public.daily_diary")
    admin = psycopg2.connect(OWNER_URL)
    saved_lock, saved_delays = app_rls.LOCK_TIMEOUT, app_rls.UPKEEP_RETRY_S
    app_rls.LOCK_TIMEOUT, app_rls.UPKEEP_RETRY_S = "300ms", (1, 2, 3)
    slept = []

    def wait(delay):
        slept.append(delay)
        if delay == 2:
            relock.rollback()       # released before the second retry
    try:
        left = app_rls.retry_failed(admin, M.reader_lists(), ["daily_diary"], sleep=wait)
    finally:
        app_rls.LOCK_TIMEOUT, app_rls.UPKEEP_RETRY_S = saved_lock, saved_delays
        relock.rollback()
        relock.close()
        admin.close()
    check("the retries repair the held table on their own, and stop once it's done", left == [] and slept == [1, 2],
          (left, slept))
    r = _upkeep()
    check("after which upkeep has nothing left there", "daily_diary" not in r["changed"] and not r["failed"], r)
    oc.execute("SELECT count(*) FROM pg_policy WHERE polrelid = 'public.daily_diary'::regclass "
               "AND polname = 'hh_app_own_rows'")
    check("and the policy is back", oc.fetchone()[0] == 1)
    o.rollback()
    o.close()


def test_stale_app_policy_heals_on_the_reader_path():
    """QA a2a #1, the exact sequence: an app policy on food_log is stale (its
    text changed), a lock is held on food_log while startup upkeep runs (so
    neither app upkeep nor reader upkeep can fix it), the lock is released,
    then a reader query. A stale policy naming only an app role can't apply
    to a reader, so the query runs throughout, and the reader path repairs
    the app's policy itself, after the backoff. One opened to PUBLIC could
    apply to a reader, and that still refuses."""
    import threading
    import time
    import dna_server as M
    from backend.services import app_rls, sql_reader
    o = psycopg2.connect(OWNER_URL)
    oc = o.cursor()
    oc.execute("COMMENT ON POLICY hh_app_own_rows ON public.food_log IS 'hh_app_own_rows v1 using=stale'")
    o.commit()
    holder = psycopg2.connect(OWNER_URL)
    holder.cursor().execute("SELECT count(*) FROM public.food_log")
    saved = (app_rls.LOCK_TIMEOUT, app_rls.UPKEEP_RETRY_S, sql_reader.UPKEEP_LOCK_TIMEOUT, sql_reader.UPKEEP_BACKOFF_S)
    app_rls.LOCK_TIMEOUT, app_rls.UPKEEP_RETRY_S, sql_reader.UPKEEP_LOCK_TIMEOUT, sql_reader.UPKEEP_BACKOFF_S = "300ms", (), "300ms", 1.0
    watchdog = threading.Timer(20.0, holder.rollback)   # as above: fail, never hang
    watchdog.start()
    try:
        sql_reader.forget_schema()
        M.prepare_sql_readers()                 # startup, with the lock held: can't fix food_log
        before = _err(lambda: M._ensure_reader(A))
        check("with the lock held and a stale policy naming only hh_app, reader queries still run", before == "", before)
        watchdog.cancel()
        watchdog.join()
        holder.rollback()                       # the lock is released
        holder.close()
        holder = None
        time.sleep(1.2)                         # past the backoff
        after = _err(lambda: M._ensure_reader(A))
        check("once it's released, the next reader query runs: the reader path repaired the app's policy",
              after == "", after)
        st = app_rls.read(oc)
        o.rollback()
        p = next(x for x in st["policies"]["food_log"] if x["name"] == "hh_app_own_rows")
        check("and food_log's hh_app_own_rows carries today's marker again", p["comment"] != "hh_app_own_rows v1 using=stale")
        # The same name, opened past the app's roles: a reader is in PUBLIC.
        oc.execute("ALTER POLICY hh_app_own_rows ON public.food_log TO PUBLIC")
        o.commit()
        holder = psycopg2.connect(OWNER_URL)
        holder.cursor().execute("SELECT count(*) FROM public.food_log")
        sql_reader.forget_schema()
        wide = _err(lambda: M._ensure_reader(A))
        check("a stale app policy opened to PUBLIC still refuses reader queries", "ReaderSchemaUnsafe" in wide
              or "not in place" in wide, wide)
        holder.rollback()
        holder.close()
        holder = None
        time.sleep(1.2)
        sql_reader.forget_schema()
        M.prepare_sql_readers()
    finally:
        watchdog.cancel()
        watchdog.join()
        app_rls.LOCK_TIMEOUT, app_rls.UPKEEP_RETRY_S, sql_reader.UPKEEP_LOCK_TIMEOUT, sql_reader.UPKEEP_BACKOFF_S = saved
        sql_reader.forget_schema()
        if holder is not None:
            holder.rollback()
            holder.close()
        o.close()


def m245_views_and_functions():
    """hh_app sees only the bound person through the matview views; the two
    definer functions answer only to their own reason, as the runtime roles."""
    from backend.services import db_context as D
    o = psycopg2.connect(OWNER_URL)
    o.autocommit = True
    oc = o.cursor()
    oc.execute("INSERT INTO clinvar_annotations (rsid, chrom, pos, ref, alt, clinical_significance) "
               "VALUES ('rs9045', '1', 450, 'A', 'G', 'Pathogenic')")
    for uid in (A, B):
        oc.execute("INSERT INTO variants (user_id, rsid, chrom, pos, ref, alt, genotype, zygosity) "
                   "VALUES (%s, 'rs9045', '1', 450, 'A', 'G', 'A/G', 'heterozygous')", (uid,))
    oc.execute("REFRESH MATERIALIZED VIEW public.user_clinvar_variants")
    oc.execute("REFRESH MATERIALIZED VIEW public.variant_density_1mb")
    oc.execute("SELECT count(DISTINCT user_id) FROM public.user_clinvar_variants")
    check("the matview holds more than one person (the point of the check)", oc.fetchone()[0] >= 2)
    c = _app()
    try:
        for view in ("user_clinvar_variants_own", "variant_density_1mb_own"):
            with D.as_user(A):
                cur = c.cursor()
                cur.execute(f"SELECT DISTINCT user_id FROM public.{view}")
                seen = {r[0] for r in cur.fetchall()}
                c.rollback()
            check(f"{view}: hh_app sees only the bound person", seen == {A}, seen)
        err = _err(lambda: c.cursor().execute("SELECT count(*) FROM public.user_clinvar_variants"))
        c.rollback()
        check("hh_app has no grant on the matview itself", "permission denied" in err, err)
    finally:
        c.close()
    ops = psycopg2.connect(f"postgresql://hh_ops:{APP_PASSWORD}@{HOST}:{PORT}/{TEST_DB}", connection_factory=D.HHConnection)
    try:
        with D.cross_user("sweep.account"):
            err = _err(lambda: ops.cursor().execute("SELECT hh_admin.drop_reader(%s)", (A,)))
            ops.rollback()
            check("drop_reader refuses any other reason", "only account.delete" in err, err)
        with D.cross_user("account.delete", subject=B):
            err = _err(lambda: ops.cursor().execute("SELECT hh_admin.drop_reader(%s)", (A,)))
            ops.rollback()
            check("drop_reader refuses another person", "only account.delete" in err, err)
        with D.cross_user("account.export", subject=A):
            err = _err(lambda: ops.cursor().execute("SELECT hh_admin.drop_reader(%s)", (A,)))
            ops.rollback()
            check("D2: drop_reader refuses a reason with a subject that isn't account.delete", "only account.delete" in err, err)
        with D.cross_user("sweep.account"):
            err = _err(lambda: ops.cursor().execute("SELECT * FROM hh_admin.owner_row_counts('variants')"))
            ops.rollback()
            check("owner_row_counts refuses any other reason", "only costs.snapshot" in err, err)
        with D.cross_user("costs.snapshot"):
            cur = ops.cursor()
            cur.execute("SELECT * FROM hh_admin.owner_row_counts('variants')")
            rows = cur.fetchall()
            ops.rollback()
            check("and answers rows per person to its own", len(rows) >= 2 and all(len(r) == 2 for r in rows), rows)
            err = _err(lambda: ops.cursor().execute("SELECT * FROM hh_admin.owner_row_counts('schema_migrations')"))
            ops.rollback()
            check("and only for a table with an owner", "not a table with an owner" in err, err)
            # D5: a view with a user_id isn't a table or matview. As the owner
            # it would count what the view returns, which isn't the bill.
            err = _err(lambda: ops.cursor().execute("SELECT * FROM hh_admin.owner_row_counts('user_clinvar_variants_own')"))
            ops.rollback()
            check("D5: and not for a view, user_id or not", "not a table with an owner" in err, err)
        # detach_person: only account.delete, for its own subject, while that
        # subject's deletion is open (m245). Its UPDATEs are in role coverage.
        for label, reason, subject, want in (("another reason", "sweep.account", None, "only account.delete"),
                                             ("another person", "account.delete", B, "only account.delete"),
                                             ("no open deletion", "account.delete", A, "while their deletion is open")):
            with D.cross_user(reason, subject=subject):
                err = _err(lambda: ops.cursor().execute("SELECT hh_admin.detach_person(%s)", (A,)))
                ops.rollback()
            check(f"detach_person refuses {label}", want in err, err)
        oc.execute("DELETE FROM account_deletions WHERE user_id = %s", (A,))
        check("(no deletion of A's is open before the next check)", oc.rowcount == 0, oc.rowcount)
        oc.execute("INSERT INTO account_deletions (user_id, status) VALUES (%s, 'running') RETURNING id", (A,))
        opened = oc.fetchone()[0]
        try:
            with D.cross_user("account.delete", subject=A):
                cur = ops.cursor()
                cur.execute("SELECT hh_admin.detach_person(%s)", (A,))
                got = cur.fetchone()[0]
                ops.rollback()
            check("and answers account.delete for its subject once their deletion is open",
                  set(got) == {"tasks", "access_grants", "invite_codes"}, got)
        finally:
            oc.execute("DELETE FROM account_deletions WHERE id = %s", (opened,))
    finally:
        ops.close()
        o.close()


def m245_waits_no_longer_than_its_lock_timeout():
    """A plain REFRESH holds ACCESS EXCLUSIVE on the matview. m245 under it
    must fail fast and unrecorded, not hold up the boot."""
    import importlib
    import time
    from backend.database import ConnectionWrapper
    holder = psycopg2.connect(OWNER_URL)
    holder.cursor().execute("REFRESH MATERIALIZED VIEW public.user_clinvar_variants")   # uncommitted: the lock stays
    conn = psycopg2.connect(OWNER_URL)
    # L1: without its own lock_timeout the migration would wait on the holder
    # forever, and the test with it; this ends it as a different error.
    conn.cursor().execute("SET statement_timeout = '20s'")
    try:
        m = importlib.import_module("backend.migrations.m245_own_matview_views_and_drop_reader")
        t0 = time.monotonic()
        err = _err(lambda: m.migrate(ConnectionWrapper(conn)))
        took = time.monotonic() - t0
        conn.rollback()
        check("m245 behind a held REFRESH gives up at its lock timeout", "lock timeout" in err and took < 15, (err[:90], took))
    finally:
        holder.rollback()
        holder.close()
        conn.close()


def shared_tables_keep_no_rls():
    """biomarker_aliases is on the readers' shared list, which has no reader
    policy: RLS on it would leave run_sql_query with zero rows."""
    from backend.services import db_context as D
    import dna_server as M
    o = psycopg2.connect(OWNER_URL)
    oc = o.cursor()
    oc.execute("INSERT INTO biomarker_registry (canonical_id, display_name) VALUES ('shared_probe', 'Probe') "
               "ON CONFLICT DO NOTHING")
    oc.execute("INSERT INTO biomarker_aliases (raw_name, canonical_id, match_type) "
               "VALUES ('shared-probe', 'shared_probe', 'manual') ON CONFLICT DO NOTHING")
    o.commit()
    _upkeep()
    oc.execute("SELECT c.relname FROM pg_class c WHERE c.relrowsecurity AND c.relname = ANY(%s)",
               (list(M.reader_lists()["shared"]),))
    check("no table on the readers' shared list has RLS on", oc.fetchall() == [])
    o.rollback()
    o.close()
    M._ensure_reader(A)
    columns, rows, _ = M._run_as_reader("SELECT raw_name FROM biomarker_aliases WHERE raw_name = 'shared-probe'", [], A)
    check("a reader sees biomarker_aliases rows", len(rows) == 1, rows)
    c = psycopg2.connect(f"postgresql://hh_ops:{APP_PASSWORD}@{HOST}:{PORT}/{TEST_DB}")
    c.autocommit = True
    cur = c.cursor()
    cur.execute("INSERT INTO biomarker_aliases (raw_name, canonical_id, match_type) VALUES ('shared-probe2', 'shared_probe', 'manual') "
                "ON CONFLICT (raw_name) DO UPDATE SET canonical_id = EXCLUDED.canonical_id, match_type = 'manual'")
    check("hh_ops writes the columns approval writes", cur.rowcount == 1)
    check("and nothing else on it", "permission denied" in _err(lambda: cur.execute("DELETE FROM biomarker_aliases")))
    c.close()


def test_hh_ops():
    from backend.services import db_context as D
    c = psycopg2.connect(f"postgresql://hh_ops:{APP_PASSWORD}@{HOST}:{PORT}/{TEST_DB}",
                         connection_factory=D.HHConnection)
    try:
        cur = c.cursor()
        cur.execute("SELECT count(DISTINCT user_id) FROM variants")
        check("hh_ops with no reason set: zero rows", cur.fetchone()[0] == 0)
        c.rollback()
        D.CROSS_USER_REASONS["test.read"] = D.Reason("test only", reads_all=True)
        _upkeep()
        try:
            with D.cross_user("test.read"):
                cur = c.cursor()
                cur.execute("SELECT count(DISTINCT user_id) FROM variants")
                n = cur.fetchone()[0]
                c.rollback()
                cur = c.cursor()
                cur.execute("DELETE FROM variants")
                e = cur.rowcount
                c.rollback()
                cur = c.cursor()
                cur.execute("SELECT count(*) FROM mcp_tokens")
                e2 = cur.fetchone()[0]
                c.rollback()
        finally:
            del D.CROSS_USER_REASONS["test.read"]
            _upkeep()
        check("hh_ops under a registered reason reads across people", n == 2, n)
        check("but deletes nothing without a reason that lists it", e == 0, e)
        check("and reads nothing on the credential tables", e2 == 0, e2)
    finally:
        c.close()


def _auth_conn():
    return psycopg2.connect(f"postgresql://hh_auth:{APP_PASSWORD}@{HOST}:{PORT}/{TEST_DB}")


def _auth_seed():
    o = psycopg2.connect(OWNER_URL)
    c = o.cursor()
    a_id, b_id = 7301, 7302
    c.execute("INSERT INTO users (id, email, name) VALUES (%s, 'auth-a@test.example', 'A'), "
              "(%s, 'auth-b@test.example', 'B') ON CONFLICT DO NOTHING", (a_id, b_id))
    c.execute("INSERT INTO user_identities (user_id, provider, email, is_primary) VALUES "
              "(%s, 'google', 'auth-alias@test.example', FALSE), (%s, 'google', 'auth-b@test.example', TRUE) "
              "ON CONFLICT DO NOTHING", (a_id, b_id))
    c.execute("INSERT INTO mcp_tokens (id, user_id, token_hash, created_at, expires_at) VALUES "
              "('jti-a', %s, 'h-a', 'now', 'later'), ('jti-b', %s, 'h-b', 'now', 'later') ON CONFLICT DO NOTHING",
              (a_id, b_id))
    c.execute("INSERT INTO oauth_tokens (user_id, service, access_token, refresh_token) "
              "VALUES (%s, 'oura', 'SECRET-A', 'SECRET-R') ON CONFLICT DO NOTHING", (a_id,))
    c.execute("INSERT INTO oauth_states (state, expires_at, flow, params) VALUES "
              "('state-a', now() + interval '1 hour', 'f', '{}'), ('state-b', now() + interval '1 hour', 'f', '{}') "
              "ON CONFLICT DO NOTHING")
    c.execute("INSERT INTO waitlist (email, tracks) VALUES ('wait-a@test.example', '[]'), "
              "('wait-b@test.example', '[]') ON CONFLICT DO NOTHING")
    o.commit()
    o.close()
    return a_id, b_id


def test_hh_auth():
    """hh_auth reaches only the row the presented credential matches, by column."""
    a_id, b_id = _auth_seed()
    _upkeep()
    c = _auth_conn()

    def bind(cur, key="", email=""):
        cur.execute("SELECT pg_catalog.set_config('hh.auth_key', %s, true), "
                    "pg_catalog.set_config('hh.auth_email', %s, true)", (key, email))

    try:
        cur = c.cursor()
        for table, col in (("users", "id"), ("user_identities", "id"), ("mcp_tokens", "id"), ("oauth_states", "state"),
                           ("waitlist", "id")):
            cur.execute(f"SELECT count({col}) FROM {table}")
            check(f"{table}: no credential presented, zero rows", cur.fetchone()[0] == 0)
            c.rollback()
            bind(cur, key="", email="")
            cur.execute(f"SELECT count({col}) FROM {table}")
            check(f"{table}: empty credential, zero rows", cur.fetchone()[0] == 0)
            c.rollback()

        bind(cur, email="auth-a@test.example")
        cur.execute("SELECT id FROM users")
        check("users: its own address reaches only its row", cur.fetchall() == [(a_id,)])
        c.rollback()
        bind(cur, email="auth-alias@test.example")
        cur.execute("SELECT i.user_id, u.email FROM user_identities i JOIN users u ON u.id = i.user_id "
                    "WHERE lower(i.email) = 'auth-alias@test.example'")
        check("a linked address resolves through the join to its person (resolve_person)",
              cur.fetchall() == [(a_id, "auth-a@test.example")])
        c.rollback()

        bind(cur, key="mcp_tokens:jti-a")
        cur.execute("SELECT id, revoked_at FROM mcp_tokens")
        check("mcp_tokens: a jti reaches only its token", cur.fetchall() == [("jti-a", None)])
        cur.execute("UPDATE mcp_tokens SET last_used_at = 'x' WHERE id IN ('jti-a', 'jti-b')")
        check("and UPDATE touches only that row", cur.rowcount == 1, cur.rowcount)
        c.rollback()

        def denied(sql, key="", email="", params=None):
            bind(cur, key=key, email=email)
            e = _err(lambda: cur.execute(sql, params))
            c.rollback()
            return "permission denied" in e or "violates row-level security" in e, e

        for sql, label, kw in (
                ("SELECT token_hash FROM mcp_tokens", "a column it wasn't granted (mcp_tokens.token_hash)", {"key": "mcp_tokens:jti-a"}),
                ("SELECT * FROM mcp_tokens", "SELECT * under column grants", {"key": "mcp_tokens:jti-a"}),
                ("SELECT * FROM oauth_tokens", "a provider token table (no grant at all)", {"key": "mcp_tokens:jti-a"}),
                ("SELECT access_token FROM oauth_tokens", "the token column", {"key": "mcp_tokens:jti-a"}),
                ("UPDATE mcp_tokens SET user_id = 7302 WHERE id = 'jti-a'", "UPDATE of user_id", {"key": "mcp_tokens:jti-a"}),
                ("UPDATE users SET kind = 'agent'", "UPDATE of users.kind", {"email": "auth-a@test.example"}),
                ("INSERT INTO users (email, kind) VALUES ('new@test.example', 'agent')", "INSERT of users.kind",
                 {"email": "new@test.example"}),
                ("INSERT INTO oauth_states (state, expires_at, flow, params, user_id) "
                 "VALUES ('state-c', now(), 'f', '{}', 7301)", "INSERT of oauth_states.user_id", {"key": "oauth_states:state-c"}),
                ("DELETE FROM mcp_tokens", "DELETE where none was granted", {"key": "mcp_tokens:jti-a"}),
                ("SELECT count(*) FROM food_log", "a person's health table", {"key": "mcp_tokens:jti-a"}),
        ):
            ok, why = denied(sql, **kw)
            check(f"refused: {label}", ok, why)
        ok, why = denied("INSERT INTO users (email, name) VALUES ('other@test.example', 'x')", email="new@test.example")
        check("WITH CHECK: signing up an address other than the presented one is refused", ok, why)
        ok, why = denied("INSERT INTO oauth_states (state, expires_at, flow, params) VALUES ('other', now(), 'f', '{}')",
                         key="oauth_states:state-a")
        check("WITH CHECK: a state other than the presented one is refused", ok, why)

        bind(cur, email="signup@test.example")
        cur.execute("INSERT INTO users (email, name, picture, last_login, analytics_id) "
                    "VALUES ('signup@test.example', 'N', 'p', now(), 'aid') "
                    "ON CONFLICT (email) DO UPDATE SET name = excluded.name, picture = excluded.picture, "
                    "last_login = now() RETURNING id")
        check("sign-up: the upsert runs, with the serial default (sequence granted)", cur.fetchone()[0] > 0)
        c.rollback()

        bind(cur, email="wait-a@test.example")
        cur.execute(
            """INSERT INTO waitlist (email, name, email_verified, tracks, tracks_other, ai, has_blood_test,
                   has_dna_file, has_wgs, country, channel_first, channel_last, invite_code, analytics_id)
               VALUES ('wait-a@test.example', 'N', TRUE, '[]', NULL, 'claude', FALSE, FALSE, FALSE, NULL, '{}', NULL, NULL, 'x')
               ON CONFLICT ((lower(email))) DO UPDATE SET name = COALESCE(EXCLUDED.name, waitlist.name),
                   email_verified = waitlist.email_verified OR EXCLUDED.email_verified, tracks = EXCLUDED.tracks,
                   tracks_other = EXCLUDED.tracks_other, ai = EXCLUDED.ai, has_blood_test = EXCLUDED.has_blood_test,
                   has_dna_file = EXCLUDED.has_dna_file, has_wgs = EXCLUDED.has_wgs,
                   country = COALESCE(EXCLUDED.country, waitlist.country),
                   channel_first = waitlist.channel_first, channel_last = COALESCE(EXCLUDED.channel_last, EXCLUDED.channel_first),
                   invite_code = COALESCE(waitlist.invite_code, EXCLUDED.invite_code), updated_at = now()
               RETURNING id, analytics_id""")
        check("waitlist: the join upsert runs on the address's own row", len(cur.fetchall()) == 1)
        cur.execute("SELECT count(id) FROM waitlist")
        check("and sees no one else's", cur.fetchone()[0] == 1)
        c.rollback()

        bind(cur, key="oauth_states:state-a", email="wait-a@test.example")
        cur.execute("DELETE FROM oauth_states WHERE state IN ('state-a', 'state-b') RETURNING state")
        rows = cur.fetchall()
        cur.execute("SELECT count(id) FROM waitlist")
        check("oauth_states: DELETE spends only the presented state, in the same transaction as the address",
              rows == [("state-a",)] and cur.fetchone()[0] == 1, rows)
        c.rollback()

        # Mutation: the check above is not vacuous. A policy opened up lets hh_auth see every row,
        # and upkeep puts it back.
        o = psycopg2.connect(OWNER_URL)
        o.autocommit = True
        oc = o.cursor()
        oc.execute("DROP POLICY hh_auth_keyed ON public.mcp_tokens")
        oc.execute("CREATE POLICY hh_auth_keyed ON public.mcp_tokens FOR ALL TO hh_auth USING (true) WITH CHECK (true)")
        bind(cur, key="mcp_tokens:jti-a")
        cur.execute("SELECT count(id) FROM mcp_tokens")
        check("mutation: USING (true) on hh_auth shows every token, so the keyed test above bites",
              cur.fetchone()[0] >= 2)
        c.rollback()
        o.close()
        _upkeep()
        bind(cur, key="mcp_tokens:jti-a")
        cur.execute("SELECT count(id) FROM mcp_tokens")
        check("and upkeep restores the keyed policy", cur.fetchone()[0] == 1)
        c.rollback()
    finally:
        c.close()


def test_boot_refusal():
    """HH_DB_ROLE=app stops a boot that finds an unsafe role (HUD-438 a2b)."""
    import asyncio
    from backend import database, main
    print("boot refusal")

    def reopen():
        database.close_pools()
        log = io.StringIO()
        with redirect_stdout(log):
            database._get_pool()

    def refused(expect=None):
        try:
            reopen()
        except database.UnsafeDbRole as e:
            return str(e)
        return None

    a = _admin(TEST_DB)
    a.autocommit = True
    cur = a.cursor()
    saved_jwt = os.environ.get("JWT_SECRET_KEY")
    os.environ.setdefault("JWT_SECRET_KEY", "test-app-rls-boot-secret-0123456789abcdef")
    try:
        os.environ.pop("HH_DB_ROLE", None)
        reopen()
        check("unset: the pool opens as the owner, unchanged", database._pool is not None)
        os.environ["HH_DB_ROLE"] = "app"
        owner_conn = psycopg2.connect(OWNER_URL)
        try:
            owner_msg = None
            try:
                database.refuse_unsafe_db_role(owner_conn)
            except database.UnsafeDbRole as e:
                owner_msg = str(e)
            check("HH_DB_ROLE=app on an owner connection: refused, and says so",
                  owner_msg is not None and "hh_app" in owner_msg and "row-level" in owner_msg, owner_msg)
        finally:
            owner_conn.close()
        reopen()
        check("HH_DB_ROLE=app opens runtime role pools as hh_app with rls=applies",
              database._pool is not None and database.connection_role() == "hh_app"
              and database.rls_state() == "applies",
              (database.connection_role(), database.rls_state()))
        # Verify principal -> role pool routing under HH_DB_ROLE=app
        from backend.services import db_context as _dc
        def _cur_user():
            with database.get_db_context() as c:
                return c.execute("SELECT current_user AS u").fetchone()["u"]
        with _dc.as_user(101):
            u_app = _cur_user()
        with _dc.auth_bound(email="a@example.com", source="jwt"):
            u_auth = _cur_user()
        with _dc.cross_user("sweep.weather"):
            u_ops = _cur_user()
        with _dc.maintenance():
            u_owner = _cur_user()
        check("HH_DB_ROLE=app routes Person->hh_app, AuthKey->hh_auth, CrossUser->hh_ops, Maintenance->owner",
              (u_app, u_auth, u_ops, u_owner) == ("hh_app", "hh_auth", "hh_ops", OWNER),
              (u_app, u_auth, u_ops, u_owner))
        # Reset APP_URL login password so existing APP_URL probes below still authenticate
        cur.execute("ALTER ROLE hh_app LOGIN PASSWORD %s", (APP_PASSWORD,))
        hh = psycopg2.connect(APP_URL)
        try:
            check("the same check on an hh_app connection passes", database.refuse_unsafe_db_role(hh) is None)
            from backend.services import rls_catalog
            import dna_server as M
            from backend.services import sql_reader
            sql_reader.forget_schema()
            M.DATABASE_URL = OWNER_URL
            M.prepare_sql_readers()
            cur2 = hh.cursor()
            found = rls_catalog.run_and_note(cur2, M.reader_lists(), runtime_login_ok=True)
            found = [p for p in found if not p.startswith(TABLE)]     # this test's own probe table
            check("the whole catalog check runs as hh_app, and is clean", found == [], found[:5])
            hh.rollback()
            found = rls_catalog.run_and_note(cur2, M.reader_lists(), runtime_login_ok=False)
            check("test_catalog_check_login_flag: LOGIN is a problem until (c) says it isn't",
                  any("LOGIN" in p for p in found), found[:3])
            hh.rollback()
        finally:
            hh.close()

        def probe_refused():
            c = psycopg2.connect(APP_URL)
            try:
                database.refuse_unsafe_db_role(c)
                return None
            except database.UnsafeDbRole as e:
                return str(e)
            finally:
                c.close()

        cur.execute(f"ALTER TABLE public.{TABLE} OWNER TO hh_ops")
        msg = probe_refused()
        check("a runtime role owning a table in public refuses the boot", msg is not None and TABLE in msg, msg)
        cur.execute(f"ALTER TABLE public.{TABLE} OWNER TO {OWNER}")
        cur.execute("CREATE FUNCTION public.hh_probe_owned_fn() RETURNS integer LANGUAGE sql AS 'SELECT 1'")
        cur.execute("ALTER FUNCTION public.hh_probe_owned_fn() OWNER TO hh_ops")
        msg = probe_refused()
        check("a runtime role owning a function in public refuses the boot",
              msg is not None and "hh_probe_owned_fn" in msg, msg)
        cur.execute("DROP FUNCTION public.hh_probe_owned_fn()")
        cur.execute("ALTER ROLE hh_ops BYPASSRLS")
        first, second = refused(), None
        try:
            with redirect_stdout(io.StringIO()):
                database._get_pool()
        except database.UnsafeDbRole as e:
            second = str(e)
        check("a refused pool stays refused on the second call, and leaves no pool",
              first is not None and second is not None and database._pool is None, (first, second))
        check("a BYPASSRLS runtime role refuses the boot and names it", first is not None and "hh_ops" in first, first)
        check("no pool is left open by a refused boot", database._pool is None)
        cur.execute("ALTER ROLE hh_ops NOBYPASSRLS")
        cur.execute("ALTER ROLE hh_auth SET search_path = public")
        msg = refused()
        check("a role-level setting refuses it too", msg is not None and "hh_auth" in msg, msg)
        cur.execute("ALTER ROLE hh_auth RESET search_path")
        cur.execute("GRANT hh_readers TO hh_app")
        msg = refused()
        check("a stray membership refuses it", msg is not None and "membership" in msg, msg)
        cur.execute("REVOKE hh_readers FROM hh_app")

        # Mutation: the eager startup handler, the thing that makes it a boot failure and not a
        # first-request failure.
        database._pool = None
        database._initialized = False
        cur.execute("ALTER ROLE hh_app CREATEDB")
        try:
            with redirect_stdout(io.StringIO()):
                asyncio.run(main.refuse_unsafe_db_role_at_boot())
            raised = None
        except database.UnsafeDbRole as e:
            raised = str(e)
        check("the startup handler raises, so uvicorn stops", raised is not None and "hh_app" in raised, raised)
        cur.execute("ALTER ROLE hh_app NOCREATEDB")
    finally:
        os.environ.pop("HH_DB_ROLE", None)
        if saved_jwt is None:
            os.environ.pop("JWT_SECRET_KEY", None)
        else:
            os.environ["JWT_SECRET_KEY"] = saved_jwt
        database.close_pools()
        for stmt in ("ALTER ROLE hh_ops NOBYPASSRLS", "ALTER ROLE hh_auth RESET search_path",
                     "ALTER ROLE hh_app NOCREATEDB", "REVOKE hh_readers FROM hh_app"):
            try:
                cur.execute(stmt)
            except psycopg2.Error:
                pass
        for role in ("hh_app", "hh_auth", "hh_ops"):
            try:
                cur.execute(f"ALTER ROLE {role} LOGIN PASSWORD %s", (APP_PASSWORD,))
            except psycopg2.Error:
                pass
        a.close()
        reopen()


def upkeep_logs_only_what_remains_open():
    import logging
    from backend.services import app_rls
    print("upkeep names only the policies still open afterwards")

    class Keep(logging.Handler):
        def __init__(self):
            super().__init__(logging.ERROR)
            self.lines = []

        def emit(self, record):
            self.lines.append(record.getMessage())

    keep = Keep()
    app_rls.logger.addHandler(keep)
    o = psycopg2.connect(OWNER_URL)
    o.autocommit = True
    cur = o.cursor()
    try:
        cur.execute("COMMENT ON POLICY hh_ops_all ON public.food_log IS 'from the previous release'")
        _upkeep()
        check("a policy upkeep replaces in the same run is no alarm", not [x for x in keep.lines if "open to PUBLIC" in x],
              keep.lines[:2])
        cur.execute("CREATE POLICY hh_canary_left ON public.food_log FOR SELECT USING (true)")
        _upkeep()
        got = [x for x in keep.lines if "open to PUBLIC" in x]
        check("one that is still there afterwards is, by name and role", got and "hh_canary_left (public)" in got[0], got[:1])
        # A table upkeep could not reach is "could not change", not a stranger.
        cur.execute("DROP POLICY hh_canary_left ON public.food_log")
        cur.execute("COMMENT ON POLICY hh_ops_all ON public.food_log IS 'from the previous release'")
        keep.lines.clear()
        holder = psycopg2.connect(OWNER_URL)
        holder.cursor().execute("SELECT count(*) FROM public.food_log")
        saved = app_rls.LOCK_TIMEOUT
        app_rls.LOCK_TIMEOUT = "200ms"
        try:
            r = _upkeep()
        finally:
            app_rls.LOCK_TIMEOUT = saved
            holder.rollback()
            holder.close()
        check("a table held during upkeep is reported as failed", "food_log" in r["failed"], r["failed"])
        check("and raises no false 'upkeep didn't make' alarm", not [x for x in keep.lines if "open to PUBLIC" in x],
              keep.lines[:2])
        _upkeep()
    finally:
        cur.execute("DROP POLICY IF EXISTS hh_canary_left ON public.food_log")
        o.close()
        app_rls.logger.removeHandler(keep)


def old_scoped_policy_is_removed():
    print("the old FOR ALL hh_ops_scoped is gone after upkeep")
    o = psycopg2.connect(OWNER_URL)
    o.autocommit = True
    cur = o.cursor()
    try:
        cur.execute("CREATE POLICY hh_ops_scoped ON public.revoked_sessions FOR ALL TO hh_ops USING (true) WITH CHECK (true)")
        _upkeep()
        cur.execute("SELECT count(*) FROM pg_policy WHERE polname = 'hh_ops_scoped'")
        check("upkeep drops the retired policy", cur.fetchone()[0] == 0)
    finally:
        cur.execute("DROP POLICY IF EXISTS hh_ops_scoped ON public.revoked_sessions")
        o.close()


def test_public_revoke():
    """Grants to PUBLIC, on real objects: upkeep takes them, leaves an extension's alone, and is idempotent."""
    print("grants to PUBLIC")
    a = _admin(TEST_DB)
    o = psycopg2.connect(OWNER_URL)
    o.autocommit = True
    own, sup = o.cursor(), a.cursor()
    names = {"t": "hh_pub_table", "c": "hh_pub_col", "v": "hh_pub_view", "m": "hh_pub_matview", "s": "hh_pub_seq"}
    ext_t, ext_c = "hh_pub_ext_table", "hh_pub_ext_col"
    has = lambda kind, name, priv: (sup.execute(  # noqa: E731
        f"SELECT has_{kind}_privilege('public', 'public.{name}', '{priv}')"), sup.fetchone()[0])[1]

    def column_public(name):
        sup.execute("SELECT count(*) FROM pg_attribute a CROSS JOIN LATERAL aclexplode(a.attacl) x "
                    "WHERE a.attrelid = %s::regclass AND x.grantee = 0", (f"public.{name}",))
        return sup.fetchone()[0]

    try:
        own.execute(f"CREATE TABLE public.{names['t']} (id integer)")
        own.execute(f"CREATE TABLE public.{names['c']} (id integer, secret text)")
        own.execute(f"CREATE VIEW public.{names['v']} WITH (security_invoker = true) AS SELECT 1 AS x")
        own.execute(f"CREATE MATERIALIZED VIEW public.{names['m']} AS SELECT 1 AS x")
        own.execute(f"CREATE SEQUENCE public.{names['s']}")
        for k in ("t", "v", "m"):
            own.execute(f"GRANT SELECT ON public.{names[k]} TO PUBLIC")
        own.execute(f"GRANT SELECT (secret) ON public.{names['c']} TO PUBLIC")
        own.execute(f"GRANT USAGE ON SEQUENCE public.{names['s']} TO PUBLIC")
        sup.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm SCHEMA public")
        for n in (ext_t, ext_c):
            sup.execute(f"CREATE TABLE public.{n} (id integer, note text)")
            sup.execute(f"ALTER EXTENSION pg_trgm ADD TABLE public.{n}")
        sup.execute(f"GRANT SELECT ON public.{ext_t} TO PUBLIC")
        sup.execute(f"GRANT SELECT (note) ON public.{ext_c} TO PUBLIC")
        check("the grants are in place to begin with",
              has("table", names["t"], "SELECT") and has("table", names["v"], "SELECT")
              and has("table", names["m"], "SELECT") and has("sequence", names["s"], "USAGE")
              and column_public(names["c"]) == 1)
        first = _upkeep()
        check("upkeep had nothing fail", not first["failed"], first["failed"])
        check("a table's grant to PUBLIC is gone", not has("table", names["t"], "SELECT"))
        check("a view's is gone", not has("table", names["v"], "SELECT"))
        check("a materialized view's is gone", not has("table", names["m"], "SELECT"))
        check("a sequence's is gone", not has("sequence", names["s"], "USAGE"))
        check("a column's is gone", column_public(names["c"]) == 0)
        check("an extension's table keeps its grant", has("table", ext_t, "SELECT"))
        check("an extension's column keeps its grant", column_public(ext_c) == 1)
        second = _upkeep()
        touched = [r for r in second["changed"] if r.startswith("hh_pub")]
        check("a second run changes none of them", touched == [], touched)
    finally:
        for stmt in (f"DROP TABLE IF EXISTS public.{names['t']}", f"DROP TABLE IF EXISTS public.{names['c']}",
                     f"DROP VIEW IF EXISTS public.{names['v']}", f"DROP MATERIALIZED VIEW IF EXISTS public.{names['m']}",
                     f"DROP SEQUENCE IF EXISTS public.{names['s']}", "DROP EXTENSION IF EXISTS pg_trgm CASCADE"):
            sup.execute(stmt)
        o.close()
        a.close()


def catalog_gate_on_a_real_hh_app_pool():
    """B7, B9: refuse_on_catalog_problems through a real hh_app pool, bound and strict."""
    import psycopg2.pool
    from backend import database
    from backend.services import db_context as D, rls_catalog, sql_reader
    import dna_server as M
    print("the catalog gate, on an hh_app pool")
    check("FLY_MANAGED_ROLES is exactly the four named",
          rls_catalog.FLY_MANAGED_ROLES == {"postgres", "flypgadmin", "repluser", "repmgr"}, rls_catalog.FLY_MANAGED_ROLES)
    a = _admin()
    sup = a.cursor()
    o = psycopg2.connect(OWNER_URL)
    o.autocommit = True
    own = o.cursor()
    saved = database._pool, database._initialized, D.mode(), D.is_strict()
    pool = None
    try:
        own.execute(f"DROP TABLE IF EXISTS public.{TABLE}")   # this test's own probe, not on any list
        sql_reader.forget_schema()
        M.DATABASE_URL = OWNER_URL
        M.prepare_sql_readers()
        pool = psycopg2.pool.ThreadedConnectionPool(1, 3, APP_URL, connection_factory=D.HHConnection)
        database._pool, database._initialized = pool, True
        os.environ["HH_DB_ROLE"] = "app"
        D.configure(mode="bound", strict=True)

        def gate():
            try:
                database.refuse_on_catalog_problems(M.reader_lists())
                return None
            except database.UnsafeDbRole as e:
                return str(e)

        msg = gate()
        check("a clean catalog passes the gate, as hh_app, bound and strict", msg is None, msg)
        own.execute("CREATE POLICY hh_canary_gate ON public.food_log FOR SELECT TO hh_app USING (true)")
        msg = gate()
        check("a stray policy refuses the boot, and is named", msg is not None and "hh_canary_gate" in msg, msg)
        own.execute("DROP POLICY hh_canary_gate ON public.food_log")
        sup.execute("CREATE ROLE flypgadmin SUPERUSER NOLOGIN")
        msg = gate()
        check("a Fly-managed superuser isn't a problem", msg is None, msg)
        sup.execute("CREATE ROLE hh_other_super SUPERUSER NOLOGIN")
        msg = gate()
        check("any other superuser still is, by name", msg is not None and "hh_other_super" in msg, msg)
    finally:
        os.environ.pop("HH_DB_ROLE", None)
        database._pool, database._initialized = saved[0], saved[1]
        D.configure(mode=saved[2], strict=saved[3])
        if pool is not None:
            pool.closeall()
        own.execute("DROP POLICY IF EXISTS hh_canary_gate ON public.food_log")
        sup.execute("DROP ROLE IF EXISTS hh_other_super")
        sup.execute("DROP ROLE IF EXISTS flypgadmin")
        o.close()
        a.close()


def test_lost_column_grant_repaired():
    from backend.services import rls_catalog
    import dna_server as M
    print("lost column grants come back")
    o = psycopg2.connect(OWNER_URL)
    o.autocommit = True
    cur = o.cursor()
    try:
        cur.execute("REVOKE SELECT (jti) ON public.revoked_sessions FROM hh_auth")
        cur.execute("GRANT SELECT ON public.access_grants TO hh_auth")   # upkeep's REVOKE ALL takes its columns too
        _upkeep()
        found = [p for p in rls_catalog.run_and_note(cur, M.reader_lists(), runtime_login_ok=True)
                 if "revoked_sessions" in p or "access_grants" in p]
        check("a dropped column grant, and those a table-level repair revokes, are back", found == [], found)
        cur.execute("SELECT has_column_privilege('hh_auth', 'public.access_grants', 'email', 'SELECT'), "
                    "has_table_privilege('hh_auth', 'public.access_grants', 'SELECT')")
        check("the column is readable and the stray table grant is gone", cur.fetchone() == (True, False))
    finally:
        o.close()


def test_m241_refusals():
    from backend.migrations import m241_app_runtime_roles as M
    a = _admin()
    ac = a.cursor()
    o = psycopg2.connect(OWNER_URL)
    o.autocommit = True
    oc = o.cursor()
    cases = {
        "hh_probe_createdb": ["CREATE ROLE hh_probe_createdb NOLOGIN NOINHERIT CREATEDB"],
        "hh_probe_member": ["CREATE ROLE hh_probe_member NOLOGIN NOINHERIT", f"GRANT {OWNER} TO hh_probe_member"],
        "hh_probe_held": ["CREATE ROLE hh_probe_held NOLOGIN NOINHERIT", "CREATE ROLE hh_probe_holder NOLOGIN",
                          "GRANT hh_probe_held TO hh_probe_holder"],
        "hh_probe_config": ["CREATE ROLE hh_probe_config NOLOGIN NOINHERIT",
                            "ALTER ROLE hh_probe_config SET search_path = evil"],
        "hh_probe_dbconfig": ["CREATE ROLE hh_probe_dbconfig NOLOGIN NOINHERIT",
                              f"ALTER ROLE hh_probe_dbconfig IN DATABASE {TEST_DB} SET hh.user_id = '7'"],
    }
    try:
        for role, setup in cases.items():
            for q in setup:
                ac.execute(q)
            try:
                M._ensure_role(oc, role)
                got = "accepted"
            except M.RoleUnsafe as e:
                got = f"refused: {e}"
            check(f"m241 refuses a pre-existing {role.removeprefix('hh_probe_')} role", got.startswith("refused"), got)
        ac.execute("CREATE ROLE hh_probe_orphan NOLOGIN NOINHERIT")
        try:
            M._ensure_role(oc, "hh_probe_orphan")
            got = "accepted"
        except M.RoleUnsafe as e:
            got = f"refused: {e}"
        check("m241 accepts a correct role another owner left behind (no members)", got == "accepted", got)
    finally:
        for role in list(cases) + ["hh_probe_holder", "hh_probe_orphan"]:
            ac.execute(f"DROP ROLE IF EXISTS {role}")
        o.close()
        a.close()


def test_ensure_reader_agent():
    from backend.services import db_context as D
    from backend.services.sql_reader import scram_verifier
    agent_id = 7003
    o = psycopg2.connect(OWNER_URL)
    o.cursor().execute("INSERT INTO users (id, email, kind, slug) VALUES (%s, 'agent-probe-agent@agents.invalid', 'agent', 'probe-agent')",
                       (agent_id,))
    o.commit()
    o.close()
    c = _app()
    with D.as_user(agent_id, "agent"):
        e = _err(lambda: c.cursor().execute("SELECT hh_admin.ensure_reader(%s, %s)",
                                            (agent_id, scram_verifier("b" * 64))))
    check("ensure_reader refuses an agent's reader (users.kind = agent)", "not a person" in e, e)
    c.rollback()
    c.close()


def measure_discard():
    """What DISCARD ALL costs per pool return, against the SELECT 1 the pool
    already sends per checkout. Local loopback: production's flycast round
    trip is larger for both, and the ratio is the point."""
    import time
    from backend.services import db_context as D
    c = _app()
    n = 300
    t0 = time.perf_counter()
    for _ in range(n):
        cur = c.cursor()
        cur.execute("SELECT 1")
        c.rollback()
    select1 = (time.perf_counter() - t0) / n * 1000
    t0 = time.perf_counter()
    for _ in range(n):
        D.discard(c)
    discard = (time.perf_counter() - t0) / n * 1000
    c.close()
    print(f"  info DISCARD ALL per return {discard:.3f} ms vs SELECT 1 + rollback {select1:.3f} ms "
          f"(local loopback, n={n})")
    check("DISCARD ALL costs about one round trip (under 5x a SELECT 1 locally)", discard < 5 * select1 + 0.5,
          (discard, select1))


def test_runtime_timeouts():
    """HUD-523: role_dsn startup timeouts survive DISCARD ALL/RESET while
    rolconfig stays empty."""
    import time
    from backend.database import ConnectionWrapper
    from backend.services import app_rls as A, db_context as D
    print("runtime role timeouts")
    expected = {A.APP: ("1min", "2min"), A.AUTH: ("15s", "30s"), A.OPS: ("1min", "2min")}
    for role, (want_stmt, want_idle) in expected.items():
        dsn = A.role_dsn(OWNER_URL, role, password=APP_PASSWORD)
        c = psycopg2.connect(dsn, connection_factory=D.HHConnection)
        try:
            with D.maintenance():
                cur = c.cursor()
                cur.execute("SHOW statement_timeout")
                got_stmt = cur.fetchone()[0]
                cur.execute("SHOW idle_in_transaction_session_timeout")
                got_idle = cur.fetchone()[0]
                check(f"{role}: role_dsn sets default timeouts ({want_stmt}, {want_idle})",
                      (got_stmt, got_idle) == (want_stmt, want_idle), (got_stmt, got_idle))
                cur.execute("SET statement_timeout = '5s'")
                cur.execute("SET idle_in_transaction_session_timeout = '5s'")
                cur.execute("RESET statement_timeout")
                cur.execute("RESET idle_in_transaction_session_timeout")
                cur.execute("SHOW statement_timeout")
                after_reset = cur.fetchone()[0]
                cur.execute("SHOW idle_in_transaction_session_timeout")
                after_reset_idle = cur.fetchone()[0]
                c.rollback()
                D.discard(c)
                cur.execute("SHOW statement_timeout")
                after_discard = cur.fetchone()[0]
                cur.execute("SHOW idle_in_transaction_session_timeout")
                after_discard_idle = cur.fetchone()[0]
                c.rollback()
                check(f"{role}: RESET and DISCARD ALL restore startup timeouts",
                      (after_reset, after_reset_idle, after_discard, after_discard_idle)
                      == (want_stmt, want_idle, want_stmt, want_idle),
                      (after_reset, after_reset_idle, after_discard, after_discard_idle))
                if role == A.APP:
                    cur.execute("SET LOCAL statement_timeout = '50ms'")
                    pgcode = None
                    try:
                        cur.execute("SELECT pg_sleep(1)")
                    except psycopg2.Error as e:
                        pgcode = e.pgcode
                    c.rollback()
                    check("hh_app: query past statement_timeout is canceled (57014)", pgcode == "57014", pgcode)
                    # Verify set_local_timeouts widens on ConnectionWrapper(HHConnection) and rejects unlisted budgets
                    A.set_local_timeouts(ConnectionWrapper(c), statement="5min", idle_in_transaction="15min")
                    cur.execute("SHOW statement_timeout")
                    widened_stmt = cur.fetchone()[0]
                    cur.execute("SHOW idle_in_transaction_session_timeout")
                    widened_idle = cur.fetchone()[0]
                    c.rollback()
                    check("hh_app: set_local_timeouts widens ConnectionWrapper(HHConnection)",
                          (widened_stmt, widened_idle) == ("5min", "15min"), (widened_stmt, widened_idle))
                    bad_budget_err = _err(lambda: A.set_local_timeouts(ConnectionWrapper(c), statement="99min"))
                    check("set_local_timeouts rejects unlisted budget", "unsupported" in bad_budget_err, bad_budget_err)
                    # Verify idle_in_transaction_session_timeout terminates an idle tx (25P03)
                    c_idle = psycopg2.connect(dsn, connection_factory=D.HHConnection)
                    try:
                        cur_idle = c_idle.cursor()
                        cur_idle.execute("SET LOCAL idle_in_transaction_session_timeout = '50ms'")
                        time.sleep(0.15)
                        idle_code = None
                        try:
                            cur_idle.execute("SELECT 1")
                        except psycopg2.Error as e:
                            idle_code = e.pgcode
                        check("hh_app: idle tx past idle_in_transaction_session_timeout terminates (25P03)",
                              idle_code == "25P03" or c_idle.closed != 0, (idle_code, c_idle.closed))
                    finally:
                        if not c_idle.closed:
                            c_idle.close()
        finally:
            c.close()


def _run() -> int:
    _refuse_unless_throwaway()
    _reset()
    try:
        _bootstrap()
        _probe_table()
        test_m241()
        test_context()
        test_carry_over()
        test_types()
        test_copy()
        test_ensure_reader()
        test_pool_and_rls_state()
        test_threads()
        test_mcp_wrapper_locks()
        test_autocommit_flip()
        test_m241_refusals()
        test_ensure_reader_agent()
        test_real_tables()
        shared_tables_keep_no_rls()
        m245_views_and_functions()
        m245_waits_no_longer_than_its_lock_timeout()
        test_hh_ops()
        test_hh_auth()
        test_boot_refusal()
        test_lost_column_grant_repaired()
        old_scoped_policy_is_removed()
        test_public_revoke()
        upkeep_logs_only_what_remains_open()
        test_upkeep_under_a_held_lock()
        test_stale_app_policy_heals_on_the_reader_path()
        measure_discard()
        test_runtime_timeouts()
        catalog_gate_on_a_real_hh_app_pool()
    finally:
        try:
            from backend import database
            if database._pool is not None:
                database._pool.closeall()
        except Exception:  # noqa: BLE001
            pass
        _drop_all()
    print(f"\n{len(failures)} failed" if failures else "\nall passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
