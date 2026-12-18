#!/usr/bin/env python3
"""/health reports schema_version without a query of its own (HUD-241).

`python backend/test_health_schema_version.py`. No database: the version is
what the migration runner recorded when this process opened its pool, and
null until then. Pins:
  * /health carries schema_version, null before any pool opened;
  * _run_migrations records the highest applied version, including ones it
    applies itself, and /health then reports it;
  * /health runs no query for it (the connection pool is never touched).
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
    def __init__(self, applied):
        self.applied, self.rows = applied, []

    def execute(self, q, params=None):
        if q.startswith("SELECT version FROM schema_migrations"):
            self.rows = [(v,) for v in self.applied]
        elif q.startswith("INSERT INTO schema_migrations"):
            self.applied.add(params[0])

    def fetchall(self):
        return self.rows


class FakeConn:
    def __init__(self, applied):
        self.cur = FakeCursor(applied)

    def cursor(self):
        return self.cur

    def commit(self):
        pass

    def rollback(self):
        pass


def _run():
    from backend import database as db
    from backend import main
    db._schema_version = None
    touched = []
    real_pool = db._get_pool
    db._get_pool = lambda *a, **k: touched.append(1) or real_pool(*a, **k)
    try:
        h = main.health()
        check("/health has schema_version, null before this process opened its pool",
              "schema_version" in h and h["schema_version"] is None, h.get("schema_version"))

        from backend import migrations
        import importlib
        import pkgutil
        versions = []
        for _, modname, _ in pkgutil.iter_modules(migrations.__path__):
            if modname.startswith("m"):
                v = getattr(importlib.import_module(f"backend.migrations.{modname}"), "MIGRATION_VERSION", None)
                if isinstance(v, int):
                    versions.append(v)
        repo_max = max(versions)
        # Everything applied: nothing runs, and the max is recorded.
        db._run_migrations(FakeConn(set(versions)))
        check("the migration runner records the highest applied version", db.schema_version() == repo_max,
              (db.schema_version(), repo_max))
        h = main.health()
        check("and /health reports it", h["schema_version"] == repo_max, h["schema_version"])
        check("without opening the pool (no query per request)", not touched, touched)
        db._note_schema_version({3, "x", True, 7})
        check("only integer versions count", db.schema_version() == 7, db.schema_version())
    finally:
        db._get_pool = real_pool
    print(f"\n{'FAILED: ' + ', '.join(failures) if failures else 'all passed'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
