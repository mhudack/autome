#!/usr/bin/env python3
"""The per-transaction person, decided without a database (HUD-438 a1).

`python backend/services/test_db_context.py`. Pure: the decision table, the
binding statement, query types, set-once binding, as_user, spawn and the
reason registry. backend/test_app_rls_pg.py proves the same against a real
Postgres.
"""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

import psycopg2.sql  # noqa: E402

from backend.services import db_context as D  # noqa: E402

FAILS: list[str] = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + (f"  ({detail})" if detail and not cond else ""))
    if not cond:
        FAILS.append(name)


def raises(fn, exc) -> bool:
    try:
        fn()
    except exc:
        return True
    except Exception:  # noqa: BLE001
        return False
    return False


A, B = D.Person(1), D.Person(2)


def dec(**kw):
    base = dict(idle=True, recorded=D._UNBOUND, principal=None, passthrough=False,
                mode="bound", strict=False)
    base.update(kw)
    return D.decide(**base)


def test_decide():
    d = dec(principal=A)
    check("a new transaction is bound to the principal", d.bind == A and d.record == A and not d.event)
    d = dec(principal=None)
    check("a new transaction with nobody binds EMPTY values, not nothing (finding 2)",
          d.bind is D._EMPTY and d.event == "context_missing" and d.error is None)
    d = dec(principal=None, strict=True)
    check("strict: nobody raises NoDbContext", d.error is D.NoDbContext)
    d = dec(idle=False, recorded=A, principal=A)
    check("inside a transaction, the same principal binds nothing again", d.bind is None and not d.event)
    d = dec(idle=False, recorded=A, principal=B)
    check("inside a transaction, a different principal raises; never re-bound (finding 1)",
          d.error is D.PrincipalChanged and d.bind is None)
    d = dec(idle=False, recorded=A, principal=None)
    check("inside a transaction, losing the principal raises too", d.error is D.PrincipalChanged)
    d = dec(idle=False, recorded=A, principal=D.Person(1, "operator"))
    check("a kind change inside a transaction is a change", d.error is D.PrincipalChanged)
    d = dec(passthrough=True, principal=None)
    check("SELECT 1 / DISCARD ALL pass through with no principal (finding 15)",
          d.bind is None and d.record is D._UNBOUND and not d.event and d.error is None)
    d = dec(idle=False, recorded=D._UNBOUND, principal=A)
    check("a transaction a liveness probe opened binds at its first real statement",
          d.bind == A and d.record == A)
    d = dec(idle=False, recorded=A, passthrough=True, principal=B)
    check("a passthrough inside a bound transaction leaves the record alone", d.record == A and d.error is None)
    d = dec(principal=D.MAINTENANCE)
    check("bound mode binds maintenance to empty values (a1 review)",
          d.bind is D.MAINTENANCE and d.record is D.MAINTENANCE and not d.event)
    check("and the binding statement for it is all empty", D.setting_sql(D.MAINTENANCE).count("''") == 6)
    d = dec(principal=D.MAINTENANCE, mode="shadow")
    check("shadow mode leaves maintenance alone", d.bind is None and d.record is D.MAINTENANCE)
    d = dec(idle=False, recorded=D.MAINTENANCE, principal=D.MAINTENANCE)
    check("maintenance inside its own transaction binds nothing again", d.bind is None and d.error is None)
    d = dec(idle=False, recorded=A, principal=D.MAINTENANCE)
    check("maintenance inside a person's transaction is a change", d.error is D.PrincipalChanged)
    d = dec(principal=D.PRE_AUTH)
    check("a pre-auth lookup is deliberate, not missing, and binds empty",
          d.bind is D.PRE_AUTH and d.event is None and d.error is None)
    d = dec(principal=None, strict=True, mode="shadow")
    check("shadow mode never changes SQL and never raises",
          d.bind is None and d.error is None and d.event == "context_missing")
    d = dec(idle=False, recorded=A, principal=B, mode="shadow")
    check("shadow mode records a change without raising", d.error is None and d.event == "principal_changes")
    d = dec(idle=False, recorded=D._EMPTY, principal=None)
    check("a transaction bound to nobody stays nobody's", d.bind is None and d.error is None)
    d = dec(idle=False, recorded=D._EMPTY, principal=A)
    check("a transaction bound to nobody can't become someone's", d.error is D.PrincipalChanged)


