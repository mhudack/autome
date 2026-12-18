#!/usr/bin/env python3
"""Real Postgres upgrade + RLS isolation test for m268_withings_segmental_body_comp (HUD-565).

Verifies:
  1. Pre-m268 database with `withings_sync_state.history_complete = TRUE` upgrades
     cleanly through `database._run_migrations(conn)`, recording version 268 and
     resetting `history_complete = FALSE, history_cursor = NULL` for `measurements`.
  2. Re-running `m268.migrate(wrapper)` is idempotent.
  3. `_upsert_measurement` writes whole-body Body Scan extras and 5 segmental rows
     for two distinct users (`A` and `B`) cleanly on real Postgres.
  4. `app_rls` + `sql_reader` upkeep leaves `rls_catalog.catalog_problems` at 0.
  5. Under `hh_app` (user A bound) and `hh_reader_<A>`, user A sees ONLY user A's
     segmental rows and zero rows from user B.

`M268_TEST_DATABASE_URL` names a superuser login on a local throwaway cluster
(scripts/pg-suite.sh provides one). Unset under ./scripts/test.sh
(FULLDNA_TEST_SUITE=1) it reports and exits 0; unset anywhere else it fails.
"""

from __future__ import annotations

import contextlib
import io
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

URL = os.environ.get("M268_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs M268_TEST_DATABASE_URL; run in CI or scripts/pg-suite.sh")
        sys.exit(0)
    print("FAIL: M268_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres.")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_m268_segmental_test"
APP_ROLE = "hh_m268_app"
APP_PASSWORD = "hh-m268-app-pw"
GROUP = "hh_readers"

failures: list[str] = []


def check(name: str, cond: bool, detail="") -> None:
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {str(detail)[:600]}")
        failures.append(name)


def _admin(db: str | None = None):
    if db:
        d = parse_dsn(URL)
        c = psycopg2.connect(
            dbname=db,
            user=d.get("user", "postgres"),
            password=d.get("password", ""),
            host=d.get("host"),
            port=d.get("port", "5432"),
        )
    else:
        c = psycopg2.connect(URL)
    c.autocommit = True
    return c


def _app_url() -> str:
    d = parse_dsn(URL)
    return (
        f"postgresql://{APP_ROLE}:{APP_PASSWORD}@"
        f"{d.get('host', 'localhost')}:{d.get('port', '5432')}/{TEST_DB}"
    )


def _refuse_unless_throwaway() -> None:
    for var in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
        if os.environ.get(var):
            sys.exit(f"FAIL: {var} is set; unset it before running.")
    d = parse_dsn(URL)
    if d.get("host", "") not in ("localhost", "127.0.0.1", "::1") or d.get("hostaddr") not in (None, "127.0.0.1", "::1"):
        sys.exit("FAIL: M268_TEST_DATABASE_URL must be a local throwaway cluster.")


def _drop_all(extra_roles: tuple[str, ...] = ()) -> None:
    c = _admin()
    cur = c.cursor()
    cur.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    for role in (*extra_roles, GROUP, "hh_app", "hh_auth", "hh_ops", APP_ROLE):
        cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
        if cur.fetchone():
            cur.execute(f"DROP ROLE {role}")
    c.close()


def _sample_group(grpid: int, ts_epoch: int, torso_m: int) -> dict:
    return {
        "grpid": grpid,
        "date": ts_epoch,
        "model": "Body Scan",
        "modelid": 10,
        "measures": [
            {"type": 1, "value": 8500, "unit": -2},
            {"type": 76, "value": 6400, "unit": -2, "position": 7},
            {"type": 170, "value": 42, "unit": -1, "position": 7},
            {"type": 226, "value": 1910, "unit": 0, "position": 7},
            {"type": 173, "value": torso_m + 150, "unit": -2, "position": 12},
            {"type": 174, "value": 880, "unit": -2, "position": 12},
            {"type": 175, "value": torso_m, "unit": -2, "position": 12},
            {"type": 173, "value": 440, "unit": -2, "position": 3},
            {"type": 174, "value": 75, "unit": -2, "position": 3},
            {"type": 175, "value": 420, "unit": -2, "position": 3},
            {"type": 173, "value": 430, "unit": -2, "position": 2},
            {"type": 174, "value": 74, "unit": -2, "position": 2},
            {"type": 175, "value": 410, "unit": -2, "position": 2},
            {"type": 173, "value": 1150, "unit": -2, "position": 10},
            {"type": 174, "value": 310, "unit": -2, "position": 10},
            {"type": 175, "value": 1080, "unit": -2, "position": 10},
            {"type": 173, "value": 1140, "unit": -2, "position": 11},
            {"type": 174, "value": 305, "unit": -2, "position": 11},
            {"type": 175, "value": 1070, "unit": -2, "position": 11},
        ],
    }


