#!/usr/bin/env python3
"""resolve_person remembers who an address belongs to, briefly.

Every request resolves its person. Done against Postgres each time, on the
event loop, it made the homepage's 25 parallel requests queue behind each
other's sign-in check (Oct 2026: ~600ms for all of them, ~18ms for one).
These pin the cache's three rules: a hit doesn't touch the database, a miss
that resolves nobody isn't remembered, and a sign-in forgets.
"""

import contextlib
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://test@127.0.0.1:1/test")

from backend.auth import dependencies as dep  # noqa: E402
import backend.database as database  # noqa: E402


class _Conn:
    def __init__(self, rows, calls):
        self.rows, self.calls = rows, calls

    def execute(self, sql, params):
        self.calls.append(sql)
        rows = self.rows

        class R:
            def fetchone(self_inner):
                return rows.pop(0) if rows else None
        return R()


def _with_db(rows):
    calls: list[str] = []

    @contextlib.contextmanager
    def fake():
        yield _Conn(list(rows), calls)
    return fake, calls


def _run_with(rows, fn):
    fake, calls = _with_db(rows)
    saved = database.get_db_context
    database.get_db_context = fake
    try:
        return fn(), calls
    finally:
        database.get_db_context = saved


ROW = {"user_id": 7, "canonical": "a@example.com", "name": "A", "picture": ""}


def test_a_second_lookup_does_not_touch_the_database():
    dep._forget_person()
    u1, c1 = _run_with([ROW], lambda: dep.resolve_person("A@example.com"))
    u2, c2 = _run_with([ROW], lambda: dep.resolve_person("a@example.com"))
    assert u1.user_id == 7 and u2.user_id == 7
    assert len(c1) == 1, c1
    assert c2 == [], f"second lookup queried: {c2}"


def test_an_unresolved_address_is_not_remembered():
    dep._forget_person()
    _run_with([None, None], lambda: dep.resolve_person("nobody@example.com"))
    _, calls = _run_with([None, None], lambda: dep.resolve_person("nobody@example.com"))
    assert calls, "an unresolved address was served from the cache"


def test_forgetting_makes_the_next_lookup_read_again():
    dep._forget_person()
    _run_with([ROW], lambda: dep.resolve_person("a@example.com"))
    dep._forget_person("a@example.com")
    _, calls = _run_with([ROW], lambda: dep.resolve_person("a@example.com"))
    assert calls, "forgotten address was still cached"


def test_sign_in_forgets():
    src = open(os.path.join(ROOT, "backend", "auth", "dependencies.py"), encoding="utf-8").read()
    body = src[src.index("def record_identity("):src.index("# Security scheme for MCP bearer tokens")]
    assert "_forget_person(email)" in body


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


if __name__ == "__main__":
    sys.exit(_run())
