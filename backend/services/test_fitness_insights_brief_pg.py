#!/usr/bin/env python3
"""Postgres integration proof for m264 (`fitness_briefs`):
  1. Fresh Postgres bootstrap with m264 completes with 0 failures.
  2. `m264.migrate()` is idempotent on Postgres.
  3. `rls_catalog` reports 0 problems across all roles and policies.
  4. `collect_fitness_brief_context()` reads real Postgres schema across all 4
     domains (workouts/strength/muscles, cardio/recovery, body composition +
     DEXA, nutrition + goals) without silent savepoint degradation.
  5. `hh_app` tenant isolation on `fitness_briefs` (user 1 vs user 2, including
     RLS WITH CHECK refusal on cross-user INSERT).
  6. `hh_readers` (`sql_reader`) tenant isolation on `fitness_briefs`.

Runs under `scripts/pg-suite.sh` (or manually with `FITNESS_BRIEF_TEST_DATABASE_URL`).
Under `./scripts/test.sh` (`FULLDNA_TEST_SUITE=1` without a PG URL), prints a
skip note and exits 0.
"""

from __future__ import annotations

import contextlib
from datetime import date, timedelta
import io
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "mcp_server"))

URL = os.environ.get("FITNESS_BRIEF_TEST_DATABASE_URL", "").strip()
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs FITNESS_BRIEF_TEST_DATABASE_URL; run in CI or scripts/pg-suite.sh")
        sys.exit(0)
    print("FAIL: set FITNESS_BRIEF_TEST_DATABASE_URL to a throwaway Postgres database")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402
from psycopg2.extras import RealDictCursor  # noqa: E402

TEST_DB = "hh_fitness_brief_test"
APP_ROLE = "hh_fitness_brief_owner"
APP_PASSWORD = "hh-fitness-brief-owner"
HH_APP_PASSWORD = "hh-fitness-brief-runtime-app"

FAILS: list[str] = []


def check(name: str, cond: bool, detail: object = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  ({detail})"))
    if not cond:
        FAILS.append(name)


def _app_url() -> str:
    d = parse_dsn(URL)
    return f"postgresql://{APP_ROLE}:{APP_PASSWORD}@{d.get('host', '127.0.0.1')}:{d.get('port', '5432')}/{TEST_DB}"


def _runtime_app_url() -> str:
    d = parse_dsn(URL)
    return f"postgresql://hh_app:{HH_APP_PASSWORD}@{d.get('host', '127.0.0.1')}:{d.get('port', '5432')}/{TEST_DB}"


class _PGAdapter:
    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql, params=None):
        c = self._conn.cursor(cursor_factory=RealDictCursor)
        c.execute(sql.replace("?", "%s"), params or ())
        return c

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()


def _setup_cluster() -> None:
    d = parse_dsn(URL)
    if d.get("host", "") not in ("localhost", "127.0.0.1", "::1"):
        sys.exit("FAIL: test database URL must point to a local throwaway cluster")
    admin = psycopg2.connect(URL)
    admin.autocommit = True
    try:
        cur = admin.cursor()
        cur.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
        for role in (APP_ROLE, "hh_app", "hh_auth", "hh_ops", "hh_readers"):
            cur.execute(f"DROP ROLE IF EXISTS {role}")
        cur.execute(f"CREATE ROLE {APP_ROLE} LOGIN CREATEROLE PASSWORD %s", (APP_PASSWORD,))
        cur.execute(f"CREATE DATABASE {TEST_DB} OWNER {APP_ROLE}")
    finally:
        admin.close()


