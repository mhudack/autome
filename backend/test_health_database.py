#!/usr/bin/env python3
"""/health's database block (HUD-438 a1).

`python backend/test_health_database.py`. No database. Pins:
  * /health carries `database` with `rls` and `context`, `rls` null before
    this process opened its pool, and no query is run for it;
  * `rls` is what read_rls_state found when the pool opened ("bypassed" or
    "applies"), never a constant;
  * `context` follows db_context's mode;
  * the detail (role, mode, strict, catalog check, counters) is served only
    behind require_operator_hidden, and /health itself carries none of it;
  * HH_DB_ROLE: unset or "owner" reads nothing and startup opens no pool,
    "app" refuses to start on a role problem, a failed check or an unknown
    value;
  * /health's top-level keys are pinned.
backend/test_app_rls_pg.py checks read_rls_state against a real catalog.
"""

import os
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

try:
    import sentry_sdk  # noqa: F401
except ImportError:  # pragma: no cover
    fake = types.ModuleType("sentry_sdk")
    fake.init = lambda *a, **k: None
    sys.modules["sentry_sdk"] = fake
    for name in ("sentry_sdk.integrations", "sentry_sdk.integrations.fastapi",
                 "sentry_sdk.integrations.starlette", "sentry_sdk.integrations.logging"):
        mod = types.ModuleType(name)
        for attr in ("FastApiIntegration", "StarletteIntegration", "LoggingIntegration"):
            setattr(mod, attr, lambda *a, **k: None)
        sys.modules[name] = mod

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


class FakeCursor:
    def __init__(self, answer):
        self.answer, self.sql = answer, None

    def execute(self, q, params=None):
        self.sql = q

    def fetchone(self):
        return (self.answer,)

    def close(self):
        pass


class FakeConn:
    def __init__(self, answer):
        self.cur = FakeCursor(answer)
        self.rolled_back = False

    def cursor(self):
        return self.cur

    def rollback(self):
        self.rolled_back = True


def test_boot_refusal():
    from backend import database as db
    from backend.services import rls_catalog as C
    print("refusing to boot")
    real_read = C.read_runtime_roles
    conn = FakeConn(None)
    ok_roles = {"runtime_roles": {r: {"superuser": False, "inherit": False, "createrole": False, "createdb": False,
                                      "login": False, "replication": False, "bypassrls": False, "config": []}
                                  for r in ("hh_app", "hh_auth", "hh_ops")},
                "runtime_db_settings": {}, "runtime_memberships": [], "owner": "o", "bootstrap": "postgres"}
    reads = []

    def read(cur):
        reads.append(1)
        return ok_roles

    C.read_runtime_roles = read
    saved = os.environ.get("HH_DB_ROLE")
    identity = {"rls": "applies", "role": "hh_app"}
    real_identity = db.read_pool_identity

    def fake_identity(conn):
        if identity["rls"] is None:
            raise RuntimeError("no")
        return identity["rls"], identity["role"]

    db.read_pool_identity = fake_identity

    def attempt(value):
        if value is None:
            os.environ.pop("HH_DB_ROLE", None)
        else:
            os.environ["HH_DB_ROLE"] = value
        try:
            db.refuse_unsafe_db_role(conn)
            return None
        except db.UnsafeDbRole as e:
            return str(e)

    try:
        check("unset: owner, nothing read", attempt(None) is None and not reads, reads)
        check("owner: nothing read", attempt("owner") is None and not reads, reads)
        check("app with safe roles: boots", attempt("app") is None and reads)
        ok_roles["runtime_roles"]["hh_auth"]["bypassrls"] = True
        msg = attempt("app")
        check("app with a BYPASSRLS role: refused, and says which", msg is not None and "hh_auth" in msg, msg)
        ok_roles["runtime_roles"]["hh_auth"]["bypassrls"] = False
        ok_roles["runtime_roles"]["hh_ops"]["superuser"] = True
        check("app with a superuser role: refused", "hh_ops" in (attempt("app") or ""))
        ok_roles["runtime_roles"]["hh_ops"]["superuser"] = False
        ok_roles["runtime_roles"]["hh_app"]["login"] = True
        check("LOGIN is expected once it's the app's role", attempt("app") is None)
        ok_roles["runtime_memberships"].append(("hh_readers", "hh_app", False, True, True, "postgres"))
        check("a stray membership: refused", "membership" in (attempt("app") or ""))
        ok_roles["runtime_memberships"].clear()
        del ok_roles["runtime_roles"]["hh_ops"]
        check("a missing role: refused", "hh_ops" in (attempt("app") or ""))
        ok_roles["runtime_roles"]["hh_ops"] = dict(ok_roles["runtime_roles"]["hh_app"], login=False)
        identity.update(role="fulldna_owner")
        msg = attempt("app")
        check("the pool logs in as anything but hh_app: refused, and says so", "hh_app" in (msg or ""), msg)
        identity.update(role="hh_app", rls="bypassed")
        msg = attempt("app")
        check("row-level security bypassed on the pool's role: refused", "row-level" in (msg or ""), msg)
        identity.update(rls=None)
        check("a failed read of the pool's role: refused, not waved through", "could not run" in (attempt("app") or ""))
        identity.update(rls="applies")
        ok_roles["runtime_owned"] = [("hh_ops", "stray_table")]
        msg = attempt("app")
        check("a runtime role owning something in public: refused", "stray_table" in (msg or ""), msg)
        ok_roles.pop("runtime_owned")
        msg = attempt("banana")
        check("an unknown value: refused", msg is not None and "HH_DB_ROLE" in msg, msg)

        def broken(cur):
            raise RuntimeError("no")
        C.read_runtime_roles = broken
        check("a check that can't run: refused, not waved through", "could not run" in (attempt("app") or ""))
    finally:
        C.read_runtime_roles = real_read
        db.read_pool_identity = real_identity
        if saved is None:
            os.environ.pop("HH_DB_ROLE", None)
        else:
            os.environ["HH_DB_ROLE"] = saved


