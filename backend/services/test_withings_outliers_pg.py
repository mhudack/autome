#!/usr/bin/env python3
"""Real Postgres upgrade, backfill, reconciliation, and RLS test for m271 (HUD-573).

Verifies:
  1. Pre-m271 database with an adult baseline + out-of-range child outlier +
     in-range household guest outlier upgrades cleanly via `database._run_migrations(conn)`,
     recording version 271, creating `idx_withings_meas_user_outlier`, and flagging
     both outliers with non-empty `outlier_reason` while leaving valid rows unflagged.
  2. Re-running `m271.migrate(wrapper)` is idempotent.
  3. `life_insights._gather_trends` excludes flagged outliers from monthly weight averages.
  4. `app_rls` + `sql_reader` upkeep leaves `rls_catalog.catalog_problems` at 0.
  5. Under `hh_app` with active RLS (`hh.user_id` bound to user A), `_reconcile_window_deletions`
     and `refresh_withings_outliers` delete removed `grpid`s from both whole-body and
     segmental tables and flag new outliers without seeing or touching user B's rows.

`M271_TEST_DATABASE_URL` names a superuser login on a local throwaway cluster
(scripts/pg-suite.sh provides one). Unset under ./scripts/test.sh
(FULLDNA_TEST_SUITE=1) it reports and exits 0; unset anywhere else it fails.
"""

from __future__ import annotations

import contextlib
import io
import os
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

URL = os.environ.get("M271_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs M271_TEST_DATABASE_URL; run in CI or scripts/pg-suite.sh")
        sys.exit(0)
    print("FAIL: M271_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres.")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_m271_outliers_test"
APP_ROLE = "hh_m271_app"
APP_PASSWORD = "hh-m271-app-pw"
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
        sys.exit("FAIL: M271_TEST_DATABASE_URL must be a local throwaway cluster.")


def _drop_all(extra_roles: tuple[str, ...] = ()) -> None:
    c = _admin()
    cur = c.cursor()
    cur.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    for role in (*extra_roles, GROUP, "hh_app", "hh_auth", "hh_ops", APP_ROLE):
        cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
        if cur.fetchone():
            cur.execute(f"DROP ROLE {role}")
    c.close()


def _meas_grp(grpid: int, day_iso: str, weight_kg: float, hour: int = 7) -> dict:
    ts = int(datetime.fromisoformat(f"{day_iso}T{hour:02d}:00:00").timestamp())
    return {
        "grpid": grpid,
        "date": ts,
        "model": "Body Scan",
        "measures": [
            {"type": 1, "value": int(round(weight_kg * 1000)), "unit": -3},
            {"type": 175, "value": 3400, "unit": -2, "position": 12},
            {"type": 174, "value": 900, "unit": -2, "position": 12},
            {"type": 173, "value": 3600, "unit": -2, "position": 12},
        ],
    }


