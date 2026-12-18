#!/usr/bin/env python3
"""Oura and Withings connects can't be finished in someone else's browser,
and an Oura sync can't move a row to another person.

1. The callbacks took the person from `state` alone, and `state` travels in a
   URL. A could start a connect, forward the provider's authorize link to B,
   and B's approval filed B's tokens under A — A's account then synced B's
   sleep, heart rate, weight and blood pressure. /connect now sets a cookie
   holding the state, and the callback requires it.
2. Oura rows are keyed on Oura's record id, and the upserts SET user_id =
   EXCLUDED.user_id, so two accounts that ever saw the same record took turns
   owning it. The update now applies only to the syncing person's own row.

(Tenancy audit, Oct 2026.)

`python backend/routers/test_provider_connect.py`.
"""

import os
import sys

os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from backend import database  # noqa: E402
from backend.routers import oura, withings  # noqa: E402

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


class Req:
    def __init__(self, cookies):
        self.cookies = cookies


class U:
    user_id, email = 1, "a@example.com"


def test_connect_sets_the_binding_cookie():
    os.environ.setdefault("OURA_CLIENT_ID", "x")
    os.environ.setdefault("OURA_CLIENT_SECRET", "x")
    os.environ.setdefault("WITHINGS_CLIENT_ID", "x")
    os.environ.setdefault("WITHINGS_CLIENT_SECRET", "x")
    for mod, svc in ((oura, "oura"), (withings, "withings")):
        mod._store_oauth_state = lambda *a, **k: None
        r = mod.initiate_oauth(U())
        cookie = r.headers.get("set-cookie", "")
        check(f"{svc}: connect sets hh_{svc}_oauth_state", f"hh_{svc}_oauth_state=" in cookie, cookie)
        check(f"{svc}: HttpOnly, scoped to the callback",
              "HttpOnly" in cookie and f"Path=/api/{svc}/auth/callback" in cookie, cookie)


def test_a_forwarded_link_is_refused():
    for mod, svc in ((oura, "oura"), (withings, "withings")):
        consumed = []
        mod._validate_and_get_user_from_state = lambda state: consumed.append(state) or 1
        r = mod.oauth_callback(Req({}), code="c", state="STATE-A", error=None)
        check(f"{svc}: no cookie -> invalid_state", "error=invalid_state" in r.headers["location"],
              r.headers["location"])
        check(f"{svc}: and the state is not redeemed", not consumed)
        r = mod.oauth_callback(Req({f"hh_{svc}_oauth_state": "STATE-B"}), code="c", state="STATE-A", error=None)
        check(f"{svc}: someone else's cookie -> invalid_state", "error=invalid_state" in r.headers["location"])


def test_oura_upserts_never_reassign_a_row():
    seen = []

    class Cur:
        def execute(self, q, p=None):
            seen.append(q)

    class Conn:
        def cursor(self, cursor_factory=None):
            return Cur()

    w = database.ConnectionWrapper(Conn())
    tables = ["oura_daily_sleep", "oura_daily_activity", "oura_daily_readiness", "oura_sleep_sessions",
              "oura_workouts", "oura_tags", "oura_daily_stress", "oura_webhook_subscriptions"]
    for t in tables:
        seen.clear()
        try:
            w.execute(f"INSERT OR REPLACE INTO {t} (id, user_id) VALUES (?, ?)", ("x", 1))
        except Exception:
            pass
        q = next((s for s in seen if "ON CONFLICT" in s), "")
        check(f"{t}: user_id not overwritten", "SET user_id" not in q, q[:120])
        check(f"{t}: update limited to the owner's row", q.rstrip().endswith(f"WHERE {t}.user_id = EXCLUDED.user_id"),
              q[-80:])


def _run():
    for t in (test_connect_sets_the_binding_cookie, test_a_forwarded_link_is_refused,
              test_oura_upserts_never_reassign_a_row):
        print(t.__name__)
        t()
    print(f"\n{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
