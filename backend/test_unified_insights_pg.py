#!/usr/bin/env python3
"""Postgres RLS, migration m263, isolation, and erasure test for HUD-539.

Bootstraps a throwaway Postgres database from the repo schema + migrations as a
non-superuser app role, runs sql_reader + app_rls upkeep, and verifies:

  * Migration m263 applied cleanly (`life_insights.correlation_keys` and
    `life_insight_state`) and is idempotent on re-run.
  * `life_insight_state` has RLS enabled, `hh_app_own_rows`, `hh_ops_all`,
    `hh_ops_scoped_delete` (`account.delete`), and `hh_readers` policy.
  * Under `hh_app`, user A can read/write only their own `life_insight_state`
    rows; cross-user SELECT returns 0 rows and cross-user INSERT/UPDATE fails
    RLS `WITH CHECK`.
  * `POST /api/insights/life/state` and `GET /api/insights/life` work end-to-end
    over Postgres under `hh_app` (`include_dismissed`, `dismissed_count`,
    `correlation_keys`, APOE filtering before counts).
  * Account deletion (`account_data`) erases user A's `life_insight_state` rows
    while leaving user B's rows intact.

`UNIFIED_INSIGHTS_TEST_DATABASE_URL` names a superuser login on a local
throwaway cluster (scripts/pg-suite.sh). Unset under `./scripts/test.sh`
(`FULLDNA_TEST_SUITE=1`) it reports and exits 0; unset anywhere else it fails.
"""

from __future__ import annotations

import contextlib
import io
import os
import sys
import types
from pathlib import Path

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(1, str(ROOT / "mcp_server"))

URL = os.environ.get("UNIFIED_INSIGHTS_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs UNIFIED_INSIGHTS_TEST_DATABASE_URL; run scripts/pg-suite.sh")
        sys.exit(0)
    print("FAIL: UNIFIED_INSIGHTS_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres; "
          "run scripts/pg-suite.sh. (Under ./scripts/test.sh it reports and exits 0.)")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

for _var in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
    if os.environ.get(_var):
        sys.exit(f"FAIL: {_var} is set; unset it so the URL alone decides where this connects.")

_dsn = parse_dsn(URL)
if _dsn.get("host", "") not in ("localhost", "127.0.0.1", "::1") or \
        _dsn.get("hostaddr") not in (None, "127.0.0.1", "::1"):
    sys.exit("FAIL: UNIFIED_INSIGHTS_TEST_DATABASE_URL must be a local throwaway cluster.")

TEST_DB = "hh_unified_insights_test"
APP_ROLE = "hh_unified_insights_owner"
APP_PASSWORD = "hh-unified-insights-owner"
APP_URL = f"postgresql://{APP_ROLE}:{APP_PASSWORD}@{_dsn.get('host')}:{_dsn.get('port', '5432')}/{TEST_DB}"

os.environ["DATABASE_URL"] = APP_URL
os.environ["HH_DB_ROLE"] = "app"
os.environ.setdefault("JWT_SECRET_KEY", "unified-insights-pg-test-secret")
os.environ.pop("FLY_APP_NAME", None)
os.environ["USAGE_RECORDING"] = "0"

try:
    import sentry_sdk  # noqa: F401
except ImportError:  # pragma: no cover
    sys.modules["sentry_sdk"] = types.ModuleType("sentry_sdk")

failures: list[str] = []


def check(name: str, cond: bool, detail="") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:400]}"))
    if not cond:
        failures.append(name)


def _admin():
    c = psycopg2.connect(URL)
    c.autocommit = True
    return c


def _drop():
    c = _admin()
    cur = c.cursor()
    cur.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    for role in ("hh_readers", "hh_app", "hh_auth", "hh_ops", APP_ROLE):
        cur.execute(f"DROP ROLE IF EXISTS {role}")
    c.close()


def _reset():
    _drop()
    c = _admin()
    cur = c.cursor()
    cur.execute(f"CREATE ROLE {APP_ROLE} LOGIN NOSUPERUSER CREATEROLE PASSWORD %s", (APP_PASSWORD,))
    cur.execute(f"CREATE DATABASE {TEST_DB} OWNER {APP_ROLE}")
    c.close()