def test_catalog_gate_refuses_only_under_app():
    from backend import database as db
    from backend.services import rls_catalog as C
    real_run, real_raw, real_ret = C.run_and_note, db.get_raw_connection, db.return_raw_connection
    db.get_raw_connection = lambda: FakeConn(None)
    db.return_raw_connection = lambda c: None
    saved = os.environ.get("HH_DB_ROLE")

    def attempt(value, found):
        os.environ["HH_DB_ROLE"] = value
        def run(cur, lists, **kw):
            if isinstance(found, Exception):
                raise found
            return found
        C.run_and_note = run
        try:
            db.refuse_on_catalog_problems({})
            return None
        except db.UnsafeDbRole as e:
            return str(e)

    try:
        check("the owner is never gated on the catalog", attempt("owner", ["x"]) is None)
        check("app with a clean catalog boots", attempt("app", []) is None)
        check("app with a problem refuses and says how many", "1 problem" in (attempt("app", ["t: bad"]) or ""))
        check("app when the check can't run refuses", "could not run" in (attempt("app", RuntimeError("no")) or ""))
    finally:
        C.run_and_note, db.get_raw_connection, db.return_raw_connection = real_run, real_raw, real_ret
        if saved is None:
            os.environ.pop("HH_DB_ROLE", None)
        else:
            os.environ["HH_DB_ROLE"] = saved


def _handler_opens_pool(value):
    """Run the startup handler with HH_DB_ROLE=value. Returns (times it opened
    the pool, the exception it raised). The fake pool runs the real refusal."""
    import asyncio
    from backend import database as db
    from backend import main
    opened = []
    real_pool, saved = db._get_pool, os.environ.get("HH_DB_ROLE")

    def fake_pool():
        opened.append(1)
        db.refuse_unsafe_db_role(FakeConn(None))

    db._get_pool = fake_pool
    if value is None:
        os.environ.pop("HH_DB_ROLE", None)
    else:
        os.environ["HH_DB_ROLE"] = value
    try:
        try:
            asyncio.run(main.refuse_unsafe_db_role_at_boot())
            return len(opened), None
        except db.UnsafeDbRole as e:
            return len(opened), e
    finally:
        db._get_pool = real_pool
        if saved is None:
            os.environ.pop("HH_DB_ROLE", None)
        else:
            os.environ["HH_DB_ROLE"] = saved