def _run() -> int:
    _refuse_unless_throwaway()
    _drop_all()
    c = _admin()
    cur = c.cursor()
    cur.execute(f"CREATE ROLE {APP_ROLE} LOGIN CREATEROLE PASSWORD %s", (APP_PASSWORD,))
    cur.execute(f"CREATE DATABASE {TEST_DB} OWNER {APP_ROLE}")
    c.close()

    try:
        os.environ["DATABASE_URL"] = _app_url()
        os.environ.setdefault("JWT_SECRET_KEY", "m271-upgrade-test-secret-key-0123456789abcdef")

        from backend import database  # noqa: E402
        from backend.migrations import m271_withings_weight_outliers as m271  # noqa: E402
        from backend.services import app_rls, life_insights, rls_catalog, sql_reader, withings_outliers  # noqa: E402
        from mcp_server import dna_server  # noqa: E402
        from pipeline import withings_client as wc  # noqa: E402

        with contextlib.redirect_stdout(io.StringIO()):
            database._get_pool()
        database.close_pools()

        app_conn = psycopg2.connect(_app_url())
        cur = app_conn.cursor()

        # Simulate pre-m271 state: drop m271 record, index, and columns, seed realistic rows
        cur.execute("DELETE FROM schema_migrations WHERE version = 271")
        cur.execute("DROP INDEX IF EXISTS idx_withings_meas_user_outlier")
        cur.execute("ALTER TABLE withings_measurements DROP COLUMN IF EXISTS is_outlier")
        cur.execute("ALTER TABLE withings_measurements DROP COLUMN IF EXISTS outlier_reason")
        cur.execute("INSERT INTO users (email, name, kind) VALUES ('a@example.test', 'A', 'person') RETURNING id")
        uid_a = cur.fetchone()[0]
        cur.execute("INSERT INTO users (email, name, kind) VALUES ('b@example.test', 'B', 'person') RETURNING id")
        uid_b = cur.fetchone()[0]

        for grpid, d, ts, w in (
            (1001, "2026-12-10", "2026-12-10T07:00:00", 95.2),
            (1002, "2026-12-12", "2026-12-12T07:00:00", 95.8),
            (1003, "2026-12-14", "2026-12-14T06:30:00", 95.0),
            (1004, "2026-12-14", "2026-12-14T10:05:00", 14.6),  # out-of-range child outlier
            (1005, "2026-12-15", "2026-12-15T07:15:00", 94.5),
            (1006, "2026-12-15", "2026-12-15T09:00:00", 60.0),  # in-range guest outlier
        ):
            cur.execute(
                "INSERT INTO withings_measurements (user_id, grpid, date, timestamp, weight) "
                "VALUES (%s, %s, %s, %s, %s)",
                (uid_a, grpid, d, ts, w),
            )
        cur.execute(
            "INSERT INTO withings_measurements (user_id, grpid, date, timestamp, weight) "
            "VALUES (%s, 2001, '2026-12-14', '2026-12-14T07:00:00', 70.0)",
            (uid_b,),
        )
        app_conn.commit()

        # 1. Run migrations (applies m271)
        with contextlib.redirect_stdout(io.StringIO()):
            database._run_migrations(app_conn)

        cur.execute("SELECT 1 FROM schema_migrations WHERE version = 271")
        check("m271 recorded in schema_migrations", cur.fetchone() is not None)

        cur.execute(
            "SELECT 1 FROM pg_indexes WHERE schemaname = 'public' "
            "AND tablename = 'withings_measurements' AND indexname = 'idx_withings_meas_user_outlier'"
        )
        check("idx_withings_meas_user_outlier created", cur.fetchone() is not None)

        cur.execute(
            "SELECT grpid, is_outlier, outlier_reason FROM withings_measurements "
            "WHERE user_id = %s ORDER BY grpid",
            (uid_a,),
        )
        rows_a = cur.fetchall()
        check(
            "m271 backfill flagged 14.6 kg (out_of_range) and 60.0 kg (baseline outlier) with reasons",
            [(r[0], r[1]) for r in rows_a]
            == [(1001, False), (1002, False), (1003, False), (1004, True), (1005, False), (1006, True)]
            and all(r[2] is None for r in rows_a if not r[1])
            and "weight_out_of_range" in (rows_a[3][2] or "")
            and "weight_outlier" in (rows_a[5][2] or ""),
            rows_a,
        )

        # 2. Idempotent re-run of m271
        wrapper = database.ConnectionWrapper(app_conn)
        with contextlib.redirect_stdout(io.StringIO()):
            m271.migrate(wrapper)
        cur.execute("SELECT COUNT(*) FROM withings_measurements WHERE user_id = %s AND is_outlier IS TRUE", (uid_a,))
        check("m271 re-run is idempotent", cur.fetchone()[0] == 2)

        # 3. Verify life_insights._gather_trends averages only valid readings (~95.13 kg across 4 readings)
        trends = life_insights._gather_trends(wrapper, uid_a)
        dec_row = next((m for m in trends.get("body_by_month", []) if m["month"] == "2026-12"), None)
        check("life_insights monthly body avg excludes both outliers (~95.13 kg across 4 readings)",
              dec_row is not None and dec_row["readings"] == 4 and 94.8 <= dec_row["weight_kg"] <= 95.5,
              dec_row)

        # 4. Run app_rls + sql_reader upkeep and verify rls_catalog reports 0 problems
        with contextlib.redirect_stdout(io.StringIO()):
            database._ensure_policies_on_owner(app_conn)
            sql_reader.forget_schema()
            dna_server.DATABASE_URL = _app_url()
            dna_server.prepare_sql_readers()
        app_conn.commit()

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
        check("rls_catalog clean after m271 + app_rls upkeep", not problems, problems)

        # 5. Execute batch upsert + deletion reconciliation + outlier refresh as `hh_app` under active RLS
        app_rls.ensure_runtime_logins(app_conn)
        app_conn.commit()

        rls_conn = psycopg2.connect(app_rls.role_dsn(_app_url(), "hh_app"))
        rls_wrapper = database.ConnectionWrapper(rls_conn)
        rls_wrapper.execute("SELECT set_config('hh.user_id', %s, true)", (str(uid_a),))

        items_before = [
            _meas_grp(1003, "2026-12-14", 95.0, hour=6),
            _meas_grp(1004, "2026-12-14", 14.6, hour=10),
            _meas_grp(1005, "2026-12-15", 94.5, hour=7),
        ]
        wc._batch_upsert_withings(rls_wrapper, "measurements", items_before, uid_a)
        rls_conn.commit()

        # Simulate Withings deleting 1004 & 1006, and adding a new undeleted guest 1007 (58 kg)
        rls_wrapper.execute("SELECT set_config('hh.user_id', %s, true)", (str(uid_a),))
        items_after = [
            _meas_grp(1003, "2026-12-14", 95.0, hour=6),
            _meas_grp(1005, "2026-12-15", 94.5, hour=7),
            _meas_grp(1007, "2026-12-16", 58.0, hour=9),
        ]
        wc._batch_upsert_withings(rls_wrapper, "measurements", items_after, uid_a)
        deleted = wc._reconcile_window_deletions(
            rls_wrapper, "measurements", items_after, uid_a, "2026-12-13", "2026-12-16"
        )
        ref_stats = withings_outliers.refresh_withings_outliers(rls_wrapper, uid_a)
        rls_conn.commit()
        rls_conn.close()

        cur.execute(
            "SELECT grpid, is_outlier FROM withings_measurements WHERE user_id = %s ORDER BY grpid",
            (uid_a,),
        )
        meas_after = cur.fetchall()
        cur.execute(
            "SELECT DISTINCT grpid FROM withings_segmental_measurements WHERE user_id = %s ORDER BY grpid",
            (uid_a,),
        )
        seg_after = [r[0] for r in cur.fetchall()]
        cur.execute("SELECT grpid FROM withings_measurements WHERE user_id = %s", (uid_b,))
        u_b_after = [r[0] for r in cur.fetchall()]
        check(
            "hh_app under RLS reconciled deleted grpids 1004/1006, flagged new outlier 1007, preserved user B",
            deleted >= 3
            and ref_stats["flagged"] == 1
            and meas_after == [(1001, False), (1002, False), (1003, False), (1005, False), (1007, True)]
            and seg_after == [1003, 1005, 1007]
            and u_b_after == [2001],
            (deleted, ref_stats, meas_after, seg_after, u_b_after),
        )

        app_conn.close()
    finally:
        _drop_all()

    print()
    if failures:
        print(f"\033[31m{len(failures)} failed\033[0m: {', '.join(failures)}")
        return 1
    print("\033[32mall passed\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
