"""Regression test for missing imports in backend.database._ensure_policies_on_owner.

On 2026-11-27 production needed a live hotfix in /data/FullDNA/backend/database.py
because `_ensure_policies_on_owner` referenced `Path` and `sys` without importing them,
causing startup RLS upkeep to catch a NameError and silently skip policy updates.
"""

import ast
import builtins
import os
import sys
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")


def test_ensure_policies_on_owner_imports_present():
    from backend import database as db

    assert hasattr(db, "Path") and db.Path is Path, "backend.database must import Path"
    assert hasattr(db, "sys") and db.sys is sys, "backend.database must import sys"

    # Verify AST of _ensure_policies_on_owner has no unbound globals.
    src = (ROOT / "backend" / "database.py").read_text()
    tree = ast.parse(src)
    fn = next(
        n for n in tree.body
        if isinstance(n, ast.FunctionDef) and n.name == "_ensure_policies_on_owner"
    )
    loaded = {
        n.id for n in ast.walk(fn)
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)
    }
    locals_and_args = {a.arg for a in fn.args.args}
    for n in ast.walk(fn):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
            locals_and_args.add(n.id)
        elif isinstance(n, ast.ExceptHandler) and n.name:
            locals_and_args.add(n.name)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            for alias in n.names:
                locals_and_args.add(alias.asname or alias.name.split(".")[0])

    mod_globals = set(vars(db).keys()) | set(dir(builtins))
    missing = sorted(loaded - locals_and_args - mod_globals)
    assert not missing, f"_ensure_policies_on_owner references undefined names: {missing}"


def test_ensure_policies_on_owner_invokes_upkeep():
    from backend import database as db
    from backend.services import app_rls, sql_reader

    fake_conn = object()
    called = {}

    def fake_ensure_schema(conn, owned, parent_owned, shared, **kw):
        called["sql_reader"] = (conn, owned, parent_owned, shared, kw)

    def fake_app_rls_ensure(conn, lists):
        called["app_rls"] = (conn, lists)

    with (
        mock.patch.object(sql_reader, "ensure_schema", side_effect=fake_ensure_schema),
        mock.patch.object(app_rls, "ensure", side_effect=fake_app_rls_ensure),
    ):
        db._ensure_policies_on_owner(fake_conn)

    assert called.get("sql_reader", (None,))[0] is fake_conn, "sql_reader.ensure_schema was not invoked"
    assert called.get("app_rls", (None,))[0] is fake_conn, "app_rls.ensure was not invoked"


def _run():
    test_ensure_policies_on_owner_imports_present()
    print("ok  test_ensure_policies_on_owner_imports_present")
    test_ensure_policies_on_owner_invokes_upkeep()
    print("ok  test_ensure_policies_on_owner_invokes_upkeep")


if __name__ == "__main__":
    _run()