def test_pool_init_failure_leaves_no_pool():
    import psycopg2.pool
    from backend import database as db
    closed, calls = [], []

    class Pool:
        def __init__(self, *a, **k):
            pass

        def getconn(self):
            return FakeConn(None)

        def putconn(self, c):
            pass

        def closeall(self):
            closed.append(1)

    real = (psycopg2.pool.ThreadedConnectionPool, db._init_tables, db.refuse_unsafe_db_role, db._note_rls_state,
            db._pool, db._initialized)
    psycopg2.pool.ThreadedConnectionPool = Pool
    db._pool, db._initialized = None, False
    db._note_rls_state = lambda c: None

    def attempt():
        try:
            db._get_pool()
            return None
        except Exception as e:  # noqa: BLE001
            return e

    try:
        db.refuse_unsafe_db_role = lambda c: calls.append("refuse")

        def boom(c):
            calls.append("init")
            raise RuntimeError("migration failed")

        db._init_tables = boom
        first = attempt()
        check("an init failure raises, closes the pool and leaves none",
              isinstance(first, RuntimeError) and db._pool is None and len(closed) == 1 and not db._initialized, (first, closed))
        second = attempt()
        check("the second call runs init again, and fails again, instead of returning a half-made pool",
              isinstance(second, RuntimeError) and calls.count("init") == 2, (second, calls))
        check("the role check runs before init", calls[:2] == ["refuse", "init"], calls)
        calls.clear()

        def refuse(c):
            calls.append("refuse")
            raise db.UnsafeDbRole("no")

        db.refuse_unsafe_db_role = refuse
        check("a refusal doesn't reach the migrations", isinstance(attempt(), db.UnsafeDbRole) and "init" not in calls, calls)
        db.refuse_unsafe_db_role = lambda c: None
        db._init_tables = lambda c: calls.append("ok")
        check("once it can, it opens", attempt() is None and db._pool is not None and db._initialized)
    finally:
        (psycopg2.pool.ThreadedConnectionPool, db._init_tables, db.refuse_unsafe_db_role, db._note_rls_state,
         db._pool, db._initialized) = real


def test_startup_handler_gates_on_catalog_under_app():
    import asyncio
    from backend import database as db
    from backend import main
    calls = []
    real_pool, real_gate = db._get_pool, db.refuse_on_catalog_problems

    def gate(lists):
        calls.append(lists)
        raise db.UnsafeDbRole("catalog")

    db._get_pool, db.refuse_on_catalog_problems = (lambda: None), gate
    saved = os.environ.get("HH_DB_ROLE")
    os.environ["HH_DB_ROLE"] = "app"
    try:
        raised = None
        try:
            asyncio.run(main.refuse_unsafe_db_role_at_boot())
        except db.UnsafeDbRole as e:
            raised = e
        check("under app the startup handler gates on the catalog, with dna_server's lists",
              raised is not None and calls and "owned" in calls[0], (raised, calls[:1]))
    finally:
        db._get_pool, db.refuse_on_catalog_problems = real_pool, real_gate
        if saved is None:
            os.environ.pop("HH_DB_ROLE", None)
        else:
            os.environ["HH_DB_ROLE"] = saved


def test_startup_handler_unknown_value_refuses():
    opened, err = _handler_opens_pool("banana")
    check("an unknown HH_DB_ROLE opens the pool at startup and stops the boot", opened == 1 and err is not None,
          (opened, err))


def test_startup_handler_unset_opens_no_pool():
    for value in (None, "owner"):
        opened, err = _handler_opens_pool(value)
        check(f"HH_DB_ROLE={value}: startup opens no pool and raises nothing, as before",
              opened == 0 and err is None, (opened, err))


def test_health_top_level_keys_pinned():
    from backend import main
    wanted = {"status", "source", "assistant", "channel", "brokers", "schema_version", "apoe_list",
              "background_busy", "database"}
    got = set(main.health())
    check("/health's top-level keys are exactly the public ones", got == wanted, got ^ wanted)