def main() -> int:
    _refuse_unless_throwaway()
    _drop_all()
    reader_roles: list[str] = []
    try:
        c = _admin()
        cur = c.cursor()
        cur.execute(f"CREATE ROLE {APP_ROLE} LOGIN PASSWORD %s CREATEROLE", (APP_PASSWORD,))
        cur.execute(f"CREATE DATABASE {TEST_DB} OWNER {APP_ROLE}")
        c.close()

        # Pre-seed schema_migrations with 268 so initial bootstrap stops at m267.
        pre = psycopg2.connect(_app_url())
        pre.autocommit = True
        pre.cursor().execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY)")
        pre.cursor().execute("INSERT INTO schema_migrations (version) VALUES (268) ON CONFLICT DO NOTHING")
        pre.close()

        os.environ["DATABASE_URL"] = _app_url()
        os.environ.setdefault("JWT_SECRET_KEY", "m268-upgrade-test-secret-key-0123456789abcdef")
        from backend import database  # noqa: E402
        from backend.migrations import m268_withings_segmental_body_comp as m268  # noqa: E402
        from backend.services import app_rls, rls_catalog, sql_reader  # noqa: E402
        from mcp_server import dna_server  # noqa: E402
        from pipeline import withings_client as wc  # noqa: E402

        with contextlib.redirect_stdout(io.StringIO()):
            database._get_pool()
        database.close_pools()

        conn = psycopg2.connect(_app_url())
        cur = conn.cursor()

        # Seed two users + pre-m268 withings_sync_state with history_complete=TRUE
        cur.execute("INSERT INTO users (email, name, kind) VALUES ('alice@example.test', 'Alice', 'person') RETURNING id")
        uid_a = cur.fetchone()[0]
        cur.execute("INSERT INTO users (email, name, kind) VALUES ('bob@example.test', 'Bob', 'person') RETURNING id")
        uid_b = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO withings_sync_state (data_type, user_id, last_sync_date, total_records, history_complete, history_cursor) "
            "VALUES ('measurements', %s, '2026-12-13', 100, TRUE, '2009-01-01')",
            (uid_a,),
        )
        cur.execute("DELETE FROM schema_migrations WHERE version = 268")
        conn.commit()

        # 1. Run real discovery + migration via database._run_migrations(conn), then idempotent re-run
        wrapper = database.ConnectionWrapper(conn)
        with contextlib.redirect_stdout(io.StringIO()):
            database._run_migrations(conn)
            m268.migrate(wrapper)
        conn.commit()

        cur.execute("SELECT 1 FROM schema_migrations WHERE version = 268")
        check("schema_migrations recorded version 268", cur.fetchone() is not None)

        cur.execute(
            "SELECT history_complete, history_cursor FROM withings_sync_state "
            "WHERE data_type = 'measurements' AND user_id = %s",
            (uid_a,),
        )
        check("m268 reset measurements history_complete for backfill", cur.fetchone() == (False, None))

        # 2. Exercise the REAL Postgres batch sync path (`_batch_upsert_withings`):
        #    - duplicate grpid within the same batch (must dedupe without CardinalityViolation)
        #    - partial re-sync verifying COALESCE preserves existing Body Scan columns
        #    - two distinct users sharing the same grpid (proving zero cross-tenant overwrite)
        #    - segmental-only group (no whole-body weight)
        g_alice_full = _sample_group(5001, 1765612800, 3450)
        g_alice_partial = {
            "grpid": 5001,
            "date": 1765612800,
            "model": "Body Scan",
            "measures": [{"type": 1, "value": 8510, "unit": -2}],
        }
        g_alice_seg_only = {
            "grpid": 5002,
            "date": 1765699200,
            "model": "Body Scan",
            "measures": [
                {"type": 175, "value": 3480, "unit": -2, "position": 12},
                {"type": 174, "value": 870, "unit": -2, "position": 12},
                {"type": 173, "value": 3630, "unit": -2, "position": 12},
            ],
        }
        g_bob_same_grpid = _sample_group(5001, 1765612800, 2900)

        wc._batch_upsert_withings(wrapper, "measurements", [g_alice_full, g_alice_full, g_alice_seg_only], user_id=uid_a)
        wc._batch_upsert_withings(wrapper, "measurements", [g_alice_partial], user_id=uid_a)
        wc._batch_upsert_withings(wrapper, "measurements", [g_bob_same_grpid], user_id=uid_b)
        conn.commit()

        cur.execute("SELECT COUNT(*) FROM withings_segmental_measurements WHERE user_id = %s", (uid_a,))
        check("Alice has 6 segmental rows (5 from 5001 + 1 from segmental-only 5002)", cur.fetchone()[0] == 6)
        cur.execute("SELECT COUNT(*) FROM withings_segmental_measurements WHERE user_id = %s", (uid_b,))
        check("Bob has 5 segmental rows with same grpid=5001 (no cross-tenant collision)", cur.fetchone()[0] == 5)
        cur.execute(
            "SELECT weight, visceral_fat, basal_metabolic_rate, device_model FROM withings_measurements "
            "WHERE user_id = %s AND grpid = 5001",
            (uid_a,),
        )
        alice_m = cur.fetchone()
        check("batch COALESCE preserved visceral_fat/BMR on partial re-sync while updating weight",
              alice_m is not None
              and abs(alice_m[0] - 85.1) < 0.01
              and abs(alice_m[1] - 4.2) < 0.01
              and abs(alice_m[2] - 1910.0) < 0.01
              and alice_m[3] == "Body Scan",
              alice_m)

        # 3. Run app_rls + sql_reader upkeep and verify rls_catalog reports 0 problems
        with contextlib.redirect_stdout(io.StringIO()):
            database._ensure_policies_on_owner(conn)
            sql_reader.forget_schema()
            dna_server.DATABASE_URL = _app_url()
            dna_server.prepare_sql_readers()
        conn.commit()

        cat = rls_catalog.read_catalog(cur)
        L = dna_server.reader_lists()
        expected, granted = rls_catalog.expected_policies(
            cat,
            owned=L["owned"],
            parent_owned=L["parent_owned"],
            shared=L["shared"],
            carried=L["carried"],
            gated=L["gated"],
            pref_gated=L["pref_gated"],
        )
        rels = {n: {"kind": r["kind"], "has_user_id": r["has_user_id"]} for n, r in cat["relations"].items()}
        app_wanted = app_rls.desired_from_lists(rels, L)
        superuser = parse_dsn(URL).get("user", "postgres")
        problems = rls_catalog.catalog_problems(
            cat,
            expected=expected,
            granted=granted,
            parent_owned=dna_server._SQL_PARENT_OWNED,
            privileged_ok={superuser},
            app_role=APP_ROLE,
            app=app_wanted,
        )
        check("rls_catalog clean after m268 + app_rls upkeep", not problems, problems)

        # 4. Prove hh_app RLS: fail-closed with no hh.user_id, and isolates Alice vs Bob
        app_rls.ensure_runtime_logins(conn)
        app_conn = psycopg2.connect(app_rls.role_dsn(_app_url(), "hh_app"))
        app_cur = app_conn.cursor()
        app_cur.execute("SELECT COUNT(*) FROM public.withings_segmental_measurements")
        check("hh_app with no hh.user_id fails closed (0 rows)", app_cur.fetchone()[0] == 0)
        app_conn.rollback()

        app_cur.execute("SELECT set_config('hh.user_id', %s, true)", (str(uid_a),))
        app_cur.execute("SELECT DISTINCT user_id FROM public.withings_segmental_measurements")
        seen_by_a = [r[0] for r in app_cur.fetchall()]
        app_conn.rollback()
        check("hh_app bound to Alice sees only Alice's segmental rows", seen_by_a == [uid_a], seen_by_a)

        app_cur.execute("SELECT set_config('hh.user_id', %s, true)", (str(uid_b),))
        app_cur.execute("SELECT DISTINCT user_id FROM public.withings_segmental_measurements")
        seen_by_b = [r[0] for r in app_cur.fetchall()]
        app_conn.rollback()
        app_conn.close()
        check("hh_app bound to Bob sees only Bob's segmental rows", seen_by_b == [uid_b], seen_by_b)

        # 5. Prove hh_reader_<A> (real non-owner login connection) isolates Alice from Bob
        role_a = sql_reader.ensure_role(conn, uid_a)
        reader_roles.append(role_a)
        conn.commit()
        with sql_reader.reader_connection(_app_url(), uid_a) as r_conn:
            r_cur = r_conn.cursor()
            r_cur.execute("SELECT DISTINCT user_id FROM public.withings_segmental_measurements")
            reader_seen = [r["user_id"] for r in r_cur.fetchall()]
        check("hh_reader_<A> sees only Alice's segmental rows", reader_seen == [uid_a], reader_seen)

        conn.close()
    finally:
        _drop_all(tuple(reader_roles))

    if failures:
        print(f"\n{len(failures)} failed: {failures}")
        return 1
    print("\nall passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