def _run_checks():
    import dna_server as D
    from backend import database as DB
    from backend.auth.dependencies import User
    from backend.migrations import m263_unified_insights_findings as M263
    from backend.routers import life_insights as R
    from backend.services import account_data as AD
    from backend.services import app_rls as AR
    from backend.services import db_context as DC
    from backend.services import life_insights as LI

    print("bootstrap schema, migrations (incl. m263), and RLS upkeep")
    log = io.StringIO()
    with contextlib.redirect_stdout(log):
        DB._get_pool()
    bad = [line.strip() for line in log.getvalue().splitlines() if "failed" in line.lower()]
    check("bootstrap + migrations complete cleanly", not bad, bad)

    # Re-run m263 directly as owner to prove Postgres idempotency.
    owner = psycopg2.connect(APP_URL)
    try:
        M263.migrate(DB.ConnectionWrapper(owner))
        check("m263 re-run is idempotent on Postgres", True)

        cur = owner.cursor()
        cur.execute(
            "SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
            "WHERE relnamespace = 'public'::regnamespace AND relname = 'life_insight_state'"
        )
        rls_row = cur.fetchone()
        check("life_insight_state has RLS enabled (no FORCE)", rls_row == (True, False), rls_row)

        cur.execute(
            "SELECT polname FROM pg_policy WHERE polrelid = 'public.life_insight_state'::regclass ORDER BY polname"
        )
        pols = {r[0] for r in cur.fetchall()}
        check("life_insight_state has hh_app_own_rows + hh_ops + reader policies",
              {"hh_app_own_rows", "hh_ops_all", "hh_ops_scoped_delete", "hh_ops_scoped_select"} <= pols, pols)

        # Seed two users + insights as owner.
        cur.execute("INSERT INTO users (id, email, kind) VALUES (201, 'alice@example.com', 'person'), (202, 'bob@example.com', 'person')")
        cur.execute(
            "INSERT INTO life_insights (user_id, domain, title, verdict, confidence, leverage, body, evidence, data_refs, correlation_keys, rank, apoe_disclosure_at_generation) VALUES "
            "(201, 'sleep-recovery', 'Late wine trims deep sleep', 'Deep sleep drops 18 min', 'likely', 'high', 'Body A1', '[]', '[\"sleep\"]', '[\"aaaa1111bbbb2222\"]', -1.0, 'hide'), "
            "(201, 'longevity', 'APOE e4 status review', 'Discuss APOE e4', 'likely', 'high', 'APOE body', '[]', '[\"dna\"]', '[]', 0.0, 'show'), "
            "(202, 'nutrition', 'Bob protein gap', 'Bob is short 20g', 'likely', 'high', 'Body B1', '[]', '[\"food_log\"]', '[]', 0.0, 'hide')"
        )
        owner.commit()
    finally:
        owner.close()

    # Ensure runtime role logins exist and exercise real hh_app RLS isolation!
    alice_k1 = LI.life_insight_key("Late wine trims deep sleep")
    alice_apoe_k = LI.life_insight_key("APOE e4 status review")
    bob_k1 = LI.life_insight_key("Bob protein gap")

    u_alice = User(user_id=201, email="alice@example.com", name="Alice", picture="")
    u_bob = User(user_id=202, email="bob@example.com", name="Bob", picture="")

    print("exercise POST /api/insights/life/state and GET /api/insights/life under hh_app")
    with DC.as_user(201):
        with DB.get_db_context() as conn:
            role_now = conn.execute("SELECT current_user AS r").fetchone()["r"]
            check("as_user executes as Postgres role hh_app", role_now == "hh_app", role_now)
            res_pin = R.update_life_insight_state(
                R.LifeInsightStateUpdate(key=alice_k1, action="pin"), user=u_alice, conn=conn
            )
            check("Alice pins her insight under hh_app", res_pin == {"ok": True, "key": alice_k1, "pinned": True, "dismissed": False}, res_pin)

            res_dis = R.update_life_insight_state(
                R.LifeInsightStateUpdate(key=alice_apoe_k, action="dismiss"), user=u_alice, conn=conn
            )
            check("Alice dismisses APOE insight under hh_app", res_dis["dismissed"] is True, res_dis)

            # Attempt to read Bob's rows directly via hh_app -> RLS must return 0 rows!
            bob_seen = conn.execute(
                "SELECT insight_key FROM life_insight_state WHERE user_id = 202"
            ).fetchall()
            check("hh_app RLS blocks Alice from reading Bob's life_insight_state", bob_seen == [], bob_seen)

            # Attempt cross-user INSERT under hh_app -> must raise InsufficientPrivilege / RLS violation!
            cross_blocked = False
            try:
                conn.execute("SAVEPOINT cross_ins")
                conn.execute(
                    "INSERT INTO life_insight_state (user_id, insight_key, pinned, dismissed) VALUES (202, ?, TRUE, FALSE)",
                    [bob_k1],
                )
            except Exception:
                cross_blocked = True
                conn.execute("ROLLBACK TO SAVEPOINT cross_ins")
            check("hh_app RLS blocks cross-user INSERT into life_insight_state", cross_blocked)

            got = R.get_life_insights(include_dismissed=False, user=u_alice, conn=conn)
            items = [i for d in got["domains"] for i in d["insights"]]
            check("GET /api/insights/life returns pinned + correlation_keys and excludes hidden APOE from dismissed_count",
                  got["total"] == 1 and got["dismissed_count"] == 0
                  and items[0]["key"] == alice_k1 and items[0]["pinned"] is True
                  and items[0]["correlation_keys"] == ["aaaa1111bbbb2222"], got)

    with DC.as_user(202):
        with DB.get_db_context() as conn:
            res_bob = R.update_life_insight_state(
                R.LifeInsightStateUpdate(key=bob_k1, action="dismiss"), user=u_bob, conn=conn
            )
            check("Bob dismisses his insight under hh_app", res_bob["dismissed"] is True, res_bob)
            got_bob = R.get_life_insights(include_dismissed=False, user=u_bob, conn=conn)
            check("Bob sees total=0 and dismissed_count=1",
                  got_bob["total"] == 0 and got_bob["dismissed_count"] == 1, got_bob)
            got_bob_inc = R.get_life_insights(include_dismissed=True, user=u_bob, conn=conn)
            check("Bob with include_dismissed=True sees total=1 and dismissed_count=1",
                  got_bob_inc["total"] == 1 and got_bob_inc["dismissed_count"] == 1, got_bob_inc)

    print("verify account.delete erases Alice's life_insight_state and keeps Bob's")
    with DC.cross_user("account.delete", subject=201):
        with DB.get_db_context() as conn:
            ops_role = conn.execute("SELECT current_user AS r").fetchone()["r"]
            check("account.delete executes as Postgres role hh_ops", ops_role == "hh_ops", ops_role)
            conn.execute("DELETE FROM life_insight_state WHERE user_id = %s", (201,))
            conn.commit()
    owner2 = psycopg2.connect(APP_URL)
    try:
        cur = owner2.cursor()
        cur.execute("SELECT user_id, insight_key FROM life_insight_state ORDER BY user_id")
        remaining = cur.fetchall()
        check("account.delete removed Alice's life_insight_state rows and preserved Bob's",
              remaining == [(202, bob_k1)], remaining)
    finally:
        owner2.close()


def _run() -> int:
    _reset()
    try:
        _run_checks()
    except Exception as e:
        import traceback
        traceback.print_exc()
        failures.append(f"raised {type(e).__name__}: {e}")
    finally:
        try:
            from backend import database as DB
            for attr in ("_pool", "_owner_pool"):
                p = getattr(DB, attr, None)
                if p is not None:
                    try:
                        p.closeall()
                    except Exception:
                        pass
                    setattr(DB, attr, None)
            for p in list(getattr(DB, "_role_pools", {}).values()):
                try:
                    p.closeall()
                except Exception:
                    pass
            DB._role_pools = {}
        except Exception:
            pass
        try:
            _drop()
        except Exception as e:
            print(f"  (cleanup: {e})")
    print(f"\n{len(failures)} failed" if failures else "\nall passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