def account_job_runs_sweep_and_survives_its_failure():
    from contextlib import contextmanager
    from backend import database as db
    from backend import main
    from backend.services import account_data, credential_purge
    from backend.services.glp1 import store as glp1

    order = []

    @contextmanager
    def ctx():
        yield object()

    def boom():
        order.append("sweep")
        raise RuntimeError("the sweep broke")

    patched = [(db, "get_db_context", ctx), (credential_purge, "sweep", boom),
               (glp1, "purge_past_procedures", lambda c: None),
               (account_data, "resume_open_deletions", lambda *a, **k: order.append("resume"))]
    for name in ("sweep_exports", "prune_deletion_records", "prune_deletion_notices"):
        patched.append((account_data, name, (lambda *a, **k: None)))
    saved = [(o, n, getattr(o, n)) for o, n, _ in patched]
    for o, n, v in patched:
        setattr(o, n, v)
    try:
        raised = None
        try:
            main._account_jobs_once(True)
        except Exception as e:  # noqa: BLE001
            raised = e
    finally:
        for o, n, v in saved:
            setattr(o, n, v)
    check("the deletion retries run first, and the sweep runs after them", order == ["resume", "sweep"], order)
    check("a sweep that fails doesn't fail the job", raised is None, raised)


def _run():
    from backend import database as db
    from backend import main
    from backend.services import db_context
    touched = []
    real_pool = db._get_pool
    db._get_pool = lambda *a, **k: touched.append(1) or real_pool(*a, **k)
    mode, strict = db_context.mode(), db_context.is_strict()
    try:
        db._rls_state = None
        h = main.health()
        check("/health has a database block", isinstance(h.get("database"), dict), h.get("database"))
        check("rls is null before the pool opened", h["database"].get("rls") is None, h["database"])
        check("context is the db_context mode", h["database"].get("context") == db_context.mode(), h["database"])
        check("the block carries nothing else (it is public)", set(h["database"]) == {"rls", "context"},
              h["database"])
        for answer, want in ((True, "bypassed"), (False, "applies")):
            fake = FakeConn(answer)
            db._note_rls_state(fake)
            h = main.health()
            check(f"a role that {'skips' if answer else 'is subject to'} RLS reads {want!r}",
                  h["database"]["rls"] == want, h["database"])
            check("read from pg_roles and pg_class, then rolled back",
                  "pg_roles" in fake.cur.sql and "relowner" in fake.cur.sql and fake.rolled_back)

        class Broken(FakeConn):
            def cursor(self):
                raise RuntimeError("no")
        db._note_rls_state(Broken(True))
        check("a failed read leaves rls null, not a guess", main.health()["database"]["rls"] is None)
        db_context.configure(mode="bound")
        check("context follows the mode", main.health()["database"]["context"] == "bound")
        check("no query for it (the pool is never touched)", not touched, touched)

        print("the operator's detail")
        r = next(r for r in main.app.routes if getattr(r, "path", "") == "/api/operator/health")
        deps = {d.call.__name__ for d in r.dependant.dependencies}
        check("the route requires an operator and answers 404 otherwise", deps == {"require_operator_hidden"}, deps)
        wanted = {"role", "db_role_setting", "rls", "mode", "strict", "catalog_checked_at", "catalog_problems",
                  "context_missing_since_boot", "principal_changes_since_boot", "thread_changes_since_boot",
                  "cross_user_blocks_since_boot", "person_conflicts_since_boot"}
        d = main._database_detail()
        check("the detail carries every field, and only those", set(d) == wanted, set(d) ^ wanted)
        db_context._bump("context_missing")
        check("a counter is db_context's, read live",
              main._database_detail()["context_missing_since_boot"] == d["context_missing_since_boot"] + 1)
        check("no query for the detail either", not touched, touched)
        check("/health itself carries none of it", not (set(main.health()["database"]) & (wanted - {"rls", "context"})))
    finally:
        db._get_pool = real_pool
        db._rls_state = None
        db_context.configure(mode=mode, strict=strict)
    test_boot_refusal()
    test_catalog_gate_refuses_only_under_app()
    test_pool_init_failure_leaves_no_pool()
    test_startup_handler_gates_on_catalog_under_app()
    test_startup_handler_unknown_value_refuses()
    test_startup_handler_unset_opens_no_pool()
    test_health_top_level_keys_pinned()
    account_job_runs_sweep_and_survives_its_failure()
    print(f"\n{'FAILED: ' + ', '.join(failures) if failures else 'all passed'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
