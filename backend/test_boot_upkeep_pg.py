#!/usr/bin/env python3
"""A boot in app-role mode polices a table a migration just added (HUD-493).

Production, Nov 27 2026: m248 added `oura_vo2_max`. With HH_DB_ROLE=app,
startup brings row-level security policies and grants up to date
(`database._ensure_policies_on_owner`) and then a gate refuses to boot if a
per-person table lacks them. The upkeep raised NameError on its first line
(`Path` and `sys`, never imported) inside a `try` that prints and carries on,
so it had never run. The gate found the new table unpoliced and refused, and
the app was down for fourteen minutes.

This does what that deploy did, on a real Postgres: a database already at
the current schema, one new per-person table on the owned list, then a boot
in a process that has verified nothing. The boot must succeed with the table
policed, and the upkeep must not have failed on the way.

The database's owner here is not a superuser, as in production: a superuser
owner makes the gate refuse for that alone, and the test could then only
look at side effects. The boot goes through backend/main.py's own startup
handler, which is where the gate that refused production is called.

`BOOT_UPKEEP_TEST_DATABASE_URL` names a superuser login on a local throwaway
cluster. It creates and drops one database, `hh_boot_upkeep_test`, and the
roles the app creates there (hh_app, hh_auth, hh_ops, hh_readers) plus its
own owner role. Unset under ./scripts/test.sh (FULLDNA_TEST_SUITE=1) it
reports and exits 0; unset anywhere else it fails.
"""

from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
sys.path.insert(0, str(ROOT))

URL = os.environ.get("BOOT_UPKEEP_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs BOOT_UPKEEP_TEST_DATABASE_URL; run scripts/pg-suite.sh")
        sys.exit(0)
    print("FAIL: BOOT_UPKEEP_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres.")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_boot_upkeep_test"
_dsn = parse_dsn(URL)
if _dsn.get("host", "") not in ("localhost", "127.0.0.1", "::1") or \
        _dsn.get("hostaddr") not in (None, "127.0.0.1", "::1"):
    sys.exit("FAIL: BOOT_UPKEEP_TEST_DATABASE_URL must be a local throwaway cluster.")
for _var in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
    if os.environ.get(_var):
        sys.exit(f"FAIL: {_var} is set; unset it so the URL alone decides where this connects.")
OWNER, OWNER_PASSWORD = "hh_boot_upkeep_owner", "boot-upkeep-owner-pw"
ADMIN_DB_URL = (f"postgresql://{_dsn.get('user', 'postgres')}"
                + (f":{_dsn['password']}" if _dsn.get("password") else "")
                + f"@{_dsn.get('host')}:{_dsn.get('port', '5432')}/{TEST_DB}")
DB_URL = f"postgresql://{OWNER}:{OWNER_PASSWORD}@{_dsn.get('host')}:{_dsn.get('port', '5432')}/{TEST_DB}"
ROLES = ("hh_readers", "hh_app", "hh_auth", "hh_ops", OWNER)

TMP = Path(tempfile.mkdtemp(prefix="boot_upkeep_pg_test_"))
os.environ["DATABASE_URL"] = DB_URL
os.environ.setdefault("JWT_SECRET_KEY", "boot-upkeep-test-secret-0123456789abcdef")
os.environ["UPLOAD_DIR"] = str(TMP / "uploads")
os.environ["WIKI_IMAGES_DIR"] = str(TMP / "uploads" / "wiki-images")
os.environ["EMAIL_KICK"] = "0"


TABLE = "hud493_new_table"
failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:600]}"))
    if not cond:
        failures.append(name)


def _admin():
    c = psycopg2.connect(URL)
    c.autocommit = True
    return c


def sql(q, params=None, *, as_owner=False):
    """Catalog reads as the cluster admin; DDL as the owner, as a migration runs."""
    c = psycopg2.connect(DB_URL if as_owner else ADMIN_DB_URL)
    c.autocommit = True
    cur = c.cursor()
    cur.execute(q, params)
    out = cur.fetchall() if cur.description else None
    c.close()
    return out


