"""Seed a throwaway Postgres with the demo person, for signed-in screenshots (HUD-228).

Run by scripts/screenshot.sh --signed-in, never by hand against anything else.

    screenshot_seed.py db       migrate, then insert the demo person's data
    screenshot_seed.py cookie   print a session token for that person
    screenshot_seed.py api URL  finish setup through the running local app:
                                legal acceptance, GLP-1 on, a regimen and doses

The person and every number come from backend/data/demo (synthetic, the
public demo's fixtures). The session token is minted offline with the app's
own token manager and the JWT_SECRET_KEY the script generated for the local
backend; there is no endpoint for it, so nothing here exists in production.

Refuses any DATABASE_URL / SEED_ADMIN_URL that is not on loopback, and any
cluster holding a database other than the stock ones and the shots database.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIX = ROOT / "backend" / "data" / "demo"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "mcp_server"))

SHOTS_DB = "hh_shots"
MOODS = {1: "awful", 2: "bad", 3: "meh", 4: "good", 5: "excellent"}


def _fx(name):
    return json.loads((FIX / f"{name}.json").read_text())


PERSONA = _fx("persona")["persona"]
EMAIL = PERSONA["email"]


def _refuse_unless_local():
    from psycopg2.extensions import parse_dsn
    for var in ("DATABASE_URL", "SEED_ADMIN_URL"):
        d = parse_dsn(os.environ[var])
        if d.get("host") not in ("127.0.0.1", "localhost", "::1") or d.get("hostaddr"):
            sys.exit(f"refusing: {var} is not a loopback database")
        if d.get("dbname") not in (SHOTS_DB, "postgres"):
            sys.exit(f"refusing: {var} names database {d.get('dbname')!r}")
    for var in ("PGHOST", "PGHOSTADDR", "PGSERVICE"):
        if os.environ.get(var):
            sys.exit(f"refusing: {var} is set")
    import psycopg2
    c = psycopg2.connect(os.environ["SEED_ADMIN_URL"])
    cur = c.cursor()
    cur.execute("SELECT datname FROM pg_database WHERE datname NOT IN "
                "('postgres','template0','template1',%s)", (SHOTS_DB,))
    if cur.fetchall():
        sys.exit("refusing: this cluster holds other databases; use the throwaway container")
    c.close()


def seed_db():
    _refuse_unless_local()
    from backend import database
    database._get_pool()  # schema and every migration, as a boot does

    import psycopg2
    from psycopg2.extras import execute_values
    conn = psycopg2.connect(os.environ["SEED_ADMIN_URL"].rsplit("/", 1)[0] + "/" + SHOTS_DB)
    cur = conn.cursor()
    today = date.today()
    d = lambda off: today + timedelta(days=off)  # noqa: E731

    cur.execute("INSERT INTO users (email, name, created_at, activated_at) "
                "VALUES (%s, %s, now() - interval '400 days', now() - interval '400 days') RETURNING id",
                (EMAIL, PERSONA["display_name"]))
    uid = cur.fetchone()[0]
    cur.execute("INSERT INTO access_grants (email, source, granted_by) VALUES (%s, 'invite', 'screenshots')",
                (EMAIL,))
    cur.execute("INSERT INTO user_profile (user_id, date_of_birth, height_cm) VALUES (%s, %s, %s)",
                (uid, date(today.year - PERSONA["age_years"], 3, 14), PERSONA["height_cm"]))
    cur.execute("INSERT INTO onboarding (user_id, answered_at, completed_at, tracks) "
                "VALUES (%s, now(), now(), %s)",
                (uid, json.dumps(["sleep", "food", "workouts", "labs", "mood", "body"])))
    # Deficit mode, as most people run it: the meter's header then carries
    # "Target −700 kcal · 7-day avg …", the longest line it draws (HUD-275).
    cur.execute("INSERT INTO food_goals (user_id, calorie_goal, protein_goal, carbs_goal, fat_goal, "
                "fiber_goal, alcohol_weekly_goal, goal_mode, calorie_deficit) "
                "VALUES (%s, 2100, 110, 240, 70, 28, 7, 'deficit', 700)", (uid,))

    journal = {p["day"]: p for p in _fx("journal")["pages"]}
    sleep, ready, act, sess, weigh, food, diary = [], [], [], [], [], [], []
    for r in _fx("daily")["rows"]:
        off, day = r["day"], d(r["day"]).isoformat()
        if r.get("sleep_score") is not None:
            sleep.append((f"s{off}", day, r["sleep_score"], uid))
        if r.get("readiness") is not None:
            ready.append((f"r{off}", day, r["readiness"], uid))
        if r.get("steps") is not None:
            # total_calories is the burn: deficit mode's goal is it minus the
            # deficit, and it gives the meter its "7-day avg" (HUD-275).
            active = 350 + r["steps"] // 30
            act.append((f"a{off}", day, r["steps"], active, 1600 + active, uid))
        if r.get("sleep_hours") is not None:
            secs = int(r["sleep_hours"] * 3600)
            end = datetime.combine(d(off), datetime.min.time()).replace(hour=7, tzinfo=timezone.utc)
            sess.append((f"ss{off}", day, (end - timedelta(seconds=secs + 1500)).isoformat(),
                         end.isoformat(), "long_sleep", secs, secs + 1500, int(secs * .18),
                         int(secs * .55), int(secs * .27), 88, r.get("resting_hr"), r.get("hrv_ms"), uid))
        if r.get("weight_kg") is not None:
            w = r["weight_kg"]
            weigh.append((900000 + off, day, f"{day}T07:10:00", w, round(w * .27, 1),
                          round(w * .73, 1), 27.0, round(w * .69, 1), uid))
        if r.get("calories") is not None:
            for meal, share in (("breakfast", .25), ("lunch", .35), ("dinner", .40)):
                food.append((day, meal, f"Demo {meal}", 1, r["calories"] * share,
                             r["protein_g"] * share, r["carbs_g"] * share, r["fat_g"] * share,
                             r["fiber_g"] * share, r["caffeine_mg"] if meal == "breakfast" else 0,
                             r["alcohol_drinks"] if meal == "dinner" else 0, uid))
        if r.get("mood") is not None:
            page = journal.get(off)
            body = f"{page['title']}\n\n{page['body']}" if page else ""
            diary.append((d(off), body, MOODS[r["mood"]], uid))
    execute_values(cur, "INSERT INTO oura_daily_sleep (id, day, score, user_id) VALUES %s", sleep)
    execute_values(cur, "INSERT INTO oura_daily_readiness (id, day, score, user_id) VALUES %s", ready)
    execute_values(cur, "INSERT INTO oura_daily_activity (id, day, steps, active_calories, total_calories, user_id) VALUES %s", act)
    execute_values(cur, "INSERT INTO oura_sleep_sessions (id, day, bedtime_start, bedtime_end, type, "
                   "total_sleep_duration, time_in_bed, deep_sleep_duration, light_sleep_duration, "
                   "rem_sleep_duration, sleep_efficiency, lowest_heart_rate, average_hrv, user_id) VALUES %s", sess)
    execute_values(cur, "INSERT INTO withings_measurements (grpid, date, timestamp, weight, fat_mass, "
                   "fat_free_mass, fat_ratio, muscle_mass, user_id) VALUES %s", weigh)
    execute_values(cur, "INSERT INTO food_log (log_date, meal, food_name, servings, calories, protein, "
                   "carbs, fat, fiber, caffeine, alcohol_drinks, user_id) VALUES %s", food)
    execute_values(cur, "INSERT INTO daily_diary (entry_date, content, mood, user_id) VALUES %s", diary)

    for w in _fx("workouts")["workouts"]:
        start = datetime.combine(d(w["day"]), datetime.min.time()).replace(hour=7, tzinfo=timezone.utc)
        cur.execute("INSERT INTO manual_workouts (name, start_time, end_time, duration_seconds, notes, status, "
                    "calories, timezone, source, activity_type, average_heart_rate, user_id) "
                    "VALUES (%s,%s,%s,%s,%s,'completed',%s,'Europe/London','manual',%s,%s,%s)",
                    (w["title"], start, start + timedelta(minutes=w["duration_min"]), w["duration_min"] * 60,
                     w.get("notes"), w.get("kcal"), w["type"].lower(), w.get("avg_hr"), uid))
        # Its sets, so tonnage has something to count (HUD-560).
        if w.get("exercises"):
            cur.execute("SELECT currval(pg_get_serial_sequence('manual_workouts', 'id'))")
            wid = cur.fetchone()[0]
            execute_values(cur, "INSERT INTO manual_sets (workout_id, exercise_name, set_order, set_type, "
                           "weight_kg, reps, user_id) VALUES %s",
                           [(wid, x["name"], n + 1, "working", x["weight_kg"], x["reps"], uid)
                            for x in w["exercises"] for n in range(x["sets"])])

    for rep in _fx("labs")["reports"]:
        cur.execute("INSERT INTO blood_test_reports (test_date, lab_name, user_id, unread_count) "
                    "VALUES (%s,%s,%s,0) RETURNING id", (d(rep["day"]).isoformat(), rep["lab_name"], uid))
        rid = cur.fetchone()[0]
        for x in rep["results"]:
            cur.execute("INSERT INTO blood_test_results (report_id, biomarker_name, biomarker_category, value, "
                        "unit, reference_low, reference_high, flag, canonical_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                        (rid, x["name"], x["category"], x["value"], x["unit"], x.get("range_low"),
                         x.get("range_high"), x.get("flag"), x["canonical_id"]))

    for pos, (name, color, rate) in enumerate((("Stretch", "#4fb3c4", 3), ("Read before bed", "#9b8bc4", 2),
                                                ("No drinks on weeknights", "#d9a441", 4))):
        cur.execute("INSERT INTO habits (name, color, frequency_type, target_count, position, user_id) "
                    "VALUES (%s,%s,'daily',1,%s,%s) RETURNING id", (name, color, pos, uid))
        hid = cur.fetchone()[0]
        execute_values(cur, "INSERT INTO habit_completions (habit_id, completion_date, completed_count) VALUES %s",
                       [(hid, d(-i), 1) for i in range(60) if i % 5 < rate])

    for pos, (name, cat, dose) in enumerate((("Vitamin D3", "Vitamins", "2000 IU"),
                                             ("Iron bisglycinate", "Minerals", "25 mg"),
                                             ("Magnesium glycinate", "Minerals", "200 mg"))):
        cur.execute("INSERT INTO supplement_definitions (name, category, position, user_id) "
                    "VALUES (%s,%s,%s,%s) RETURNING id", (name, cat, pos, uid))
        did = cur.fetchone()[0]
        cur.execute("INSERT INTO supplement_periods (definition_id, morning_dose, start_date, frequency) "
                    "VALUES (%s,%s,%s,'daily')", (did, dose, d(-330)))
    conn.commit()
    conn.close()
    print(f"seeded user {uid}")


def cookie():
    from backend.auth.token_manager import token_manager
    print(token_manager.create_session_token(EMAIL, PERSONA["display_name"], ""))


def api(base):
    tok = os.environ["SHOT_COOKIE"]
    host = base.split("//", 1)[1].split("/")[0].split(":")[0]
    if host not in ("127.0.0.1", "localhost"):
        sys.exit("refusing: api base is not local")

    def call(method, path, body):
        req = urllib.request.Request(base + path, method=method, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", "Origin": base,
                                              "Cookie": f"fulldna_session={tok}"})
        with urllib.request.urlopen(req) as r:
            return json.loads(r.read() or b"null")

    call("PUT", "/api/preferences", {"values": {"glp1.enabled": True, "glp1.region": "US"}})
    start = date.today() - timedelta(days=56)
    reg = call("POST", "/api/glp1/regimens", {"drug_id": "wegovy_inj", "dose_mg": 0.5,
                                               "started_on": start.isoformat()})
    rid = reg["regimen"]["id"]
    for week in range(8):
        day = start + timedelta(days=7 * week)
        call("POST", "/api/glp1/doses", {"regimen_id": rid, "client_id": str(uuid.uuid4()), "status": "taken", "tz": "Europe/London",
                                          "taken_at": f"{day.isoformat()}T08:30:00", "site": "abdomen_left"})
    print("api setup done")


if __name__ == "__main__":
    {"db": lambda: seed_db(), "cookie": lambda: cookie(),
     "api": lambda: api(sys.argv[2])}[sys.argv[1]]()
