#!/usr/bin/env python3
"""Regression test: POST /api/insights/life/daily must bind db_context.as_user
before start_generation touches life_insights_runs.

Without it, strict RLS enforcement rejects start_generation's SELECT/INSERT
on life_insights_runs with NoDbContext (HTTP 500) on every 04:00 cron run.
"""

import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def _fake_request(token: str, host: str = "127.0.0.1"):
    return SimpleNamespace(
        client=SimpleNamespace(host=host),
        headers={"authorization": f"Bearer {token}"},
    )


def test_daily_binds_user_context_before_start_generation():
    from backend.routers import life_insights as router_mod
    from backend.services import cron_lookup, db_context, life_insights as svc

    seen_principals = []
    real_lookup = cron_lookup.person_by_address
    real_start = svc.start_generation
    real_token_file = router_mod.CRON_TOKEN_FILE

    with tempfile.NamedTemporaryFile("w", delete=False) as tf:
        tf.write("test-cron-token\n")
        token_path = Path(tf.name)

    def fake_lookup(email: str):
        return {"id": 42} if email == "person@example.com" else None

    def fake_start(user_id):
        seen_principals.append((user_id, db_context.current()))
        return True

    router_mod.CRON_TOKEN_FILE = token_path
    cron_lookup.person_by_address = fake_lookup
    svc.start_generation = fake_start
    try:
        res = router_mod.daily_life_insights(_fake_request("test-cron-token"), "person@example.com")
        check("returns started=True and user_id=42", res == {"started": True, "user_id": 42}, res)
        check("start_generation ran under Person(42)",
              seen_principals == [(42, db_context.Person(42))], seen_principals)
        check("principal cleared after request", db_context.current() is None,
              db_context.current())
    finally:
        router_mod.CRON_TOKEN_FILE = real_token_file
        cron_lookup.person_by_address = real_lookup
        svc.start_generation = real_start
        token_path.unlink(missing_ok=True)


def test_daily_unknown_account_returns_404():
    from fastapi import HTTPException
    from backend.routers import life_insights as router_mod
    from backend.services import cron_lookup

    real_lookup = cron_lookup.person_by_address
    real_token_file = router_mod.CRON_TOKEN_FILE

    with tempfile.NamedTemporaryFile("w", delete=False) as tf:
        tf.write("test-cron-token\n")
        token_path = Path(tf.name)

    router_mod.CRON_TOKEN_FILE = token_path
    cron_lookup.person_by_address = lambda email: None
    try:
        got = None
        try:
            router_mod.daily_life_insights(_fake_request("test-cron-token"), "nobody@example.com")
        except HTTPException as e:
            got = e.status_code
        check("missing account raises 404", got == 404, got)
    finally:
        router_mod.CRON_TOKEN_FILE = real_token_file
        cron_lookup.person_by_address = real_lookup
        token_path.unlink(missing_ok=True)


def _run():
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(name)
            try:
                fn()
            except Exception as e:
                check(name, False, f"raised {type(e).__name__}: {e}")
    if failures:
        print(f"{len(failures)} failed")
        sys.exit(1)
    print("all passed")


if __name__ == "__main__":
    _run()