def _pools(role):
    """Open the pools as a new process would, in owner mode."""
    from backend import database
    from backend.services import sql_reader
    database.close_pools()
    sql_reader.forget_schema()
    if role:
        os.environ["HH_DB_ROLE"] = role
    else:
        os.environ.pop("HH_DB_ROLE", None)
    log = io.StringIO()
    with contextlib.redirect_stdout(log):
        database._get_pool()
    return log.getvalue()


def _boot_app():
    """What production does at startup with HH_DB_ROLE=app: backend/main.py's
    handler opens the pools (migrations, logins, policy upkeep) and then runs
    the catalog gate. Returns (the refusal or None, what it printed)."""
    import asyncio
    from backend import database, main
    from backend.services import sql_reader
    database.close_pools()
    sql_reader.forget_schema()
    os.environ["HH_DB_ROLE"] = "app"
    log = io.StringIO()
    why = None
    try:
        with contextlib.redirect_stdout(log):
            asyncio.run(main.refuse_unsafe_db_role_at_boot())
    except database.UnsafeDbRole as e:
        why = str(e)
    return why, log.getvalue()


def _catalog_problems():
    """The gate's own check, in full: its refusal message keeps only ten."""
    import dna_server as M
    from backend.services import rls_catalog
    c = psycopg2.connect(DB_URL)
    try:
        return rls_catalog.run_and_note(c.cursor(), M.reader_lists(), runtime_login_ok=True)
    finally:
        c.close()


def test_a_boot_polices_a_table_a_migration_just_added():
    from backend import database
    import dna_server as M

    log = _pools(None)
    bad = [line for line in log.splitlines() if "failed" in line.lower()]
    check("the schema and every migration bootstrap as a non-superuser owner", not bad, bad)

    try:
        # Production before the deploy: every table already policed, by
        # earlier boots' upkeep.
        M.DATABASE_URL = DB_URL
        with contextlib.redirect_stdout(io.StringIO()):
            M.prepare_sql_readers()
        why, log = _boot_app()
        check("app-role mode boots on the current schema, through main's startup handler", why is None, why)
        check("and the pool is hh_app with row-level security applying",
              database.connection_role() == "hh_app" and database.rls_state() == "applies",
              (database.connection_role(), database.rls_state()))
        check("the catalog check is clean before the migration", _catalog_problems() == [], _catalog_problems()[:5])

        # What a migration and its PR do: the table, an index led by user_id,
        # and the table's name on the SQL tool's owned list.
        sql(f"CREATE TABLE {TABLE} (id SERIAL PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, v TEXT)",
            as_owner=True)
        sql(f"CREATE INDEX {TABLE}_user ON {TABLE} (user_id)", as_owner=True)
        M._SQL_OWNED_TABLES.add(TABLE)
        try:
            rls = sql("SELECT relrowsecurity FROM pg_class WHERE oid = %s::regclass", (f"public.{TABLE}",))
            check("the new table starts with no row-level security, as after a migration", rls == [(False,)], rls)
            before = _catalog_problems()
            check("and the catalog check names it: this is the state production booted into",
                  before and all(TABLE in p for p in before), before[:5])

            why, log = _boot_app()
            check("the next boot is not refused by the gate that refused production", why is None, why)
            check("the startup upkeep ran and did not fail", "startup upkeep before gate failed" not in log, log[-400:])
            check("the whole catalog check is clean after that boot", _catalog_problems() == [], _catalog_problems()[:5])
            rls = sql("SELECT relrowsecurity FROM pg_class WHERE oid = %s::regclass", (f"public.{TABLE}",))
            pols = sorted(r[0] for r in sql("SELECT polname FROM pg_policy WHERE polrelid = %s::regclass", (f"public.{TABLE}",)))
            check("the table came out of that boot with row-level security on", rls == [(True,)], rls)
            check("with the app's own-rows policy and the readers' policy",
                  "hh_app_own_rows" in pols and len(pols) >= 2, pols)
            grants = sorted(r[0] for r in sql(
                "SELECT DISTINCT privilege_type FROM information_schema.role_table_grants "
                "WHERE table_name = %s AND grantee = 'hh_app'", (TABLE,)))
            check("and hh_app can read and write its own rows there",
                  {"SELECT", "INSERT", "UPDATE", "DELETE"} <= set(grants), grants)
            check("the pool is still hh_app with row-level security applying",
                  database.connection_role() == "hh_app" and database.rls_state() == "applies",
                  (database.connection_role(), database.rls_state()))
        finally:
            M._SQL_OWNED_TABLES.discard(TABLE)
    finally:
        os.environ.pop("HH_DB_ROLE", None)