def _run() -> int:
    _setup_cluster()
    app_url = _app_url()
    os.environ["DATABASE_URL"] = app_url
    os.environ.setdefault("JWT_SECRET_KEY", "fitness-brief-pg-test-secret")

    import dna_server as D
    from backend import database
    from backend.migrations import m264_fitness_briefs as M264
    from backend.services import app_rls, rls_catalog, sql_reader

    # 1. Full schema bootstrap with m264
    log_buf = io.StringIO()
    with contextlib.redirect_stdout(log_buf):
        database._get_pool()
    if database._pool is not None:
        database._pool.closeall()
        database._pool = None
    bad = [ln.strip() for ln in log_buf.getvalue().splitlines() if "failed" in ln.lower()]
    check("fresh Postgres bootstrap with m264 completes with 0 failures", not bad, bad)

    raw = psycopg2.connect(app_url)
    try:
        cur = raw.cursor()
        # 2. Idempotency
        M264.migrate(_PGAdapter(raw))
        raw.commit()
        check("m264 migrate() is idempotent on Postgres", True)

        # 3. RLS upkeep & rls_catalog 0 problems
        sql_reader.forget_schema()
        D.DATABASE_URL = app_url
        D.prepare_sql_readers()

        lists = D.reader_lists()
        cat = rls_catalog.read_catalog(cur)
        names = set(lists["owned"]) | set(lists["parent_owned"]) | set(lists["carried"])
        gated = {t: v for t, v in lists["gated"].items() if t in lists["owned"]}
        pref = {t: k for t, k in lists["pref_gated"].items() if t in lists["owned"]}
        state = sql_reader.read_state(cur, names, sorted(gated), sorted(pref))
        expected, granted = sql_reader.desired(
            state, lists["owned"], lists["parent_owned"], lists["shared"], lists["carried"], gated, pref
        )
        rels = {n: {"kind": r["kind"], "has_user_id": r["has_user_id"]} for n, r in cat["relations"].items()}
        app_wanted = app_rls.desired_from_lists(rels, lists)
        superuser = parse_dsn(URL).get("user", "postgres")
        problems = rls_catalog.catalog_problems(
            cat,
            expected=expected,
            granted=granted,
            parent_owned=D._SQL_PARENT_OWNED,
            privileged_ok={superuser},
            app_role=APP_ROLE,
            app=app_wanted,
        )
        check("rls_catalog reports 0 problems on fresh Postgres with m264", problems == [], problems)

        # Seed two users + real multi-domain rows for u1 + briefs for u1 & u2
        cur.execute("INSERT INTO users (email, name, kind) VALUES ('u1@example.test', 'U1', 'person') RETURNING id")
        u1 = cur.fetchone()[0]
        cur.execute("INSERT INTO users (email, name, kind) VALUES ('u2@example.test', 'U2', 'person') RETURNING id")
        u2 = cur.fetchone()[0]

        today = date(2026, 12, 7)
        d_recent = (today - timedelta(days=3)).isoformat()
        d_old = (today - timedelta(days=40)).isoformat()

        cur.execute(
            "INSERT INTO manual_workouts (user_id, name, activity_type, status, start_time, duration_seconds, timezone) "
            "VALUES (%s, 'Lower Strength', 'strength_training', 'completed', %s, 3000, 'UTC') RETURNING id",
            (u1, f"{d_recent} 09:00:00"),
        )
        wid1 = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO manual_sets (workout_id, user_id, exercise_name, set_order, set_type, weight_kg, reps) "
            "VALUES (%s, %s, 'Squat (Barbell)', 1, 'working', 110.0, 5)",
            (wid1, u1),
        )
        cur.execute(
            "INSERT INTO withings_measurements (user_id, grpid, date, timestamp, weight, fat_ratio, fat_free_mass, muscle_mass) "
            "VALUES (%s, 1001, %s, %s, 81.2, 18.0, 66.6, 63.4)",
            (u1, d_recent, f"{d_recent}T07:00:00Z"),
        )
        cur.execute(
            "INSERT INTO imaging_studies (user_id, study_type, study_date, body_part, description, report_findings) "
            "VALUES (%s, 'dexa', %s, 'Whole Body', 'DEXA Body Composition', 'Total body fat 18.1%%.')",
            (u1, d_old),
        )
        cur.execute(
            "INSERT INTO food_log (user_id, log_date, meal, food_name, calories, protein, carbs, fat, fiber, servings) "
            "VALUES (%s, %s, 'dinner', 'Salmon Bowl', 2150, 152, 200, 72, 29, 1)",
            (u1, d_recent),
        )
        cur.execute(
            "INSERT INTO food_goals (user_id, calorie_goal, protein_goal, carbs_goal, fat_goal, fiber_goal, goal_mode, calorie_deficit) "
            "VALUES (%s, 2300, 165, 220, 70, 30, 'deficit', 300)",
            (u1,),
        )
        cur.execute(
            "INSERT INTO oura_daily_sleep (id, user_id, day, score) VALUES ('slp-1', %s, %s, 84)",
            (u1, d_recent),
        )
        cur.execute(
            "INSERT INTO oura_daily_readiness (id, user_id, day, score) VALUES ('rdy-1', %s, %s, 82)",
            (u1, d_recent),
        )
        cur.execute(
            "INSERT INTO oura_sleep_sessions (id, user_id, day, total_sleep_duration, average_hrv, lowest_heart_rate) "
            "VALUES ('ss-1', %s, %s, 27600, 60.0, 48.0)",
            (u1, d_recent),
        )
        cur.execute(
            "INSERT INTO oura_daily_activity (id, user_id, day, total_calories, active_calories) VALUES ('act-1', %s, %s, 2600, 580)",
            (u1, d_recent),
        )
        cur.execute(
            "INSERT INTO oura_vo2_max (id, user_id, day, vo2_max, timestamp) VALUES ('vo2-1', %s, %s, 49.0, %s)",
            (u1, d_recent, f"{d_recent}T08:00:00Z"),
        )
        cur.execute(
            """
            INSERT INTO fitness_briefs
                (user_id, engine, model, title, summary_md, status, generated_at)
            VALUES
                (%s, 'agy', 'agy-fitness', 'U1 Fitness Brief', 'U1 private summary', 'ready', '2026-12-07T00:00:00Z'),
                (%s, 'anthropic', 'claude', 'U2 Fitness Brief', 'U2 private summary', 'ready', '2026-12-07T00:00:00Z')
            """,
            (u1, u2),
        )
        raw.commit()

        # 4. Prove collect_fitness_brief_context reads all 4 domains cleanly on real Postgres
        from backend.services.fitness_insights_brief import collect_fitness_brief_context
        pg_ctx = collect_fitness_brief_context(_PGAdapter(raw), u1, today=today, tz_name="UTC")
        check("PG context reads workouts & muscle heatmap",
              pg_ctx["coverage"]["workouts_90d"] == 1 and pg_ctx["coverage"]["muscles_worked_14d"] > 0,
              pg_ctx["coverage"])
        check("PG context reads VO2 max & recovery",
              pg_ctx["cardio"]["vo2_max"]["latest"] == 49.0 and pg_ctx["recovery"]["hrv_ms_avg_14d"] == 60.0,
              (pg_ctx["cardio"], pg_ctx["recovery"]))
        check("PG context reads body comp & DEXA",
              pg_ctx["body_composition"]["weight_kg"] == 81.2 and pg_ctx["coverage"]["dexa_scans"] == 1,
              pg_ctx["body_composition"])
        check("PG context reads nutrition & net calorie balance",
              pg_ctx["coverage"]["nutrition_days_30d"] == 1
              and pg_ctx["nutrition"]["energy_balance"]["avg_net_balance_kcal"] == -450,
              pg_ctx["nutrition"])

        # 5. Prove hh_app tenant isolation on fitness_briefs
        admin = psycopg2.connect(URL)
        admin.autocommit = True
        try:
            admin.cursor().execute("ALTER ROLE hh_app LOGIN PASSWORD %s", (HH_APP_PASSWORD,))
        finally:
            admin.close()

        app_conn = psycopg2.connect(_runtime_app_url())
        try:
            ac = app_conn.cursor()
            ac.execute("SELECT set_config('hh.user_id', %s, true)", (str(u1),))
            ac.execute("SELECT user_id, title FROM fitness_briefs")
            rows_u1 = ac.fetchall()
            check("hh_app bound to u1 sees ONLY u1 row", rows_u1 == [(u1, "U1 Fitness Brief")], rows_u1)

            denied_insert = False
            try:
                ac.execute(
                    "INSERT INTO fitness_briefs (user_id, engine, title, summary_md, generated_at) "
                    "VALUES (%s, 'agy', 'Spoof', 'Bad', '2026-12-07T00:00:00Z')",
                    (u2,),
                )
            except psycopg2.Error:
                denied_insert = True
                app_conn.rollback()
            check("hh_app bound to u1 cannot INSERT row owned by u2", denied_insert)

            ac.execute("SELECT set_config('hh.user_id', %s, true)", (str(u2),))
            ac.execute("SELECT user_id, title FROM fitness_briefs")
            rows_u2 = ac.fetchall()
            check("hh_app bound to u2 sees ONLY u2 row", rows_u2 == [(u2, "U2 Fitness Brief")], rows_u2)
            app_conn.rollback()
        finally:
            app_conn.close()

        # 6. Prove hh_readers tenant isolation on fitness_briefs
        sql_reader.ensure_role(raw, u1)
        sql_reader.ensure_role(raw, u2)

        with sql_reader.reader_connection(app_url, u1) as rc:
            cur_r = rc.cursor()
            cur_r.execute("SELECT user_id, title FROM fitness_briefs")
            seen_u1 = [(r["user_id"], r["title"]) for r in cur_r.fetchall()]
            check("reader u1 sees ONLY u1 brief", seen_u1 == [(u1, "U1 Fitness Brief")], seen_u1)

        with sql_reader.reader_connection(app_url, u2) as rc:
            cur_r = rc.cursor()
            cur_r.execute("SELECT user_id, title FROM fitness_briefs")
            seen_u2 = [(r["user_id"], r["title"]) for r in cur_r.fetchall()]
            check("reader u2 sees ONLY u2 brief", seen_u2 == [(u2, "U2 Fitness Brief")], seen_u2)

        # 7. Prove real Postgres workout endpoints trigger/skip Fitness Brief auto-refresh (HUD-569)
        from unittest.mock import patch
        from backend import database as DB_MOD
        from backend.auth.dependencies import User
        from backend.routers import workouts_logging as WL
        from backend.services import db_context as DBC
        from backend.services import fitness_insights_brief as FIB

        # Point backend.database at our freshly bootstrapped Postgres test DB under hh_app RLS.
        prev_env_url = os.environ.get("DATABASE_URL")
        prev_mod_url = DB_MOD.DATABASE_URL
        prev_mode = DBC.mode()
        prev_strict = DBC.is_strict()
        runtime_url = _runtime_app_url()
        os.environ["DATABASE_URL"] = runtime_url
        DB_MOD.DATABASE_URL = runtime_url
        DB_MOD.close_pools()
        DB_MOD._initialized = True
        DBC.configure(mode="bound", strict=True)
        started_users: list[int] = []

        def _record_start(c, uid):
            started_users.append(int(uid))
            return {"status": "generating", "agy_available": True}

        u1_obj = User(email="u1@example.test", name="U1", picture="", user_id=u1)
        now_day = date.today().isoformat()
        try:
            with patch.dict(os.environ, {"FITNESS_BRIEF_AUTO_REFRESH": "1"}), \
                 patch.object(FIB, "can_generate_fitness_brief", return_value=True), \
                 patch.object(FIB, "start_fitness_brief_generation", side_effect=_record_start), \
                 DBC.as_user(u1):
                # 7a. Live logger finish (manual strength) -> triggers refresh
                from backend.middleware import rate_limit as RL
                RL._counter._hits.clear()
                started_users.clear()
                live = WL.start_workout(WL.ManualWorkoutCreate(name="Bench Day", timezone="UTC"), u1_obj)
                WL.add_set(live.id, WL.ManualSetCreate(exercise_name="Bench Press (Barbell)", weight_kg=85.0, reps=5), u1_obj)
                WL.finish_workout(live.id, u1_obj)
                check("PG finish_workout (manual strength) triggers Fitness Brief refresh",
                      started_users == [u1], started_users)

                # 7a2. Stale in_progress workout auto-closed inside finish_workout -> triggers once; repeat call skips
                started_users.clear()
                stale_live = WL.start_workout(WL.ManualWorkoutCreate(name="Stale Squat Day", timezone="UTC"), u1_obj)
                WL.add_set(stale_live.id, WL.ManualSetCreate(exercise_name="Squat (Barbell)", weight_kg=100.0, reps=5), u1_obj)
                with DB_MOD.get_db_context() as sc:
                    sc.execute(
                        "UPDATE manual_workouts SET start_time = NOW() - INTERVAL '10 hours', "
                        "updated_at = NOW() - INTERVAL '9 hours' WHERE id = %s AND user_id = %s",
                        (stale_live.id, u1),
                    )
                    sc.execute(
                        "UPDATE manual_sets SET completed_at = NOW() - INTERVAL '9 hours' "
                        "WHERE workout_id = %s AND user_id = %s",
                        (stale_live.id, u1),
                    )
                    sc.commit()
                r_auto1 = WL.finish_workout(stale_live.id, u1_obj)
                r_auto2 = WL.finish_workout(stale_live.id, u1_obj)
                check("PG finish_workout stale auto-close triggers once and repeat finish skips",
                      r_auto1.auto_closed is True and r_auto2.auto_closed is True and started_users == [u1],
                      (r_auto1.auto_closed, r_auto2.auto_closed, started_users))

                # 7b. Quick Add /save (manual strength) -> triggers once on created=True, not on idempotent repeat
                started_users.clear()
                save_body = WL.WorkoutSaveBody(
                    key="hud569_pg_save_strength_001",
                    name="Deadlift Session",
                    date=now_day,
                    duration_minutes=45,
                    timezone="UTC",
                    exercises=[{"exercise_name": "Deadlift (Barbell)", "sets": [{"weight_kg": 140.0, "reps": 5}]}],
                )
                r1 = WL.save_workout(save_body, u1_obj)
                r2 = WL.save_workout(save_body, u1_obj)
                check("PG save_workout triggers on created=True and skips idempotent repeat",
                      r1["created"] is True and r2["created"] is False and started_users == [u1],
                      (r1["created"], r2["created"], started_users))

                # 7c. Quick Add /save (manual walking) -> does NOT trigger
                started_users.clear()
                walk_body = WL.WorkoutSaveBody(
                    key="hud569_pg_save_walk_001",
                    name="Morning Walk",
                    activity_type="walking",
                    date=now_day,
                    duration_minutes=30,
                    timezone="UTC",
                )
                WL.save_workout(walk_body, u1_obj)
                check("PG save_workout (manual walking) does NOT trigger Fitness Brief refresh",
                      started_users == [], started_users)

                # 7d. HealthKit import: strength (including Peloton Strength) & walking -> NO trigger
                started_users.clear()
                WL.import_healthkit_workouts(
                    WL.HealthKitWorkoutsBody(workouts=[
                        WL.HealthKitWorkout(
                            uid="hk-strength-peloton-1",
                            activity="Strength Training",
                            start_time=f"{now_day}T09:00:00Z",
                            end_time=f"{now_day}T09:45:00Z",
                            duration_seconds=2700,
                            timezone="UTC",
                            source_name="Peloton",
                            source_bundle_id="com.onepeloton.callisto",
                        ),
                        WL.HealthKitWorkout(
                            uid="hk-walk-1",
                            activity="Walking",
                            start_time=f"{now_day}T11:00:00Z",
                            end_time=f"{now_day}T11:40:00Z",
                            duration_seconds=2400,
                            timezone="UTC",
                            source_name="Apple Watch",
                            source_bundle_id="com.apple.health",
                        ),
                    ]),
                    u1_obj,
                )
                check("PG import_healthkit_workouts (strength + Peloton strength + walking) does NOT trigger",
                      started_users == [], started_users)

                # 7e. HealthKit import: newly inserted cycling -> triggers; re-sync of same UUID -> skips
                started_users.clear()
                hk_ride = WL.HealthKitWorkoutsBody(workouts=[
                    WL.HealthKitWorkout(
                        uid="hk-ride-peloton-1",
                        activity="Cycling",
                        start_time=f"{now_day}T13:00:00Z",
                        end_time=f"{now_day}T13:45:00Z",
                        duration_seconds=2700,
                        timezone="UTC",
                        source_name="Peloton",
                        source_bundle_id="com.onepeloton.callisto",
                    ),
                ])
                res_hk1 = WL.import_healthkit_workouts(hk_ride, u1_obj)
                res_hk2 = WL.import_healthkit_workouts(hk_ride, u1_obj)
                check("PG import_healthkit_workouts (new cycling) triggers once and re-sync skips",
                      res_hk1["imported"] == 1 and res_hk2["imported"] == 0 and started_users == [u1],
                      (res_hk1, res_hk2, started_users))
        finally:
            DBC.configure(mode=prev_mode, strict=prev_strict)
            DB_MOD.close_pools()
            DB_MOD.DATABASE_URL = prev_mod_url
            if prev_env_url is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = prev_env_url
    finally:
        raw.close()

    print(f"\n{len(FAILS)} failed" if FAILS else "\nall passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(_run())