def test_setting_sql():
    s = D.setting_sql(D.Person(42, "agent"))
    check("binding sets every setting, transaction-local",
          s.count("set_config(") == 6 and s.count(", true)") == 6 and "'42'" in s and "'agent'" in s)
    check("a person's transaction clears the credential settings",
          "'hh.auth_email', ''" in s and "'hh.auth_key', ''" in s)
    e = D.setting_sql(D._EMPTY)
    check("EMPTY sets every value to ''", e.count("''") == 6)
    check("cross-user sets the reason and no person",
          "'x.read'" in D.setting_sql(D.CrossUser("x.read")) and "'hh.user_id', ''" in D.setting_sql(D.CrossUser("x.read")))
    check("no % in the binding statement (caller params are interpolated over it)", "%" not in s + e)
    check("Person refuses a non-integer id", raises(lambda: D.Person("1 OR true"), ValueError))
    check("Person refuses bool, zero and negative ids",
          raises(lambda: D.Person(True), ValueError) and raises(lambda: D.Person(0), ValueError)
          and raises(lambda: D.Person(-3), ValueError))
    check("Person refuses an unknown kind", raises(lambda: D.Person(1, "root"), ValueError))
    check("CrossUser refuses a reason outside the pattern",
          raises(lambda: D.CrossUser("x'; drop"), ValueError) and raises(lambda: D.CrossUser("nodot"), ValueError))
    check("setting_sql refuses anything else", raises(lambda: D.setting_sql("1"), ValueError))


def test_query_types():
    check("str passes through _as_text", D._as_text("SELECT 2", None) == "SELECT 2")
    check("bytes pass through (execute_values)", D._as_text(b"SELECT 2", None) == b"SELECT 2")
    # Composable is rendered on a real connection: backend/test_app_rls_pg.py.
    check("an unknown query type raises TypeError", raises(lambda: D._as_text(42, None), TypeError))
    check("prefix on bytes stays bytes", D.prefixed(b"SELECT 2", A).endswith(b"; SELECT 2"))
    check("prefix on str", D.prefixed("SELECT 2", A).endswith("; SELECT 2"))
    class FakeCopy:
        def __init__(self):
            self.ran = []
        def copy_from(self, *a, **k):
            self.ran.append("copy_from")
        def execute(self, sql, *a):
            self.ran.append(sql.split()[0])
        def copy_expert(self, *a, **k):
            self.ran.append("copy_expert")
        rowcount = 1
    saved = dict(D._config)
    try:
        D._config["mode"] = "shadow"
        f = FakeCopy(); D.bulk_copy(f, "variants", ("a",), None)
        check("as the owner, bulk_copy is COPY as before", f.ran == ["copy_from"], f.ran)
        check("and a load may juggle indexes", D.indexes_may_be_juggled())
        D._config["mode"] = "bound"
        f = FakeCopy(); D.bulk_copy(f, "variants", ("a",), None)
        check("bound to a role, through copy_via_temp", "copy_expert" in f.ran and "INSERT" in f.ran, f.ran)
        check("and a load leaves the indexes alone", not D.indexes_may_be_juggled())
    finally:
        D._config.update(saved)
    raw = "UPDATE t SET name = 'Björn'".encode("utf-8")
    check("bytes stay byte for byte with a non-ASCII value", D.prefixed(raw, A).endswith(b"; " + raw) and "Björn".encode() in D.prefixed(raw, A))
    check("SET TRANSACTION bytes stay intact", D.prefixed(b"SET TRANSACTION READ ONLY", A).startswith(b"SET TRANSACTION READ ONLY; "))
    check("SET TRANSACTION stays first, the binding after it",
          D.prefixed("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ", A).startswith("SET TRANSACTION")
          and "set_config" in D.prefixed("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ", A))
    for q in ("SELECT 1", " select 1 ;", b"SELECT 1", "DISCARD ALL"):
        check(f"passthrough recognizes {q!r}", D._is_passthrough(q))
    for q in ("SELECT 1 FROM users", "SELECT 11", "DISCARD TEMP"):
        check(f"passthrough refuses {q!r}", not D._is_passthrough(q))