def test_a_failed_upkeep_says_why_and_leaves_the_connection_usable():
    from backend import database
    import logging

    class Conn:
        rolled_back = False

        def rollback(self):
            self.rolled_back = True

    seen = []

    class H(logging.Handler):
        def emit(self, record):
            seen.append((record.levelname, record.getMessage()))
    h = H()
    logging.getLogger(database.__name__).addHandler(h)
    import dna_server as M
    saved = M.reader_lists
    M.reader_lists = lambda: (_ for _ in ()).throw(KeyError("boom"))
    out = io.StringIO()
    conn = Conn()
    try:
        with contextlib.redirect_stdout(out):
            database._ensure_policies_on_owner(conn)
    finally:
        M.reader_lists = saved
        logging.getLogger(database.__name__).removeHandler(h)
    check("a failed upkeep doesn't raise, and prints the exception's type", "failed — KeyError" in out.getvalue(), out.getvalue())
    check("it is logged as an error, not only printed",
          any(lv == "ERROR" and "FAILED (KeyError)" in msg for lv, msg in seen), seen)
    check("and the connection is rolled back before it goes back to the pool", conn.rolled_back)


def test_the_upkeep_names_what_it_uses():
    """The NameError itself, without a database: the function's globals resolve."""
    from backend import database
    code = database._ensure_policies_on_owner.__code__
    missing = [n for n in code.co_names if n in ("Path", "sys") and not hasattr(database, n)]
    check("database.py binds every module-level name the startup upkeep uses", not missing, missing)


def _drop_all():
    c = _admin()
    cur = c.cursor()
    cur.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    for role in ROLES:
        cur.execute(f"DROP ROLE IF EXISTS {role}")
    c.close()


def _run():
    c = _admin()
    cur = c.cursor()
    cur.execute("SELECT datname FROM pg_database WHERE datname NOT IN ('postgres', 'template0', 'template1', %s)",
                (TEST_DB,))
    other = [r[0] for r in cur.fetchall()]
    c.close()
    if other:
        sys.exit(f"FAIL: the cluster holds other databases ({other}); refusing to drop roles on it.")
    _drop_all()
    c = _admin()
    cur = c.cursor()
    cur.execute(f"CREATE ROLE {OWNER} LOGIN CREATEROLE NOSUPERUSER PASSWORD %s", (OWNER_PASSWORD,))
    cur.execute(f"CREATE DATABASE {TEST_DB} OWNER {OWNER}")
    c.close()
    sys.path.insert(0, str(ROOT / "mcp_server"))
    try:
        for name, fn in sorted(globals().items()):
            if name.startswith("test_") and callable(fn):
                print(f"\n{name}")
                try:
                    fn()
                except Exception as e:  # noqa: BLE001
                    import traceback
                    traceback.print_exc()
                    check(f"{name} raised", False, repr(e))
    finally:
        try:
            from backend import database
            database.close_pools()
        except Exception:  # noqa: BLE001
            pass
        try:
            _drop_all()
        except Exception as e:  # noqa: BLE001
            print(f"  (cleanup: {e})")
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
