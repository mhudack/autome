#!/usr/bin/env python3
"""Real Postgres upgrade + RLS isolation test for m272_body_comp_scans (HUD-577).

Verifies:
  1. Fresh database upgrades cleanly through `database._run_migrations(conn)` to
     `m272`, creating `body_comp_scans`, and re-running `m272.migrate(wrapper)` is
     idempotent.
  2. `body_comp_scans` CRUD (create, list, update, delete) works cleanly on real
     Postgres with `RETURNING`, `segmental_json`, and CHECK constraints.
  3. `app_rls` + `sql_reader` upkeep leaves `rls_catalog.catalog_problems` at 0.
  4. Under `hh_app` (unbound fails closed with 0 rows; bound to A or B sees only
     that user's rows) and `hh_reader_<A>`, user A sees ONLY user A's scans.

`M272_TEST_DATABASE_URL` names a superuser login on a local throwaway cluster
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

URL = os.environ.get("M272_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs M272_TEST_DATABASE_URL; run in CI or scripts/pg-suite.sh")
        sys.exit(0)
    print("FAIL: M272_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres.")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_m272_scans_test"
APP_ROLE = "hh_m272_app"
APP_PASSWORD = "hh-m272-app-pw"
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
        sys.exit("FAIL: M272_TEST_DATABASE_URL must be a local throwaway cluster.")


def _drop_all(extra_roles: tuple[str, ...] = ()) -> None:
    c = _admin()
    cur = c.cursor()
    cur.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    for role in (*extra_roles, GROUP, "hh_app", "hh_auth", "hh_ops", APP_ROLE):
        cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
        if cur.fetchone():
            cur.execute(f"DROP ROLE {role}")
    c.close()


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

        os.environ["DATABASE_URL"] = _app_url()
        os.environ.setdefault("JWT_SECRET_KEY", "m272-scans-test-secret-key-0123456789abcdef")
        os.environ.pop("FLY_APP_NAME", None)
        from backend import database  # noqa: E402
        from backend.migrations import m272_body_comp_scans as m272  # noqa: E402
        from backend.services import app_rls, body_comp_scans as svc, rls_catalog, sql_reader  # noqa: E402
        from mcp_server import dna_server  # noqa: E402

        with contextlib.redirect_stdout(io.StringIO()):
            database._get_pool()
        database.close_pools()

        conn = psycopg2.connect(_app_url())
        conn.autocommit = False
        wrapper = database.ConnectionWrapper(conn)

        with contextlib.redirect_stdout(io.StringIO()):
            m272.migrate(wrapper)  # idempotent re-run
        conn.commit()

        cur = conn.cursor()
        cur.execute("SELECT MAX(version) FROM schema_migrations")
        max_v = cur.fetchone()[0]
        check("migrations reached >= 272 and m272 re-run is idempotent", max_v >= 272, max_v)

        cur.execute("INSERT INTO users (email, name, kind) VALUES ('alice@example.test', 'Alice', 'person') RETURNING id")
        uid_a = cur.fetchone()[0]
        cur.execute("INSERT INTO users (email, name, kind) VALUES ('bob@example.test', 'Bob', 'person') RETURNING id")
        uid_b = cur.fetchone()[0]
        conn.commit()

        scan_a = svc.create_scan(
            wrapper,
            uid_a,
            svc.clean_scan_payload({
                "scan_type": "inbody",
                "scan_date": "2026-12-15",
                "device_model": "InBody 570",
                "weight_kg": 81.4,
                "body_fat_pct": 14.6,
                "skeletal_muscle_mass_kg": 40.1,
                "segmental": {"trunk": {"lean_kg": 29.8, "lean_pct_ideal": 108.0}},
            }),
        )
        scan_b = svc.create_scan(
            wrapper,
            uid_b,
            svc.clean_scan_payload({
                "scan_type": "dexa",
                "scan_date": "2026-12-16",
                "device_model": "GE Lunar iDXA",
                "weight_kg": 64.0,
                "body_fat_pct": 21.4,
                "bmd_t_score": 1.2,
            }),
        )
        check("Postgres create_scan succeeds for InBody and DEXA",
              scan_a["scan_type"] == "inbody" and scan_b["scan_type"] == "dexa",
              (scan_a, scan_b))
        check("Postgres list_scans scopes per user",
              len(svc.list_scans(wrapper, uid_a)) == 1 and len(svc.list_scans(wrapper, uid_b)) == 1)

        # Exercise update_scan, CHECK constraints, and delete_scan on real Postgres
        updated_a = svc.update_scan(
            wrapper,
            uid_a,
            scan_a["id"],
            svc.clean_scan_payload({
                "scan_type": "inbody",
                "scan_date": "2026-12-15",
                "device_model": "InBody 570",
                "weight_kg": 81.4,
                "body_fat_pct": 14.3,
                "notes": "Updated on PG",
            }),
        )
        check("Postgres update_scan persists changes",
              updated_a is not None and updated_a["body_fat_pct"] == 14.3 and updated_a["notes"] == "Updated on PG",
              updated_a)

        check_failed = False
        try:
            cur.execute("SAVEPOINT bad_check")
            cur.execute(
                "INSERT INTO body_comp_scans (user_id, scan_type, scan_date) VALUES (%s, 'mri', '2026-12-15')",
                (uid_a,),
            )
        except psycopg2.Error:
            check_failed = True
            cur.execute("ROLLBACK TO SAVEPOINT bad_check")
        check("Postgres CHECK rejects invalid scan_type", check_failed)

        temp_scan = svc.create_scan(
            wrapper,
            uid_a,
            svc.clean_scan_payload({"scan_type": "dexa", "scan_date": "2026-12-17", "body_fat_pct": 15.0}),
        )
        deleted_ok, _ = svc.delete_scan(wrapper, uid_a, temp_scan["id"])
        check("Postgres delete_scan removes temporary scan",
              deleted_ok and len(svc.list_scans(wrapper, uid_a)) == 1)

        # RENPHO CSV and HealthKit share the scale charts (HUD-578).
        from backend.services import renpho
        rows = renpho.parse_export(b"Date,Time,Weight(kg),Body Fat(%),Body Water(%)\n2025-03-01,07:10,75,20,60")
        check("CSV first insert", renpho.save_readings(wrapper, uid_a, rows) == 1)
        check("CSV repeat ignored", renpho.save_readings(wrapper, uid_a, rows) == 0)
        check("another user can import the same timestamp", renpho.save_readings(wrapper, uid_b, rows) == 1)
        for day, bundle in [(1, "com.renpho.health"), (2, "com.qnniu.renpho"), (3, "unrelated"),
                            (4, "com.renpho.health"), (5, None)]:
            when = f"2025-03-0{day + 1}T01:00:00Z"
            cur.execute("""INSERT INTO apple_health_samples
              (user_id, hk_uuid, metric, start_at, end_at, day, value, unit, source_bundle_id, source_name, timezone)
              VALUES (%s, %s, 'body_mass', %s, %s, %s, 76, 'kg', %s, 'RENPHO Health', 'America/New_York')""",
                        (uid_a, str(day), when, when, f"2025-03-0{day}", bundle))
        conn.commit()
        data = wrapper.execute(f"SELECT * FROM {renpho.SCALE_READINGS} "
                               "WHERE user_id = ? ORDER BY date", (uid_a,)).fetchall()
        check("CSV beats mirror, HealthKit fills next day, other apps excluded",
              [(r["weight"], r["source"]) for r in data] ==
              [(75, "renpho")] + [(76, "renpho_apple_health")] * 3, data)
        check("both bundles and missing bundle fallback use the local day",
              [r["date"] for r in data] == ["2025-03-01", "2025-03-02", "2025-03-04", "2025-03-05"]
              and data[-1]["timestamp"] == "2025-03-05T20:00:00")
        check("composition values survive import",
              tuple(data[0][k] for k in ("fat_ratio", "fat_mass", "fat_free_mass", "hydration")) == (20, 15, 60, 45))
        from backend.routers.food_reports import _katch_mcardle_bmr
        from backend.services.body_trend import body_composition_trend
        check("food report lean mass input", _katch_mcardle_bmr(body_composition_trend(data[:1])["lean_mass_kg"]) == 1666)

        from datetime import date
        from types import SimpleNamespace
        from unittest.mock import patch
        from backend.routers import withings
        user = SimpleNamespace(user_id=uid_a)
        with patch.object(withings, "get_db_context", lambda: contextlib.nullcontext(wrapper)), \
             patch.object(withings, "today_for", return_value=date(2025, 3, 6)):
            summary = withings.get_withings_summary(user)
            check("REST summary includes RENPHO", summary["total_measurements"] == 4 and
                  summary["latest_source"] == "renpho_apple_health" and summary["latest_weight"] == 76)
            check("REST weight trend includes all four days", withings.get_weight_trend(7, user)["total"] == 4)
            check("one scale brand", not summary["mixed_scales"])
            cur.execute("""INSERT INTO withings_measurements (user_id, grpid, date, timestamp, weight)
                           VALUES (%s, 123, '2025-02-28', '2025-02-28T07:00:00', 75)""", (uid_a,))
            check("mixed scale brands", withings.get_withings_summary(user)["mixed_scales"])
            conn.rollback()
            check("REST latest source", withings.get_latest_measurement(user)["source"] == "renpho_apple_health")

        from backend.services import renpho_cloud as cloud
        from backend.routers import renpho as api
        grant = {"user_id": "1234", "token": "synthetic-session"}
        new_row = renpho.parse_export(b"Date,Weight(kg)\n2025-03-07,78")
        with patch.object(cloud, "get_db_context", lambda: contextlib.nullcontext(wrapper)), \
             patch.object(api, "get_db_context", lambda: contextlib.nullcontext(wrapper)), \
             patch.object(cloud, "fetch", return_value=(grant, rows + new_row)) as fetch:
            first = cloud.sync(uid_a, ("fake@example.org", "synthetic-password"))
            check("cloud skips CSV timestamp", first == {"added": 1, "count": 2})
            exact = renpho.parse_export(b"Time,Weight(kg)\n2025-03-01 07:10:23,75")
            check("minute-only CSV matches cloud seconds",
                  renpho.save_readings(wrapper, uid_a, exact, cloud=True) == 0)
            stored = cloud.account(wrapper, uid_a)
            check("no plaintext session", grant["token"] not in str(stored))
            check("repeat sync idempotent", cloud.sync(uid_a)["added"] == 0)
            check("sync uses session only", fetch.call_args.args[:2] == (None, grant))
            try:
                cloud.sync(uid_b, ("fake@example.org", "synthetic-password"))
                check("reject double connection", False)
            except cloud.CloudError:
                check("reject double connection", cloud.account(wrapper, uid_b) is None)
            check("status excludes secrets", set(api.status(user)) == {"connected", "synced_at"})
            def disconnect_during_fetch(*args):
                api.disconnect(user)
                return grant, new_row
            fetch.side_effect = disconnect_during_fetch
            try:
                cloud.sync(uid_a)
                check("disconnect wins", False)
            except cloud.CloudError:
                check("disconnect wins", not api.status(user)["connected"])
            check("disconnect keeps readings", wrapper.execute(
                f"SELECT source FROM {renpho.SCALE_READINGS} WHERE user_id = ? AND date = '2025-03-07'",
                (uid_a,)).fetchone()["source"] == "renpho_cloud")
            fetch.side_effect = None
            cloud.sync(uid_a, ("fake@example.org", "synthetic-password"))

            cur.execute("INSERT INTO users (email, name, kind) VALUES ('gone@example.test', 'Gone', 'person') RETURNING id")
            gone = cur.fetchone()[0]
            conn.commit()
            def delete_during_fetch(*args):
                cur.execute("DELETE FROM users WHERE id = %s", (gone,))
                conn.commit()
                return {"user_id": "5678", "token": "fake"}, new_row
            fetch.side_effect = delete_during_fetch
            try:
                cloud.sync(gone, ("gone@example.test", "synthetic-password"))
                check("deletion wins during connect", False)
            except cloud.CloudError:
                check("deletion wins during connect", not cloud.account(wrapper, gone)
                      and not wrapper.execute("SELECT id FROM renpho_measurements WHERE user_id = ?", (gone,)).fetchone())

        # Upkeep + catalog clean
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
        check("rls_catalog clean after m272 + app_rls upkeep", not problems, problems)

        # hh_app RLS isolation
        app_rls.ensure_runtime_logins(conn)
        app_conn = psycopg2.connect(app_rls.role_dsn(_app_url(), "hh_app"))
        app_cur = app_conn.cursor()
        app_cur.execute("SELECT COUNT(*) FROM public.body_comp_scans")
        check("hh_app unbound fails closed (0 rows)", app_cur.fetchone()[0] == 0)
        app_conn.rollback()

        app_cur.execute("SELECT set_config('hh.user_id', %s, true)", (str(uid_a),))
        app_cur.execute("SELECT DISTINCT user_id FROM public.body_comp_scans")
        seen_a = [r[0] for r in app_cur.fetchall()]
        app_cur.execute(f"SELECT DISTINCT user_id FROM {renpho.SCALE_READINGS}")
        check("combined scale readings enforce app RLS", app_cur.fetchall() == [(uid_a,)])
        app_conn.rollback()
        check("hh_app bound to Alice sees only Alice", seen_a == [uid_a], seen_a)

        app_cur.execute("SELECT set_config('hh.user_id', %s, true)", (str(uid_b),))
        app_cur.execute("SELECT DISTINCT user_id FROM public.body_comp_scans")
        seen_b = [r[0] for r in app_cur.fetchall()]
        app_cur.execute("SELECT user_id FROM renpho_accounts")
        check("other user's connection unavailable", not app_cur.fetchall())
        app_conn.rollback()
        app_conn.close()
        check("hh_app bound to Bob sees only Bob", seen_b == [uid_b], seen_b)

        # hh_reader_<A> isolation
        role_a = sql_reader.ensure_role(conn, uid_a)
        reader_roles.append(role_a)
        conn.commit()
        with sql_reader.reader_connection(_app_url(), uid_a) as r_conn:
            r_cur = r_conn.cursor()
            r_cur.execute("SELECT DISTINCT user_id FROM public.body_comp_scans")
            reader_seen = [r["user_id"] for r in r_cur.fetchall()]
            r_cur.execute("SELECT DISTINCT user_id FROM public.renpho_measurements")
            check("RENPHO SQL reader isolation", [r["user_id"] for r in r_cur.fetchall()] == [uid_a])
        check("hh_reader_<A> sees only Alice's scans", reader_seen == [uid_a], reader_seen)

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