def _fresh(fn):
    import contextvars
    return contextvars.Context().run(fn)


def test_binding():
    def same():
        D._bind_principal(1)
        D._bind_principal(1)
        return D.current()
    check("binding the same person twice is a no-op", _fresh(same) == A)

    def upgrade():
        D._bind_principal(1)
        D._bind_principal(1, "operator")
        D._bind_principal(1)   # a later person-kind bind doesn't downgrade
        return D.current()
    check("an operator dependency over require_auth upgrades the kind", _fresh(upgrade) == D.Person(1, "operator"))

    def conflict():
        D._bind_principal(1)
        D._bind_principal(2)
    check("a second, different person in one request raises (finding 9)",
          raises(lambda: _fresh(conflict), D.PrincipalConflict))

    def after_pre_auth():
        with D.pre_auth():
            inside = D.current()
        D._bind_principal(1)
        return inside, D.current()
    inside, after = _fresh(after_pre_auth)
    check("pre_auth is PRE_AUTH inside and gone after", inside is D.PRE_AUTH and after == A)

    def as_other():
        D._bind_principal(1)
        with D.as_user(2):
            pass
    check("as_user inside a different bound person raises (finding 10)",
          raises(lambda: _fresh(as_other), D.PrincipalConflict))

    def as_same():
        D._bind_principal(1)
        with D.as_user(1):
            return D.current()
    check("as_user inside the same person is allowed", _fresh(as_same) == A)

    def nested_in_sweep():
        D.CROSS_USER_REASONS["test.sweep"] = D.Reason("test only")
        try:
            with D.cross_user("test.sweep"):
                outer = D.current()
                with D.as_user(2):
                    inner = D.current()
                back = D.current()
            return outer, inner, back, D.current()
        finally:
            del D.CROSS_USER_REASONS["test.sweep"]
    outer, inner, back, end = _fresh(nested_in_sweep)
    check("a sweep is cross-user, each person inside it as_user, and both reset",
          outer == D.CrossUser("test.sweep") and inner == B and back == outer and end is None)
    check("cross_user refuses an unregistered reason",
          raises(lambda: _fresh(lambda: D.cross_user("not.registered").__enter__()), ValueError))


def test_spawn():
    seen = {}

    def bound_then_spawn():
        D._bind_principal(1)
        t = D.spawn(lambda: seen.setdefault("plain", D.current()))
        t.join()
        t = D.spawn(lambda: seen.setdefault("as", D.current()), as_user_id=2)
        t.join()
        th = threading.Thread(target=lambda: seen.setdefault("thread", D.current()))
        th.start()
        th.join()
    _fresh(bound_then_spawn)
    check("spawn never inherits the starter's person", seen.get("plain") is None)
    check("spawn(as_user_id=) acts for that person only", seen.get("as") == B)
    check("a bare thread starts with no principal (Python 3.12)", seen.get("thread") is None)


def test_cursor_classes():
    import psycopg2.extensions
    import psycopg2.extras
    for f in (psycopg2.extensions.cursor, psycopg2.extras.RealDictCursor, psycopg2.extras.DictCursor):
        h = D.hooked(f)
        check(f"hooked({f.__name__}) is a subclass of it and of the hook",
              issubclass(h, f) and issubclass(h, D._HookMixin))
        check(f"hooked({f.__name__}) is cached and idempotent", D.hooked(f) is h and D.hooked(h) is h)
    check("HHConnection overrides cursor()", D.HHConnection.cursor is not psycopg2.extensions.connection.cursor)


def test_modes():
    m, st = D.mode(), D.is_strict()
    D.configure(mode="bound", strict=True)
    check("bound + strict is strict", D.is_strict())
    D.configure(mode="shadow")
    check("shadow is never strict", not D.is_strict())
    check("an unknown mode is refused", raises(lambda: D.configure(mode="loose"), ValueError))
    D.configure(mode=m, strict=st)


