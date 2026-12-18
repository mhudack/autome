#!/usr/bin/env python3
"""Real Postgres migration, RLS isolation, and unified workout matching test for Peloton (HUD-572).

Verifies:
  1. Fresh database bootstraps cleanly through m270_peloton_integration and
     re-running m270.migrate is idempotent.
  2. `app_rls` + `sql_reader` upkeep leaves `rls_catalog.catalog_problems` at 0.
  3. Two users (A and B) with `peloton_workouts` and `peloton_sync_state` are
     strictly isolated under `hh_app` and `hh_reader_<A>` (zero cross-tenant rows).
  4. `sweep.peloton` under `hh_ops` sees only `oauth_tokens (user_id, service)`
     rows where `service = 'peloton'`.
  5. End-to-end `/api/workouts/list`, `/api/workouts/home`, `/api/workouts/detail/peloton/{id}`,
     and `DELETE /api/peloton/auth/disconnect` merge Peloton + Apple Health + Oura
     into one unified session with zero duplicates and clean disconnect cleanup.

`M270_TEST_DATABASE_URL` names a superuser login on a local throwaway cluster
(scripts/pg-suite.sh provides one). Unset under ./scripts/test.sh
(FULLDNA_TEST_SUITE=1) it reports and exits 0; unset anywhere else it fails.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

URL = os.environ.get("M270_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs M270_TEST_DATABASE_URL; run in CI or scripts/pg-suite.sh")
        sys.exit(0)
    print("FAIL: M270_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres.")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_m270_peloton_test"
APP_ROLE = "hh_m270_app"
APP_PASSWORD = "hh-m270-app-pw"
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
        sys.exit("FAIL: M270_TEST_DATABASE_URL must be a local throwaway cluster.")


def _run() -> int:
    _refuse_unless_throwaway()

    adm = _admin()
    try:
        cur = adm.cursor()
        cur.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
        for role in (GROUP, "hh_app", "hh_auth", "hh_ops", APP_ROLE):
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
            if cur.fetchone():
                cur.execute(f"DROP ROLE {role}")
        cur.execute(f"CREATE ROLE {APP_ROLE} LOGIN PASSWORD %s CREATEROLE", (APP_PASSWORD,))
        cur.execute(f"CREATE DATABASE {TEST_DB} OWNER {APP_ROLE}")
    finally:
        adm.close()

    os.environ["DATABASE_URL"] = _app_url()
    os.environ.setdefault("JWT_SECRET_KEY", "m270-peloton-test-secret-key-0123456789abcdef")

    from backend import database as DB  # noqa: E402
    from backend.migrations import m270_peloton_integration as M270  # noqa: E402
    from backend.services import app_rls, db_context, rls_catalog, sql_reader, workout_home  # noqa: E402
    from backend.routers import workouts as workouts_router  # noqa: E402
    from backend.routers import peloton as peloton_router  # noqa: E402
    from backend.auth.dependencies import User  # noqa: E402
    sys.path.insert(0, str(ROOT / "mcp_server"))
    import dna_server  # noqa: E402

    # 1. Bootstrap full schema (get_db_context runs all migrations automatically including m270)
    with db_context.maintenance(), DB.get_db_context() as conn:
        ver = conn.execute("SELECT MAX(version) AS v FROM schema_migrations").fetchone()["v"]
        check("bootstrap reaches >= m270", ver >= 270, ver)
        # Re-run idempotently
        M270.migrate(conn)
        check("m270 re-run is idempotent", True)

        # Create two test users
        conn.execute("INSERT INTO users (email, name) VALUES ('peloton-a@example.com', 'User A') ON CONFLICT DO NOTHING")
        conn.execute("INSERT INTO users (email, name) VALUES ('peloton-b@example.com', 'User B') ON CONFLICT DO NOTHING")
        uid_a = conn.execute("SELECT id FROM users WHERE email = 'peloton-a@example.com'").fetchone()["id"]
        uid_b = conn.execute("SELECT id FROM users WHERE email = 'peloton-b@example.com'").fetchone()["id"]

        # Seed Peloton + Apple Health + Oura for User A (same ride at 08:00Z on 2026-12-10)
        graph_json = json.dumps({
            "seconds": [0, 60, 120, 180, 240, 300],
            "output": [140, 170, 185, 190, 180, 160],
            "cadence": [80, 85, 88, 86, 84, 82],
            "resistance": [40, 42, 44, 44, 43, 41],
            "heart_rate": [115, 125, 130, 128, 124, 120],
        })
        conn.execute(
            """
            INSERT INTO peloton_workouts (
                user_id, peloton_workout_id, day, start_time, end_time, timezone,
                duration_seconds, fitness_discipline, activity_type, title,
                instructor_name, status, is_total_work_personal_record,
                total_work_kj, avg_output_watts, max_output_watts,
                avg_cadence, avg_resistance, distance_meters, calories,
                leaderboard_rank, total_leaderboard_users, performance_graph_json
            ) VALUES (
                %s, 'pel-a-1', '2026-12-10', '2026-12-10T08:00:00Z', '2026-12-10T08:30:00Z', 'Europe/London',
                1800, 'cycling', 'cycling', '30 min Power Zone Ride',
                'Matt Wilpers', 'COMPLETE', TRUE,
                315.0, 175.0, 310.0,
                84.0, 42.0, 15400.0, 385.0,
                512, 14000, %s
            )
            """,
            (uid_a, graph_json),
        )
        conn.execute(
            """
            INSERT INTO peloton_sync_state (user_id, data_type, peloton_user_id, peloton_username, history_complete)
            VALUES (%s, 'workouts', 'puid-a', 'rider_a', TRUE)
            """,
            (uid_a,),
        )
        conn.execute(
            """
            INSERT INTO oauth_tokens (user_id, service, access_token, refresh_token, token_type)
            VALUES (%s, 'peloton', 'tok-a', 'ref-a', 'Bearer')
            """,
            (uid_a,),
        )
        conn.execute(
            """
            INSERT INTO oauth_tokens (user_id, service, access_token, refresh_token, token_type)
            VALUES (%s, 'oura', 'oura-tok-a', 'oura-ref-a', 'Bearer')
            """,
            (uid_a,),
        )
        conn.execute(
            """
            INSERT INTO oauth_tokens (user_id, service, access_token, refresh_token, token_type)
            VALUES (%s, 'peloton', 'tok-b', 'ref-b', 'Bearer')
            """,
            (uid_b,),
        )
        # Matching HealthKit ride + Apple Watch HR samples
        hk_id = conn.execute(
            """
            INSERT INTO manual_workouts (
                user_id, name, start_time, end_time, timezone, duration_seconds,
                status, source, source_app, external_uid, activity_type,
                calories, average_heart_rate, max_heart_rate
            ) VALUES (
                %s, 'Cycling (Peloton)', '2026-12-10 08:00:10', '2026-12-10 08:30:05', 'Europe/London', 1795,
                'completed', 'healthkit', 'Peloton', 'hk-pel-a-1', 'cycling',
                380.0, 145.0, 170
            ) RETURNING id
            """,
            (uid_a,),
        ).fetchone()["id"]
        for sec, bpm in ((0, 118), (60, 132), (120, 144), (180, 148), (240, 146)):
            conn.execute(
                "INSERT INTO workout_hr_samples (user_id, workout_id, ts_utc, bpm) "
                "VALUES (%s, %s, TIMESTAMP '2026-12-10 08:00:10' + (%s || ' seconds')::interval, %s)",
                (uid_a, hk_id, sec, bpm),
            )
        # Matching Oura ride
        conn.execute(
            """
            INSERT INTO oura_workouts (
                id, user_id, day, activity, label, start_datetime, end_datetime,
                duration, calories, distance, intensity, average_heart_rate, max_heart_rate
            ) VALUES (
                'oura-a-1', %s, '2026-12-10', 'cycling', NULL,
                '2026-12-10T08:01:00+00:00', '2026-12-10T08:31:00+00:00',
                1800, 365.0, 15100.0, 'moderate', 143.0, 166
            )
            """,
            (uid_a,),
        )
        # Separate manual lift for User A
        conn.execute(
            """
            INSERT INTO manual_workouts (
                user_id, name, start_time, end_time, timezone, duration_seconds,
                status, source, activity_type
            ) VALUES (
                %s, 'Upper Body', '2026-12-10 17:00:00', '2026-12-10 17:45:00', 'Europe/London', 2700,
                'completed', 'manual', 'strength_training'
            )
            """,
            (uid_a,),
        )

        # Seed User B's Peloton ride
        conn.execute(
            """
            INSERT INTO peloton_workouts (
                user_id, peloton_workout_id, day, start_time, end_time, timezone,
                duration_seconds, fitness_discipline, activity_type, title, status
            ) VALUES (
                %s, 'pel-b-1', '2026-12-10', '2026-12-10T09:00:00Z', '2026-12-10T09:20:00Z', 'Europe/London',
                1200, 'running', 'running', '20 min Tempo Run', 'COMPLETE'
            )
            """,
            (uid_b,),
        )
        conn.execute(
            """
            INSERT INTO peloton_sync_state (user_id, data_type, peloton_user_id, peloton_username, history_complete)
            VALUES (%s, 'workouts', 'puid-b', 'rider_b', TRUE)
            """,
            (uid_b,),
        )
        conn.commit()

    # 2. Apply app_rls + sql_reader upkeep and verify rls_catalog clean
    import contextlib
    import io
    raw_adm = psycopg2.connect(_app_url())
    reader_roles: list[str] = []
    try:
        cur = raw_adm.cursor()

        with contextlib.redirect_stdout(io.StringIO()):
            DB._ensure_policies_on_owner(raw_adm)
            sql_reader.forget_schema()
            dna_server.DATABASE_URL = _app_url()
            dna_server.prepare_sql_readers()
        raw_adm.commit()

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
        check("rls_catalog clean after m270 + upkeep", not problems, problems)

        # Verify RLS isolation under hh_app (fail-closed + user A + user B)
        app_rls.ensure_runtime_logins(raw_adm)
        app_conn = psycopg2.connect(app_rls.role_dsn(_app_url(), "hh_app"))
        try:
            app_cur = app_conn.cursor()
            app_cur.execute("SELECT COUNT(*) FROM public.peloton_workouts")
            check("hh_app with no hh.user_id fails closed (0 rows)", app_cur.fetchone()[0] == 0)
            app_conn.rollback()

            app_cur.execute("SELECT set_config('hh.user_id', %s, true)", (str(uid_a),))
            app_cur.execute("SELECT peloton_workout_id FROM public.peloton_workouts")
            ids = [r[0] for r in app_cur.fetchall()]
            check("hh_app RLS isolates peloton_workouts to User A", ids == ["pel-a-1"], ids)
            app_cur.execute("SELECT peloton_user_id FROM public.peloton_sync_state")
            suids = [r[0] for r in app_cur.fetchall()]
            check("hh_app RLS isolates peloton_sync_state to User A", suids == ["puid-a"], suids)
            app_conn.rollback()

            app_cur.execute("SELECT set_config('hh.user_id', %s, true)", (str(uid_b),))
            app_cur.execute("SELECT peloton_workout_id FROM public.peloton_workouts")
            ids_b = [r[0] for r in app_cur.fetchall()]
            check("hh_app RLS isolates peloton_workouts to User B", ids_b == ["pel-b-1"], ids_b)
            app_conn.rollback()
        finally:
            app_conn.close()

        # Verify hh_reader_<uid_a> (real non-owner login connection) isolates User A
        role_a = sql_reader.ensure_role(raw_adm, uid_a)
        reader_roles.append(role_a)
        raw_adm.commit()
        with sql_reader.reader_connection(_app_url(), uid_a) as r_conn:
            r_cur = r_conn.cursor()
            r_cur.execute("SELECT DISTINCT user_id FROM public.peloton_workouts")
            uids = [r["user_id"] for r in r_cur.fetchall()]
        check("sql_reader RLS isolates peloton_workouts to User A", uids == [uid_a], uids)

        # Verify hh_ops / sweep.peloton sees ONLY oauth_tokens(user_id, service) WHERE service='peloton'
        ops_conn = psycopg2.connect(app_rls.role_dsn(_app_url(), "hh_ops"))
        try:
            ops_cur = ops_conn.cursor()
            ops_cur.execute("SELECT set_config('hh.ops_reason', 'sweep.peloton', true)")
            ops_cur.execute("SELECT user_id, service FROM public.oauth_tokens ORDER BY user_id")
            sweep_rows = ops_cur.fetchall()
            check("hh_ops sweep.peloton sees only service='peloton' rows",
                  sweep_rows == [(uid_a, "peloton"), (uid_b, "peloton")], sweep_rows)
            # access_token column must be denied to hh_ops
            denied = False
            try:
                ops_cur.execute("SELECT access_token FROM public.oauth_tokens")
            except psycopg2.errors.InsufficientPrivilege:
                denied = True
                ops_conn.rollback()
            check("hh_ops sweep.peloton denied access_token column", denied)
        finally:
            ops_conn.close()
    finally:
        raw_adm.close()

    # 3. Verify unified API matching, search preservation, Zone 2 fallback, secret redaction & disconnect
    from pydantic import ValidationError  # noqa: E402
    try:
        peloton_router.PelotonConnectRequest(method="password", username="u", password="x" * 300)
        check("PelotonConnectRequest rejects oversized password", False)
    except ValidationError as exc:
        err_text = str(exc)
        check("PelotonConnectRequest 422 hides secret password in error",
              ("x" * 20) not in err_text, err_text[:200])

    user_a = User(user_id=uid_a, email="peloton-a@example.com", name="User A", picture="")
    with db_context.as_user(uid_a):
        listed = workouts_router.get_workouts(limit=50, offset=0, source="all", q=None, since=None, user=user_a)
        check("/api/workouts/list merges 3 copies of ride into 1 + manual lift = 2 rows",
              len(listed) == 2, [(r["source"], r["id"], r["name"]) for r in listed])
        pel_row = next((r for r in listed if r["source"] == "peloton"), None)
        check("merged row has exact Peloton title, output, HR, matched_sources, and zone2_minutes=4",
              pel_row is not None
              and pel_row["name"] == "30 min Power Zone Ride · Matt Wilpers"
              and pel_row["matched_sources"] == ["peloton", "healthkit", "oura"]
              and pel_row["average_heart_rate"] == 145.0
              and pel_row["peloton"]["total_work_kj"] == 315.0
              and pel_row["zone2_minutes"] == 4,
              pel_row)

        # Search by instructor preserves matched_sources, HR, and zone2_minutes
        searched = workouts_router.get_workouts(limit=50, offset=0, source="all", q="Wilpers", since=None, user=user_a)
        check("/api/workouts/list?q=Wilpers preserves matched_sources and zone2_minutes",
              len(searched) == 1
              and searched[0]["matched_sources"] == ["peloton", "healthkit", "oura"]
              and searched[0]["zone2_minutes"] == 4,
              searched)

        detail = workouts_router.get_peloton_workout_detail("pel-a-1", user=user_a)
        check("/detail/peloton returns matched HealthKit + Oura + Peloton HR series",
              detail["matched_healthkit"] is not None
              and detail["matched_healthkit"]["hr_sample_count"] == 5
              and detail["matched_oura"] is not None
              and detail["matched_oura"]["id"] == "oura-a-1"
              and detail["heart_rate_series"] is not None
              and detail["heart_rate_series"]["source"] == "peloton"
              and detail["peloton"]["calories"] == 385.0
              and detail["performance_graph"] is not None,
              {k: v for k, v in detail.items() if k != "performance_graph"})

        with DB.get_db_context() as conn:
            home = workout_home.build_home(conn, uid_a, date(2026, 12, 10), "Europe/London")
            check("workout_home counts 2 sessions today (not 4) and peloton_connected=True",
                  len(home["today"]["sessions"]) == 2 and home["peloton_connected"] is True,
                  home["today"])

            # Peloton-only ride on 2026-12-11 tests Zone 2 daily fallback without HealthKit/Oura
            from backend.services import zone2 as Z2  # noqa: E402
            conn.execute(
                """
                INSERT INTO peloton_workouts (
                    user_id, peloton_workout_id, day, start_time, end_time, timezone,
                    duration_seconds, fitness_discipline, activity_type, title,
                    status, performance_graph_json
                ) VALUES (
                    %s, 'pel-a-z2only', '2026-12-11', '2026-12-11T08:00:00Z', '2026-12-11T08:05:00Z', 'Europe/London',
                    300, 'cycling', 'cycling', '5 min Z2 Test', 'COMPLETE', %s
                )
                """,
                (uid_a, graph_json),
            )
            conn.commit()
            z2_days = Z2.minutes_by_day(conn, uid_a, date(2026, 12, 10), date(2026, 12, 11), "Europe/London", Z2.DEFAULT_ZONE2)
            check("zone2.minutes_by_day includes Peloton-only day (5 min) without double-counting covered day (4 min)",
                  z2_days.get("2026-12-10") == 4 and z2_days.get("2026-12-11") == 5, z2_days)

            # MCP Peloton exposure on real Postgres + RLS (HUD-574)
            sys.path.insert(0, os.path.join(ROOT, "mcp_server"))
            import dna_server as D  # noqa: E402
            from backend.mcp_tools import TOOLS as MCP_TOOLS  # noqa: E402

            saved_mcp = (D.DATABASE_URL, D._local_today)
            D.DATABASE_URL = _app_url()
            D._local_today = lambda: date(2026, 12, 15)
            try:
                D.set_caller_email("peloton-a@test.local", uid_a)
                mcp_all = json.loads(MCP_TOOLS["get_workouts"](days=30, source="all"))
                mcp_ids = [(w["source"], w["id"]) for w in mcp_all["workouts"]]
                check("MCP get_workouts(source='all') on PG collapses matched ride into unified peloton row",
                      ("peloton", "pel-a-1") in mcp_ids
                      and ("peloton", "pel-a-z2only") in mcp_ids
                      and ("oura", "oura-a-1") not in mcp_ids
                      and mcp_all["summary"]["peloton_workouts"] == 2,
                      mcp_ids)

                mcp_full = json.loads(MCP_TOOLS["get_workouts"](days=30, source="peloton", detail="full"))
                mcp_r1 = next(w for w in mcp_full["workouts"] if w["id"] == "pel-a-1")
                check("MCP get_workouts(source='peloton', detail='full') on PG returns graph, zone2 & sync",
                      isinstance(mcp_r1.get("performance_graph"), dict)
                      and mcp_r1.get("zone2_minutes") == 4
                      and mcp_r1.get("matched_sources") == ["peloton", "healthkit", "oura"]
                      and mcp_full["sync"]["connected"] is True,
                      (mcp_r1.get("zone2_minutes"), mcp_r1.get("matched_sources"), mcp_full.get("sync")))

                mcp_sum = json.loads(MCP_TOOLS["get_workouts"](detail="summary"))
                check("MCP get_workout_summary on PG exposes Peloton totals, PRs & disciplines",
                      mcp_sum["peloton"]["workout_count"] == 2
                      and mcp_sum["peloton"]["pr_count"] == 1
                      and mcp_sum["peloton"]["total_output_kj"] == 315.0,
                      mcp_sum["peloton"])

                mcp_det = json.loads(MCP_TOOLS["get_workouts"](source="peloton", workout_id="pel-a-1"))
                check("MCP get_workout_detail('peloton') on PG returns graph, HR series, HK & Oura matches",
                      mcp_det["source"] == "peloton"
                      and mcp_det["matched_healthkit"]["hr_sample_count"] == 5
                      and mcp_det["matched_oura"]["id"] == "oura-a-1"
                      and mcp_det["heart_rate_series"]["source"] == "peloton"
                      and mcp_det["workout"]["zone2_minutes"] == 4,
                      {k: v for k, v in mcp_det.items() if k != "performance_graph"})

                hk_id_a = mcp_det["matched_healthkit"]["id"]
                mcp_hk_det = json.loads(MCP_TOOLS["get_workouts"](source="healthkit", workout_id=str(hk_id_a)))
                check("MCP get_workout_detail('healthkit') on PG includes matched_peloton & hr_sample_count",
                      mcp_hk_det["source"] == "healthkit"
                      and mcp_hk_det["workout"]["hr_sample_count"] == 5
                      and mcp_hk_det.get("matched_peloton", {}).get("peloton_workout_id") == "pel-a-1",
                      mcp_hk_det)

                mcp_o_det = json.loads(MCP_TOOLS["get_workouts"](source="oura", workout_id="oura-a-1"))
                check("MCP get_workout_detail('oura') on PG includes matched_peloton",
                      mcp_o_det.get("matched_peloton", {}).get("peloton_workout_id") == "pel-a-1",
                      mcp_o_det)

                mcp_ex = json.loads(MCP_TOOLS["get_exercises"](exercise_name="cycling"))
                check("MCP get_exercises('cycling') on PG includes Peloton stats & history",
                      "peloton" in mcp_ex["sources_found"]
                      and mcp_ex["statistics"]["peloton"]["workouts"] == 2,
                      mcp_ex["statistics"])

                day_payload = D._day_health_payload(conn, "2026-12-10")
                check("MCP _day_health_payload on PG includes peloton workout and deduplicated count=2 (not 4)",
                      len(day_payload["workouts"]["peloton"]) == 1
                      and day_payload["workouts"]["peloton"][0]["peloton_workout_id"] == "pel-a-1"
                      and day_payload["workouts"]["peloton"][0]["matched_sources"] == ["peloton", "healthkit", "oura"]
                      and day_payload["workouts"]["count"] == 2,
                      day_payload["workouts"])

                p_sync = D._peloton_sync_summary(conn)
                check("MCP _peloton_sync_summary on PG returns non-secret sync metadata",
                      p_sync is not None and p_sync["connected"] is True and "token" not in json.dumps(p_sync).lower(),
                      p_sync)
            finally:
                D.DATABASE_URL, D._local_today = saved_mcp

    # Cross-tenant MCP isolation under real Postgres RLS while User A's data is live
    with db_context.as_user(uid_b):
        saved_mcp_b = (D.DATABASE_URL, D._local_today)
        D.DATABASE_URL = _app_url()
        D._local_today = lambda: date(2026, 12, 15)
        try:
            D.set_caller_email("peloton-b@test.local", uid_b)
            b_list = json.loads(MCP_TOOLS["get_workouts"](days=30, source="peloton"))
            b_cross = json.loads(MCP_TOOLS["get_workouts"](source="peloton", workout_id="pel-a-1"))
            b_sum = json.loads(MCP_TOOLS["get_workouts"](detail="summary"))
            check("MCP Peloton tools under Postgres RLS isolate User B from User A",
                  len(b_list["workouts"]) == 1
                  and b_list["workouts"][0]["id"] == "pel-b-1"
                  and b_sum["peloton"]["workout_count"] == 1
                  and "error" in b_cross,
                  (b_list["workouts"], b_sum["peloton"], b_cross))
        finally:
            D.DATABASE_URL, D._local_today = saved_mcp_b

    # Disconnect wipes User A's Peloton data only; HealthKit & Oura survive and reappear in /list
    with db_context.as_user(uid_a):
        peloton_router.disconnect_peloton(user=user_a)
        st_a = peloton_router.get_peloton_auth_status(user=user_a)
        check("disconnect clears User A connected & workout_count=0",
              st_a["connected"] is False and st_a["workout_count"] == 0, st_a)
        after_disc = workouts_router.get_workouts(limit=50, offset=0, source="all", q=None, since=None, user=user_a)
        after_sources = sorted(r["source"] for r in after_disc)
        check("disconnect preserves User A's HealthKit, Oura, and manual rows",
              after_sources == ["healthkit", "manual", "oura"], after_sources)

    with db_context.as_user(uid_b), DB.get_db_context() as conn:
        cnt_b = conn.execute("SELECT COUNT(*) FROM peloton_workouts WHERE user_id = %s", (uid_b,)).scalar(0)
        tok_b = conn.execute("SELECT COUNT(*) FROM oauth_tokens WHERE user_id = %s AND service = 'peloton'", (uid_b,)).scalar(0)
        st_b = conn.execute("SELECT COUNT(*) FROM peloton_sync_state WHERE user_id = %s", (uid_b,)).scalar(0)
        check("User B peloton_workouts, oauth_tokens, and peloton_sync_state untouched by User A disconnect",
              cnt_b == 1 and tok_b == 1 and st_b == 1, (cnt_b, tok_b, st_b))

    # Cleanup throwaway database and cluster-wide reader roles
    DB.close_pools()
    adm = _admin()
    try:
        adm_cur = adm.cursor()
        adm_cur.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
        for role in (*reader_roles, GROUP, "hh_app", "hh_auth", "hh_ops", APP_ROLE):
            adm_cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
            if adm_cur.fetchone():
                adm_cur.execute(f"DROP ROLE {role}")
    finally:
        adm.close()

    if failures:
        print(f"\nFAIL: {len(failures)} checks failed: {failures}")
        return 1
    print("\nall passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