def test_auth_binder():
    bound = lambda **k: D._auth_principal(**k)   # noqa: E731
    p = bound(email=" Taylor@Example.COM ", source="jwt")
    check("an address is normalized", p.email == "taylor@example.com" and p.key is None)
    check("a key is namespaced by its table", bound(key=("mcp_tokens", "j1"), source="jwt").key == "mcp_tokens:j1")
    for kw, why in ((dict(email="a@b.c", source="presented"), "a typed address"),
                    (dict(key=("mcp_tokens", "j"), source="presented"), "a jti not from a verified JWT"),
                    (dict(key=("oura_accounts", "o"), source="presented"), "an Oura id without the signature"),
                    (dict(key=("oauth_states", "s"), source="jwt"), "a table bound from the wrong source"),
                    (dict(key=("food_log", "1"), source="presented"), "a table with no namespace")):
        try:
            bound(**kw)
            check(f"refused: {why}", False)
        except ValueError:
            check(f"refused: {why}", True)
    check("no value, no key", bound(key=("oauth_states", None), source="presented").key is None)
    for raw, why in (("x" * 600, "over-long"), ("a\x00b", "NUL"), ("a\ud800b", "lone surrogate")):
        check(f"{why} request input binds no key and doesn't raise",
              bound(key=("oauth_states", raw), source="presented").key is None)
        check(f"{why} address binds no address and doesn't raise",
              bound(email=raw, source="jwt").email is None)
    with D.auth_bound(email="a@b.c", source="waitlist_token"):
        with D.auth_bound(key=("invite_codes", "C1"), source="presented"):
            inner = D.current()
        check("an inner binding adds to the outer one and ends with its block",
              inner == D.AuthKey("a@b.c", "invite_codes:C1") and D.current() == D.AuthKey("a@b.c", None))
    check("gone after the block", D.current() is None)
    secret = D.AuthKey("private@example.com", "mcp_tokens:s3cret")
    check("repr and logs carry neither value",
          "private" not in repr(secret) and "s3cret" not in repr(secret) and D._describe(secret) == "auth_key")
    sql = D.setting_sql(D.AuthKey("o'neil%@x.example", "oauth_states:a'%b"))
    check("arbitrary characters are hex-encoded: no quote, no % reaches the statement",
          "o'neil" not in sql and "%" not in sql and "a'" not in sql and sql.count("convert_from") == 2)
    check("a transaction bound to a credential records as itself",
          dec(principal=secret).record == secret and dec(principal=secret).bind == secret)
    d = dec(idle=False, recorded=secret, principal=D.Person(3))
    check("a person inside a credential's transaction is a principal change", d.error is D.PrincipalChanged)
    with D.maybe_as_user(None):
        check("maybe_as_user(None) binds nobody", D.current() is None)
    with D.maybe_as_user(9):
        check("maybe_as_user(9) binds that person", D.current() == D.Person(9))
    mode = D.mode()
    try:
        D.configure(mode="shadow")
        with D.as_user(7):
            with D.maybe_as_user(8):
                check("shadow: a different person is left alone, not refused", D.current() == D.Person(7))
        D.configure(mode="bound")
        with D.as_user(7):
            try:
                with D.maybe_as_user(8):
                    pass
                check("bound: a different person is refused", False)
            except D.PrincipalConflict:
                check("bound: a different person is refused", True)
    finally:
        D.configure(mode=mode)


def maybe_as_user_counts_a_different_person():
    mode = D.mode()
    before = D.stats()
    try:
        D.configure(mode="shadow")
        with D.as_user(7):
            with D.maybe_as_user(8):
                pass
            with D.maybe_as_user(7):
                pass
        after = D.stats()
        check("a different person is counted, apart from principal changes",
              after["person_conflicts"] == before["person_conflicts"] + 1
              and after["principal_changes"] == before["principal_changes"], (before, after))
    finally:
        D.configure(mode=mode)


def _run() -> int:
    for t in (maybe_as_user_counts_a_different_person, test_auth_binder, test_decide, test_setting_sql, test_query_types, test_binding, test_spawn,
              test_cursor_classes, test_modes):
        t()
    print(f"\n{len(FAILS)} failed" if FAILS else "\nall passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(_run())
