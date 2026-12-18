#!/usr/bin/env python3
"""GLP-1 tracking on a real Postgres (HUD-140).

The REST API, the MCP tools and the account jobs against a throwaway
database bootstrapped from the code (backend/database.py and every
migration, m197 and m198 included). Covers the backend acceptance criteria
that need the real schema; the reader policy (G3) is in
test_sql_reader_rls.py and the gates that need no database in
backend/routers/test_glp1_gates.py.

  1, 2    off by default and 404 everywhere; off then on restores the data
  4, 5    warnings save; units without a concentration don't; 20 u at 2.5 mg/mL is 0.5 mg
  6       a dose change ends the old regimen, otherwise unchanged
  7       23:30 in New York keeps its day from London; weekly next-due across DST
  8, 9    missed doses without a time; one symptom per day, overwritten
  10      prompts A, B, D, E; context off deletes; past procedures purged
  12      enabling changes no stored protein goal
  13      series gaps are null and counted
  15, G2  another person's ids are 404 and their rows never show, REST and MCP
  16, G8  export has the four tables; DELETE /api/glp1 and account deletion empty them
  G6, G7  bounds; a double tap is one dose
  G9, G10 no sentinel text in any log; no analytics event at all

`GLP1_TEST_DATABASE_URL` names a superuser login on a local throwaway
cluster (CI: the `rls` job's postgres service). It creates and drops one
database, `hh_glp1_test`, and nothing cluster-wide. Unset under
./scripts/test.sh (FULLDNA_TEST_SUITE=1) it reports and exits 0; unset
anywhere else it fails.

  docker run -d --rm --name glp1-pg -e POSTGRES_PASSWORD=pw -p 55440:5432 postgres:16
  GLP1_TEST_DATABASE_URL=postgresql://postgres:pw@127.0.0.1:55440/postgres \\
      .venv/bin/python backend/services/test_glp1_pg.py
"""

from __future__ import annotations

import io
import json
import logging
import os
import sys
import tempfile
import uuid
import zipfile
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "mcp_server"))

URL = os.environ.get("GLP1_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs GLP1_TEST_DATABASE_URL; run in CI (tests.yml job 'rls')")
        sys.exit(0)
    print("FAIL: GLP1_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres; "
          "see the top of this file. (Under ./scripts/test.sh it reports and exits 0.)")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_glp1_test"
_dsn = parse_dsn(URL)
if _dsn.get("host", "") not in ("localhost", "127.0.0.1", "::1") or \
        _dsn.get("hostaddr") not in (None, "127.0.0.1", "::1"):
    sys.exit("FAIL: GLP1_TEST_DATABASE_URL must be a local throwaway cluster.")
for _var in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
    if os.environ.get(_var):
        sys.exit(f"FAIL: {_var} is set; unset it so the URL alone decides where this connects.")
DB_URL = (f"postgresql://{_dsn.get('user', 'postgres')}"
          + (f":{_dsn['password']}" if _dsn.get("password") else "")
          + f"@{_dsn.get('host')}:{_dsn.get('port', '5432')}/{TEST_DB}")

TMP = Path(tempfile.mkdtemp(prefix="glp1_pg_test_"))
os.environ["DATABASE_URL"] = DB_URL
os.environ.setdefault("JWT_SECRET_KEY", "glp1-test")
os.environ["UPLOAD_DIR"] = str(TMP / "uploads")
os.environ["WIKI_IMAGES_DIR"] = str(TMP / "uploads" / "wiki-images")
os.environ["EMAIL_KICK"] = "0"
os.environ.pop("POSTHOG_ENABLED", None)

A_ID, B_ID = 3001, 3002
A_EMAIL, B_EMAIL = "a@tracking.test", "b@tracking.test"
# Text that must never reach a log, an error or an analytics event.
NOTE = "SENTINEL-glp1-note-7f3a"
NAME = "Sentinelatide"

failures: list[str] = []
EVENTS: list = []
LOGS: list = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:400]}"))
    if not cond:
        failures.append(name)


def _admin():
    c = psycopg2.connect(URL)
    c.autocommit = True
    return c


def _reset():
    c = _admin()
    c.cursor().execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    c.cursor().execute(f"CREATE DATABASE {TEST_DB}")
    c.close()


def _drop():
    try:
        c = _admin()
        c.cursor().execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
        c.close()
    except Exception as e:  # noqa: BLE001 — cleanup must not hide the result
        print(f"  (cleanup: {e})")


def sql(q, params=None):
    c = psycopg2.connect(DB_URL)
    c.autocommit = True
    cur = c.cursor()
    cur.execute(q, params)
    out = cur.fetchall() if cur.description else None
    c.close()
    return out


def _bootstrap():
    import contextlib
    from backend import database
    log = io.StringIO()
    with contextlib.redirect_stdout(log):
        database._get_pool()
    bad = [l for l in log.getvalue().splitlines() if "failed" in l.lower()]
    check("schema and every migration bootstrap, m197 and m198 included", not bad, bad)
    got = {r[0] for r in sql("SELECT version FROM schema_migrations WHERE version IN (197, 198)")}
    check("m197 and m198 are recorded", got == {197, 198}, got)


@contextmanager
def conn_ctx():
    from backend.database import ConnectionWrapper
    raw = psycopg2.connect(DB_URL)

    class W(ConnectionWrapper):
        def close(self):
            raw.close()
    w = W(raw)
    try:
        yield w
    finally:
        w.close()


def _seed():
    for uid, email in ((A_ID, A_EMAIL), (B_ID, B_EMAIL)):
        sql("INSERT INTO users (id, email) VALUES (%s, %s)", (uid, email))
        sql("INSERT INTO user_identities (user_id, provider, email, is_primary) VALUES (%s, 'google', %s, TRUE)",
            (uid, email))
    # A's other data, for the series.
    sql("INSERT INTO food_goals (user_id, calorie_goal, protein_goal) VALUES (%s, 2200, 180)", (A_ID,))
    sql("INSERT INTO user_profile (user_id, height_cm) VALUES (%s, 180)", (A_ID,))
    for d, cal, prot, alc in (("2026-09-02", 2000, 100, None), ("2026-09-03", 1800, 150, 2),
                              ("2026-09-10", 2100, 90, None)):
        sql("INSERT INTO food_log (user_id, log_date, meal, food_name, calories, protein, alcohol_drinks, servings) "
            "VALUES (%s, %s, 'lunch', 'x', %s, %s, %s, 1)", (A_ID, d, cal, prot, alc))
    for i, (d, w, fr) in enumerate((("2026-09-01", 96.7, 20.0), ("2026-09-03", 96.1, None),
                                    ("2026-09-04", 25.0, None))):    # 25 kg: a child on the scale
        sql("INSERT INTO withings_measurements (user_id, grpid, date, timestamp, weight, fat_ratio) "
            "VALUES (%s, %s, %s, %s, %s, %s)", (A_ID, 9000 + i, d, f"{d}T07:00:00", w, fr))
    sql("INSERT INTO oura_sleep_sessions (id, user_id, day, type, total_sleep_duration, lowest_heart_rate, "
        "average_hrv) VALUES ('s1', %s, '2026-09-02', 'long_sleep', 25000, 52, 45), "
        "('s2', %s, '2026-09-02', 'rest', 1000, 40, 20)",
        (A_ID, A_ID))
    # Apple Health HRV for both: A's is never used (A has Oura); B's is B's fallback (HUD-145).
    for uid, uuid_, v in ((A_ID, "hk-a", 99.0), (B_ID, "hk-b", 61.0)):
        sql("INSERT INTO apple_health_samples (user_id, hk_uuid, metric, start_at, end_at, day, value, unit) "
            "VALUES (%s, %s, 'hrv_sdnn', '2026-09-03T03:00:00Z', '2026-09-03T03:01:00Z', '2026-09-03', %s, 'ms')",
            (uid, uuid_, v))
    rep = sql("INSERT INTO blood_test_reports (user_id, test_date, lab_name) VALUES (%s, '2026-09-05', 'Lab') "
              "RETURNING id", (A_ID,))[0][0]
    sql("INSERT INTO blood_test_results (report_id, biomarker_name, value, unit, canonical_id) VALUES "
        "(%s, 'HbA1c', 38, 'mmol/mol', 'hba1c'), (%s, 'Ferritin', 50, 'ug/L', 'ferritin'), "
        "(%s, 'LDL', 2.6, 'mmol/L', 'ldl_cholesterol'), (%s, 'ALT', 22, 'U/L', 'alt')", (rep, rep, rep, rep))


def _setup():
    from backend.services import analytics, funnel
    # Every event leaves through _enqueue (capture, capture_user and
    # capture_email all end there since HUD-125), so nothing gets past this.
    analytics._enqueue = lambda ev, props, who: EVENTS.append((who, ev, props))
    funnel.track = lambda *a, **k: EVENTS.append(("funnel", a, k))

    class H(logging.Handler):
        def emit(self, rec):
            try:
                LOGS.append(rec.getMessage() + (self.format(rec) if rec.exc_info else ""))
            except Exception:  # noqa: BLE001
                LOGS.append(str(rec.msg))
    h = H(level=logging.DEBUG)
    root = logging.getLogger()
    root.addHandler(h)
    root.setLevel(logging.DEBUG)


def _client(uid, email):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.auth.dependencies import User, require_auth
    from backend.errors import CodedHTTPException, coded_error_response
    from backend.routers import glp1, preferences
    from backend.utils.request_tz import TimeZoneMiddleware
    app = FastAPI()
    app.add_exception_handler(CodedHTTPException, coded_error_response)
    app.include_router(glp1.router)
    app.include_router(preferences.router)
    app.add_middleware(TimeZoneMiddleware)
    app.dependency_overrides[require_auth] = lambda: User(email=email, name="T", picture="", user_id=uid)
    return TestClient(app, raise_server_exceptions=False, headers={"X-Time-Zone": "Europe/London"})


A = B = None


def _set(client, on):
    r = client.put("/api/preferences", json={"values": {"glp1.enabled": on}})
    assert r.status_code == 200, r.text
    return r


def _today_london():
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo("Europe/London")).date()


# ─── Tests ─────────────────────────────────────────────────────────────────

def test_off_by_default():
    r = A.get("/api/preferences")
    check("glp1.enabled is false until set", r.json().get("glp1.enabled") is False, r.json())
    for method, url in (("GET", "/api/glp1"), ("GET", "/api/glp1/catalog"), ("GET", "/api/glp1/series"), ("GET", "/api/glp1/levels"), ("GET", "/api/glp1/dose-grid"),
                        ("POST", "/api/glp1/regimens"), ("POST", "/api/glp1/doses"), ("DELETE", "/api/glp1"),
                        ("PUT", "/api/glp1/context"), ("PUT", "/api/glp1/symptoms/2026-09-01")):
        r = A.request(method, url, json={})
        check(f"off: {method} {url} is 404 Not Found", r.status_code == 404 and r.json() == {"detail": "Not Found"},
              (r.status_code, r.text))
    r = A.put("/api/preferences", json={"values": {"glp1.enabled": "true"}})
    check("a string 'true' is refused", r.status_code == 400)
    goal_before = sql("SELECT row_to_json(g)::text FROM food_goals g WHERE user_id = %s", (A_ID,))
    _set(A, True)
    _set(B, True)
    check("enabling changes no stored protein goal (criterion 12)",
          sql("SELECT row_to_json(g)::text FROM food_goals g WHERE user_id = %s", (A_ID,)) == goal_before)
    r = A.get("/api/glp1")
    check("on: GET /api/glp1 is 200 and empty", r.status_code == 200 and r.json()["regimens"] == []
          and r.json()["pregnancy_note"].startswith("If you're pregnant"), r.text)


IDS: dict = {}


def test_regimens_warnings_units():
    r = A.post("/api/glp1/regimens", json={"drug_id": "ozempic_inj", "dose_mg": 1.5, "started_on": "2026-08-31"})
    j = r.json()
    check("Ozempic 1.5 mg saves with the off-label warning",
          r.status_code == 201 and j["regimen"]["dose_mg"] == 1.5
          and [w["code"] for w in j["regimen"]["warnings"]] == ["off_label_step"]
          and j["regimen"]["warnings"][0]["message"] == "Not a labeled step for Ozempic injection (0.25, 0.5, 1, 2 mg).",
          r.text)
    IDS["oz1"] = j["regimen"]["id"]
    before = sql("SELECT drug_id, dose_mg, started_on, schedule, weekday FROM glp1_regimens WHERE id = %s",
                 (IDS["oz1"],))
    r = A.post("/api/glp1/regimens", json={"drug_id": "ozempic_inj", "dose_mg": 3, "started_on": "2026-09-07"})
    j = r.json()
    check("Ozempic 3 mg saves with the maximum warning",
          r.status_code == 201 and [w["code"] for w in j["regimen"]["warnings"]] == ["above_max"], r.text)
    IDS["oz2"] = j["regimen"]["id"]
    check("a dose change ends the old regimen the day before",
          j["ended"] and j["ended"]["id"] == IDS["oz1"] and j["ended"]["ended_on"] == "2026-09-06", j.get("ended"))
    check("the old row is otherwise unchanged",
          sql("SELECT drug_id, dose_mg, started_on, schedule, weekday FROM glp1_regimens WHERE id = %s",
              (IDS["oz1"],)) == before)
    check("one open regimen for the drug",
          sql("SELECT count(*) FROM glp1_regimens WHERE user_id = %s AND drug_id = 'ozempic_inj' "
              "AND ended_on IS NULL", (A_ID,))[0][0] == 1)
    r = A.post("/api/glp1/regimens", json={"drug_id": "ozempic_inj", "dose_mg": 1, "started_on": "2026-09-01"})
    check("a regimen can't start before the open one", r.status_code == 409
          and r.json()["code"] == "regimen_overlaps", r.text)
    r = A.post("/api/glp1/regimens", json={"drug_id": "compounded_semaglutide", "route": "injection",
                                           "schedule": "weekly", "entered_units": 20, "started_on": "2026-09-01"})
    check("units without a concentration don't save", r.status_code == 400
          and r.json()["code"] == "units_need_concentration", r.text)
    r = A.post("/api/glp1/regimens", json={"drug_id": "compounded_semaglutide", "route": "injection",
                                           "schedule": "every_n_days", "interval_days": 10, "entered_units": 20,
                                           "concentration_mg_per_ml": 2.5, "started_on": "2026-09-01"})
    j = r.json()
    check("20 units at 2.5 mg/mL shows 0.5 mg", r.status_code == 201 and j["regimen"]["dose_mg"] == 0.5, r.text)
    IDS["comp"] = j["regimen"]["id"]
    check("…and stores 0.5 mg with the units and concentration",
          sql("SELECT dose_mg::float, entered_units::float, concentration_mg_per_ml::float FROM glp1_regimens "
              "WHERE id = %s", (IDS["comp"],))[0] == (0.5, 20.0, 2.5))
    for body, code in (({"drug_id": "nope", "dose_mg": 1}, "invalid_drug"),
                       ({"drug_id": "ozempic_inj", "dose_mg": 101}, "invalid_dose"),
                       ({"drug_id": "other", "dose_mg": 1, "route": "oral", "schedule": "daily",
                         "custom_name": "x" * 81}, "invalid_name"),
                       ({"drug_id": "ozempic_inj", "dose_mg": 1, "started_on": "1999-01-01"}, "invalid_date")):
        r = A.post("/api/glp1/regimens", json=body)
        check(f"bounds: {code}", r.status_code == 400 and r.json()["code"] == code, r.text)
    r = A.post("/api/glp1/regimens", json={"drug_id": "other", "dose_mg": 4, "route": "injection",
                                           "schedule": "weekly", "weekday": 0, "custom_name": NAME,
                                           "started_on": "2026-03-02"})
    IDS["other"] = r.json()["regimen"]["id"]
    check("other / investigational with a name saves, unwarned", r.status_code == 201
          and r.json()["regimen"]["label"] == NAME and r.json()["regimen"]["warnings"] == [], r.text)


def test_doses_dates_and_double_tap():
    cid = str(uuid.uuid4())
    body = {"client_id": cid, "regimen_id": IDS["oz2"], "status": "taken",
            "taken_at": "2026-09-07T23:30:00", "tz": "America/New_York", "site": "abdomen_left", "note": NOTE}
    r1 = A.post("/api/glp1/doses", json=body)
    r2 = A.post("/api/glp1/doses", json=body)
    check("a dose at 23:30 New York keeps that day",
          r1.status_code == 201 and r1.json()["dose"]["local_date"] == "2026-09-07"
          and r1.json()["dose"]["taken_at"] == "2026-09-07T23:30:00-04:00", r1.text)
    check("a double tap is one dose (200, the same id)",
          r2.status_code == 200 and r2.json()["dose"]["id"] == r1.json()["dose"]["id"]
          and sql("SELECT count(*) FROM glp1_doses WHERE client_id = %s", (cid,))[0][0] == 1, r2.text)
    check("dose_mg is the regimen's snapshot", r1.json()["dose"]["dose_mg"] == 3)
    IDS["dose1"] = r1.json()["dose"]["id"]
    got = A.get("/api/glp1", headers={"X-Time-Zone": "Europe/London"}).json()
    d = [x for x in got["doses"] if x["id"] == IDS["dose1"]][0]
    check("viewed from London: same local_date, its own offset", d["local_date"] == "2026-09-07"
          and d["taken_at"].endswith("-04:00"), d)
    check("past sites are listed", got["past_sites"][:1] == [{"site": "abdomen_left", "local_date": "2026-09-07"}],
          got["past_sites"])
    # Weekly on Monday across US DST (Mar 8 2026).
    r = A.post("/api/glp1/doses", json={"regimen_id": IDS["other"], "taken_at": "2026-03-02T08:00:00",
                                        "tz": "America/New_York"})
    check("weekly next-due keeps its weekday across DST",
          r.json()["next_dose"]["date"] == "2026-03-09" and date(2026, 3, 9).weekday() == 0, r.text)
    r = A.post("/api/glp1/doses", json={"regimen_id": IDS["oz2"], "status": "missed", "local_date": "2026-09-14"})
    j = r.json()
    check("a missed dose saves without a time", r.status_code == 201 and j["dose"]["taken_at"] is None
          and j["dose"]["status"] == "missed", r.text)
    IDS["missed"] = j["dose"]["id"]
    check("…and shows in history", any(x["id"] == IDS["missed"] for x in A.get("/api/glp1").json()["doses"]))
    r = A.post("/api/glp1/doses", json={"regimen_id": IDS["oz2"], "status": "missed", "local_date": "2026-09-14",
                                        "taken_at": "2026-09-14T08:00:00"})
    check("a missed dose with a time is refused", r.status_code == 400 and r.json()["code"] == "invalid_status")
    r = A.post("/api/glp1/doses", json={"regimen_id": IDS["oz2"], "taken_at": "2026-09-08T08:00", "tz": "Nope/No"})
    check("a bad zone is refused", r.status_code == 400 and r.json()["code"] == "invalid_tz")
    r = A.post("/api/glp1/doses", json={"regimen_id": IDS["oz2"], "taken_at": "2026-09-06T08:00", "tz": "UTC"})
    check("a dose before its regimen's start is refused (P2)", r.status_code == 400
          and r.json()["code"] == "dose_before_start", r.text)
    r = A.patch(f"/api/glp1/doses/{IDS['dose1']}", json={"taken_at": "2026-09-06T08:00", "tz": "UTC"})
    check("…and on PATCH", r.status_code == 400 and r.json()["code"] == "dose_before_start", r.text)
    r = A.post("/api/glp1/doses", json={"regimen_id": IDS["oz2"], "status": "late",
                                        "taken_at": "2026-09-09T19:15:00", "tz": "Europe/London"})
    IDS["late"] = r.json()["dose"]["id"]
    back = [x for x in A.get("/api/glp1").json()["doses"] if x["id"] == IDS["late"]]
    check("a late dose saves and reads back as late, with its time and day",
          r.status_code == 201 and back and back[0]["status"] == "late"
          and back[0]["taken_at"] == "2026-09-09T19:15:00+01:00" and back[0]["local_date"] == "2026-09-09", back)
    # The clock-change nights that have passed: New York Mar 8 2026, London Mar 29 2026.
    r = A.post("/api/glp1/doses", json={"regimen_id": IDS["other"], "taken_at": "2026-03-08T23:30:00",
                                        "tz": "America/New_York"})
    check("23:30 on New York's clock-change night stays Mar 8, at -04:00 (EDT)",
          r.json()["dose"]["local_date"] == "2026-03-08" and r.json()["dose"]["taken_at"].endswith("-04:00"), r.text)
    r = A.post("/api/glp1/doses", json={"regimen_id": IDS["other"], "taken_at": "2026-03-29T23:30:00",
                                        "tz": "Europe/London"})
    d = r.json()["dose"]
    check("23:30 on London's clock-change night stays Mar 29, at +01:00 (BST)",
          d["local_date"] == "2026-03-29" and d["taken_at"].endswith("+01:00"), r.text)
    seen = {x["id"]: x["local_date"] for x in
            A.get("/api/glp1", headers={"X-Time-Zone": "America/Los_Angeles"}).json()["doses"]}
    check("…both read back on their own days from another zone", seen.get(d["id"]) == "2026-03-29")
    r = A.post("/api/glp1/regimens", json={"drug_id": "trulicity", "dose_mg": 0.75, "weekday": 6,
                                           "started_on": "2026-09-30"})
    IDS["tru"] = r.json()["regimen"]["id"]
    nd = [n for n in A.get("/api/glp1").json()["next_doses"] if n["regimen_id"] == IDS["tru"]]
    check("start Wednesday Sep 30, inject Sundays: next dose Sunday Oct 4 (P1)",
          nd and nd[0]["date"] == "2026-10-04" and nd[0]["last_dose"] is None, nd)
    r = A.patch(f"/api/glp1/doses/{IDS['dose1']}", json={"site": "thigh_right"})
    check("PATCH changes the site and keeps the rest", r.status_code == 200
          and r.json()["dose"]["site"] == "thigh_right" and r.json()["dose"]["local_date"] == "2026-09-07", r.text)
    r = A.delete(f"/api/glp1/regimens/{IDS['oz2']}")
    check("a regimen with doses can't be deleted", r.status_code == 409 and r.json()["code"] == "regimen_has_doses")
    r = A.post(f"/api/glp1/regimens/{IDS['oz1']}/end", json={"ended_on": "2026-09-10"})
    check("ending an ended regimen is 409", r.status_code == 409 and r.json()["code"] == "regimen_ended")
    r = A.post("/api/glp1/doses", json={"regimen_id": IDS["oz1"], "taken_at": "2026-09-20T08:00", "tz": "UTC"})
    check("a dose after a regimen ended is refused", r.status_code == 409 and r.json()["code"] == "regimen_ended")


def test_symptoms_prompts_context():
    today = _today_london()
    r = A.put(f"/api/glp1/symptoms/{today}", json={"symptoms": {"nausea": 2}})
    r = A.put(f"/api/glp1/symptoms/{today}", json={"symptoms": {"nausea": 3}})
    check("a symptom saves once per day; resaving overwrites",
          sql("SELECT severity FROM glp1_symptoms WHERE user_id = %s AND symptom = 'nausea'", (A_ID,)) == [(3,)])
    r = A.put(f"/api/glp1/symptoms/{today}", json={"symptoms": {"nausea": 4}})
    check("severity 4 refused", r.status_code == 400 and r.json()["code"] == "invalid_symptom")
    r = A.put(f"/api/glp1/symptoms/{today}", json={"symptoms": {"abdominal_pain": 3}})
    check("severe abdominal pain: prompt A", [p["id"] for p in r.json()["prompts"]] == ["A"], r.text)
    A.put(f"/api/glp1/symptoms/{today - timedelta(days=1)}", json={"symptoms": {"vomiting": 1}})
    r = A.put(f"/api/glp1/symptoms/{today}", json={"symptoms": {"vomiting": 1}})
    check("vomiting two days running: prompt B", [p["id"] for p in r.json()["prompts"]] == ["A", "B"], r.text)
    r = A.put("/api/glp1/context", json={"insulin_or_sulfonylurea": True,
                                         "procedure_date": (today + timedelta(days=5)).isoformat()})
    check("context: D and E", [p["id"] for p in r.json()["prompts"]] == ["A", "B", "D", "E"], r.text)
    r = A.put("/api/glp1/context", json={"insulin_or_sulfonylurea": False})
    check("turning a switch off deletes its row (no 'off' row)",
          sql("SELECT kind FROM glp1_context WHERE user_id = %s", (A_ID,)) == [("procedure",)]
          and "D" not in [p["id"] for p in r.json()["prompts"]], r.text)
    r = A.put("/api/glp1/context", json={"pregnancy": True})
    check("there is no pregnancy switch", r.status_code == 400 and r.json()["code"] == "invalid_context")
    r = A.put("/api/glp1/context", json={"procedure_date": (today - timedelta(days=1)).isoformat()})
    check("a procedure date in the past is refused", r.status_code == 400)
    sql("UPDATE glp1_context SET event_date = %s WHERE user_id = %s", (today - timedelta(days=1), A_ID))
    got = A.get("/api/glp1").json()
    check("a procedure date that has passed is deleted on the next read",
          sql("SELECT count(*) FROM glp1_context WHERE user_id = %s", (A_ID,))[0][0] == 0
          and "E" not in [p["id"] for p in got["prompts"]], got["prompts"])
    sql("INSERT INTO glp1_context (user_id, kind, event_date) VALUES (%s, 'procedure', %s)",
        (B_ID, date(2026, 1, 1)))
    from backend.services.glp1.store import purge_past_procedures
    with conn_ctx() as c:
        purge_past_procedures(c)
    check("the daily purge deletes everyone's past procedures",
          sql("SELECT count(*) FROM glp1_context WHERE kind = 'procedure' AND event_date < current_date")[0][0] == 0)


def test_series():
    r = A.get("/api/glp1/series", params={"from": "2026-09-01", "to": "2026-09-10"})
    j = r.json()
    by = {d["date"]: d for d in j["days"]}
    check("series: 10 days", r.status_code == 200 and len(j["days"]) == 10, r.text[:300])
    check("no food entries is a gap, never 0", by["2026-09-01"]["calories"] is None
          and by["2026-09-01"]["protein_g"] is None and by["2026-09-02"]["calories"] == 2000)
    check("drinks on a logged day", by["2026-09-03"]["alcohol_drinks"] == 2 and by["2026-09-02"]["alcohol_drinks"] == 0)
    check("the 25 kg reading is ignored; 7-day mean otherwise",
          by["2026-09-04"]["weight_kg"] == round((96.7 + 96.1) / 2, 1), by["2026-09-04"])
    check("no weigh-in in the prior 7 days is a gap", by["2026-09-10"]["weight_kg"] is None
          and by["2026-09-10"]["protein_g_per_kg"] is None)
    check("resting HR from the main sleep", by["2026-09-02"]["resting_hr"] == 52)
    check("HRV from Oura's main sleep; Apple Health unused while Oura has any (HUD-145)",
          j["hrv_source"] == "oura" and by["2026-09-02"]["hrv_ms"] == 45 and by["2026-09-03"]["hrv_ms"] is None,
          (j.get("hrv_source"), by["2026-09-02"].get("hrv_ms"), by["2026-09-03"].get("hrv_ms")))
    check("symptoms: entries in range only, a day without one absent",
          all("2026-09-01" <= x["date"] <= "2026-09-10" and isinstance(x["severity"], int) for x in j["symptoms"]),
          j.get("symptoms"))
    p0 = {x["regimen_id"]: x for x in j["periods"]}[IDS["oz1"]]
    check("period headline keys are present (HUD-145)",
          all(k in p0 for k in ("weight_change_kg", "weight_days", "fat_share_pct", "body_source")), p0)
    f = j["protein_floor"]
    # Last day in range with a weight: Sep 9 (7-day window Sep 3-9, one day: 96.1 kg). Height 180 cm:
    # BMI 29.7, so adjusted from BMI 25 up (N3): 81 + 0.4 x 15.1 = 87.04 kg.
    check("the floor is the last day's 7-day mean, adjusted, with its last weigh-in (N2, N3)",
          f and f["as_of"] == "2026-09-09" and f["weighed_on"] == "2026-09-03" and f["actual_weight_kg"] == 96.1
          and f["adjusted"] is True and f["weight_kg"] == 87.0 and f["grams"] == 104
          and by["2026-09-09"]["floor_g"] == 104, f)
    check("under_floor uses the same per-day weight as floor_g",
          all(d["under_floor"] == (d["protein_g"] < 1.2 * d["protein_g"] / d["protein_g_per_kg"])
              for d in j["days"] if d["under_floor"] is not None and d["protein_g_per_kg"]))
    check("no internal fields leak into the response", not any(k.startswith("_") for d in j["days"] for k in d))
    check("labs: HbA1c, LDL and ALT, not ferritin",
          sorted(l["canonical_id"] for l in j["labs"]) == ["alt", "hba1c", "ldl_cholesterol"],
          [l["canonical_id"] for l in j["labs"]])
    h = j["hba1c"]
    first = sql("SELECT MIN(local_date)::text FROM glp1_doses WHERE user_id = %s AND status <> 'missed'", (A_ID,))[0][0]
    lab = (h or {}).get("before") or (h or {}).get("after") or {}
    check("HbA1c split at the first dose ever taken, in its unit with its value",
          h is not None and h["first_dose"] == first
          and ((h["before"] is None) == ("2026-09-05" > first)) and lab.get("date") == "2026-09-05"
          and ((lab["unit"] == "%" and 5.4 < lab["value"] < 5.8) or (lab["unit"] == "mmol/mol" and lab["value"] == 38)),
          h)
    ldl = [l for l in j["labs"] if l["canonical_id"] == "ldl_cholesterol"][0]
    alt = [l for l in j["labs"] if l["canonical_id"] == "alt"][0]
    check("LDL follows the unit setting; ALT never converts",
          ((ldl["unit"] == "mg/dL" and 95 < ldl["value"] < 105) or (ldl["unit"] == "mmol/L" and ldl["value"] == 2.6))
          and alt["unit"] == "U/L" and alt["value"] == 22, (ldl, alt))
    check("a dose-change marker", any(m["label"] == "1.5 → 3 mg" and m["kind"] == "change" for m in j["markers"]),
          j["markers"])
    check("injection days for weekly regimens", {"date": "2026-09-07", "regimen_id": IDS["oz2"],
                                                  "series": "ozempic_inj"} in j["injection_days"], j["injection_days"])
    p = {x["regimen_id"]: x for x in j["periods"]}
    check("the table counts gaps", p[IDS["oz1"]]["days"] == 6 and p[IDS["oz1"]]["days_logged"] == 2
          and p[IDS["oz1"]]["days_averaged"] == 2 and p[IDS["oz1"]]["days_no_food"] == 4, p.get(IDS["oz1"]))
    check("days_logged counts a food day with no weigh-in in 7 days (Sep 10)",
          p[IDS["oz2"]]["days_logged"] == 1 and p[IDS["oz2"]]["days_averaged"] == 0, p.get(IDS["oz2"]))
    r = A.get("/api/glp1/levels", params={"from": "2026-09-01", "to": "2026-09-10"})
    lv = r.json()
    check("levels: Ozempic is a curve in % of steady state, none summed",
          r.status_code == 200 and lv["unit"] == "% of steady state" and lv["band"] == 0.3
          and [c["drug_id"] for c in lv["curves"]].count("ozempic_inj") == 1
          and all(c["kind"] == "curve" for c in lv["curves"])
          and any(p["pct"] is not None for c in lv["curves"] for p in c["points"]), r.text[:300])
    check("levels: no point is later than now",
          bool(lv["curves"]) and all(datetime.fromisoformat(c["points"][-1]["t"]) <= datetime.fromisoformat(lv["now"])
                                     for c in lv["curves"]))
    r = A.get("/api/glp1/levels", params={"from": "2022-01-01", "to": "2026-09-10"})
    check("levels: more than 3 years is refused", r.status_code == 400 and r.json()["code"] == "invalid_range")
    r = A.get("/api/glp1/series", params={"from": "2022-01-01", "to": "2026-09-10"})
    check("more than 3 years is refused", r.status_code == 400 and r.json()["code"] == "invalid_range")


def test_tenancy():
    rb = B.post("/api/glp1/regimens", json={"drug_id": "mounjaro", "dose_mg": 5, "started_on": "2026-09-01"})
    IDS["b_reg"] = rb.json()["regimen"]["id"]
    for method, url, body in (("POST", f"/api/glp1/regimens/{IDS['oz2']}/end", {}),
                              ("DELETE", f"/api/glp1/regimens/{IDS['comp']}", None),
                              ("PATCH", f"/api/glp1/doses/{IDS['dose1']}", {"note": "mine now"}),
                              ("DELETE", f"/api/glp1/doses/{IDS['dose1']}", None),
                              ("POST", "/api/glp1/doses", {"regimen_id": IDS["oz2"], "taken_at": "2026-09-08T08:00",
                                                          "tz": "UTC"})):
        r = B.request(method, url, json=body)
        check(f"B: {method} {url} on A's id is 404 not_found",
              r.status_code == 404 and r.json() == {"detail": "Not Found", "code": "not_found"},
              (r.status_code, r.text))
    check("A's rows are untouched", sql("SELECT note, site FROM glp1_doses WHERE id = %s", (IDS["dose1"],))
          == [(NOTE, "thigh_right")] and sql("SELECT ended_on FROM glp1_regimens WHERE id = %s", (IDS["oz2"],))
          == [(None,)])
    got = B.get("/api/glp1").json()
    check("B sees only B's regimen and no dose, symptom or note of A's",
          [r["id"] for r in got["regimens"]] == [IDS["b_reg"]] and got["doses"] == [] and got["symptoms"] == []
          and NOTE not in json.dumps(got), got)
    s = B.get("/api/glp1/series", params={"from": "2026-09-01", "to": "2026-09-10"}).json()
    check("B's series has none of A's food, weight or labs",
          all(d["calories"] is None and d["weight_kg"] is None for d in s["days"]) and s["labs"] == []
          and s["hba1c"] is None and s["protein_floor"] is None)
    check("B's HRV falls back to B's own Apple Health, never A's Oura or Apple (HUD-145)",
          s["hrv_source"] == "apple_health"
          and [(d["date"], d["hrv_ms"]) for d in s["days"] if d["hrv_ms"] is not None] == [("2026-09-03", 61)],
          (s.get("hrv_source"), [d.get("hrv_ms") for d in s["days"]]))
    check("B's series has none of A's side effects", s["symptoms"] == [], s.get("symptoms"))
    ga = A.get("/api/glp1/dose-grid", params={"from": "2026-09-01", "to": "2026-09-10"})
    gb = B.get("/api/glp1/dose-grid", params={"from": "2026-09-01", "to": "2026-09-10"})
    check("dose-grid: A's has A's food; B's has none of A's food or side effects (HUD-452)",
          ga.status_code == 200 and gb.status_code == 200
          and ga.json()["calories"][1]["n"] == 1 and sum(c["n"] for c in ga.json()["calories"]) == 1
          and gb.json()["symptoms"] == [] and all(c["n"] == 0 for c in gb.json()["calories"] + gb.json()["protein"]),
          (ga.status_code, ga.text[:300], gb.text[:300]))
    lb = B.get("/api/glp1/levels", params={"from": "2026-09-01", "to": "2026-09-10"}).json()
    check("B's levels have none of A's drugs, and A's still has them",
          all(c["drug_id"] != "ozempic_inj" for c in lb["curves"] + lb["strips"])
          and any(c["drug_id"] == "ozempic_inj" for c in A.get("/api/glp1/levels", params={"from": "2026-09-01", "to": "2026-09-10"}).json()["curves"]), lb)
    # A dose with B's client id that A already used is B's own row, not A's.
    cid = sql("SELECT client_id::text FROM glp1_doses WHERE id = %s", (IDS["dose1"],))[0][0]
    r = B.post("/api/glp1/doses", json={"client_id": cid, "regimen_id": IDS["b_reg"],
                                        "taken_at": "2026-09-08T08:00", "tz": "UTC"})
    check("the same client_id from another person is their own dose, never A's",
          r.status_code == 201 and r.json()["dose"]["id"] != IDS["dose1"] and NOTE not in r.text, r.text)
    # HUD-149: the export is the caller's rows only, in every shape.
    for q in ({"format": "json"}, {"format": "csv", "part": "doses"}, {"format": "csv", "part": "regimens"},
              {"format": "csv", "part": "symptoms"}):
        rb_, ra_ = B.get("/api/glp1/export", params=q), A.get("/api/glp1/export", params=q)
        check(f"export {q}: 200, no-store, B sees none of A's note or drugs",
              rb_.status_code == 200 and rb_.headers.get("cache-control") == "no-store"
              and NOTE not in rb_.text and "ozempic" not in rb_.text.lower(), (rb_.status_code, rb_.text[:200]))
        check(f"export {q}: A's own has A's rows", ra_.status_code == 200 and (len(ra_.text.strip().splitlines()) > 1
                                                                         or q["format"] == "json"), ra_.text[:200])
    ra_ = A.get("/api/glp1/export")
    check("export json: attachment named glp1.json, A's dose note present, no client_id",
          'filename="glp1.json"' in ra_.headers.get("content-disposition", "") and NOTE in ra_.text
          and "client_id" not in ra_.text and "user_id" not in ra_.text, ra_.text[:200])
    for q in ({"format": "xml"}, {"format": "csv", "part": "bogus"}):
        r = A.get("/api/glp1/export", params=q)
        check(f"export {q}: 400 invalid_export", r.status_code == 400 and r.json().get("code") == "invalid_export",
              r.text)


def test_mcp_tools():
    import asyncio
    import dna_server as D
    import backend.routers.mcp as M
    D.DATABASE_URL = DB_URL
    D._pg_conn = None
    ACT = __import__("backend.services.activation", fromlist=["x"])
    ACT.record_call = lambda *a, **k: None

    def tools(uid, email):
        out = asyncio.run(M.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, email, uid))
        return {t["name"] for t in out["result"]["tools"]}

    def call(uid, email, name, args):
        out = asyncio.run(M.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                            "params": {"name": name, "arguments": args}}, email, uid))
        return out

    check("on: tools/list has the two", {"get_glp1", "log_glp1"} <= tools(A_ID, A_EMAIL))
    D.set_caller_email(A_EMAIL, A_ID)
    log = json.loads(D.get_glp1_log("2026-08-01", "2026-09-30"))
    check("get_glp1_log: A's regimens and doses", {r["id"] for r in log["regimens"]} >= {IDS["oz1"], IDS["oz2"]}
          and IDS["b_reg"] not in {r["id"] for r in log["regimens"]} and "prompts" not in log, list(log))
    out = json.loads(D.log_glp1_dose(regimen_id=IDS["oz2"], taken_at="2026-09-21T09:00:00", tz="UTC",
                                     client_id="8c0f4b8e-0d4e-4bb0-9a0a-0f5c4b1d2e3f"))
    again = json.loads(D.log_glp1_dose(regimen_id=IDS["oz2"], taken_at="2026-09-21T09:00:00", tz="UTC",
                                       client_id="8c0f4b8e-0d4e-4bb0-9a0a-0f5c4b1d2e3f"))
    check("log_glp1_dose logs once for one client_id", out["created"] is True and again["created"] is False
          and out["dose"]["id"] == again["dose"]["id"], (out, again))
    out = D.log_glp1_symptom("headache", 2, "2026-09-21")
    check("log_glp1_symptom saves", json.loads(out)["saved"] is True
          and sql("SELECT severity FROM glp1_symptoms WHERE user_id = %s AND symptom = 'headache'", (A_ID,)) == [(2,)])
    check("log_glp1_symptom refuses severity 5", D.log_glp1_symptom("headache", 5).startswith("Error"))
    D.set_caller_email(B_EMAIL, B_ID)
    out = D.log_glp1_dose(regimen_id=IDS["oz2"], taken_at="2026-09-22T09:00:00", tz="UTC")
    check("B can't log against A's regimen over MCP", out.startswith("Error: no such regimen"), out)
    log = json.loads(D.get_glp1_log("2026-08-01", "2026-09-30"))
    check("B's get_glp1_log has none of A's rows", [r["id"] for r in log["regimens"]] == [IDS["b_reg"]]
          and NOTE not in json.dumps(log) and all(d["regimen_id"] == IDS["b_reg"] for d in log["doses"]), log)
    _set(B, False)
    check("off: tools/list leaves them out", not {"get_glp1", "log_glp1"} & tools(B_ID, B_EMAIL))
    out = call(B_ID, B_EMAIL, "get_glp1", {})
    check("off: tools/call refuses", out.get("error", {}).get("code") == -32601, out)
    D.set_caller_email(B_EMAIL, B_ID)
    check("off: the tool itself refuses", D.get_glp1_log().startswith("Error: Unknown tool"))
    _set(B, True)
    out = call(A_ID, A_EMAIL, "get_glp1", {"start_date": "2026-09-01", "end_date": "2026-09-30"})
    check("on: tools/call answers", "result" in out, out)


def test_off_then_on_restores():
    def snapshot():
        j = A.get("/api/glp1").json()
        return json.dumps({k: j[k] for k in ("regimens", "doses", "symptoms", "context")}, sort_keys=True)
    before = snapshot()
    rows = {t: sql(f"SELECT row_to_json(x)::text FROM {t} x WHERE user_id = %s ORDER BY id", (A_ID,))
            for t in ("glp1_regimens", "glp1_doses", "glp1_symptoms", "glp1_context")}
    _set(A, False)
    check("off: 404", A.get("/api/glp1").status_code == 404)
    check("off keeps the rows", all(sql(f"SELECT row_to_json(x)::text FROM {t} x WHERE user_id = %s ORDER BY id",
                                        (A_ID,)) == v for t, v in rows.items()))
    _set(A, True)
    check("on again: the same data, unchanged", snapshot() == before)


def test_export_delete_and_account_deletion():
    from backend.services import account_data as AD
    with conn_ctx() as c:
        cat = AD.read_catalog(c)
        dest = TMP / "export.zip"
        AD.write_export(c, A_ID, str(dest), cat)
    z = zipfile.ZipFile(dest)
    names = z.namelist()
    for t in ("glp1_regimens", "glp1_doses", "glp1_symptoms", "glp1_context"):
        check(f"export has {t}", f"tables/{t}.csv" in names, [n for n in names if "glp1" in n])
    check("the export has A's note and none of B's rows",
          NOTE in z.read("tables/glp1_doses.csv").decode()
          and "mounjaro" not in z.read("tables/glp1_regimens.csv").decode())
    A.put("/api/glp1/context", json={"insulin_or_sulfonylurea": True})
    r = A.delete("/api/glp1")
    check("DELETE /api/glp1 is 204", r.status_code == 204, r.text)
    for t in ("glp1_regimens", "glp1_doses", "glp1_symptoms", "glp1_context"):
        check(f"DELETE /api/glp1 emptied A's {t}", sql(f"SELECT count(*) FROM {t} WHERE user_id = %s",
                                                       (A_ID,))[0][0] == 0)
    check("…and left B's", sql("SELECT count(*) FROM glp1_regimens WHERE user_id = %s", (B_ID,))[0][0] == 1)
    check("…and the preference", A.get("/api/preferences").json()["glp1.enabled"] is True)
    B.put(f"/api/glp1/symptoms/2026-09-02", json={"symptoms": {"nausea": 1}})
    B.put("/api/glp1/context", json={"insulin_or_sulfonylurea": True})
    with conn_ctx() as c:
        did = AD.request_deletion(c, B_ID)
    fx = AD.Effects(revoke_provider=lambda *a: "skipped", disconnect_tenant=lambda u: "ok",
                    drop_reader_role=lambda u: "ok", delete_analytics_person=lambda d: "ok",
                    refresh_views=lambda: {}, alert=lambda m: None, notify=False)
    AD.run_deletion(conn_ctx, did, fx)
    for t in ("glp1_regimens", "glp1_doses", "glp1_symptoms", "glp1_context"):
        check(f"account deletion emptied B's {t}", sql(f"SELECT count(*) FROM {t} WHERE user_id = %s",
                                                       (B_ID,))[0][0] == 0)


def test_no_text_in_logs_and_no_events():
    blob = "\n".join(LOGS)
    check("no note, custom name or symptom text in any log line",
          NOTE not in blob and NAME not in blob and "abdominal_pain" not in blob and "thigh_right" not in blob,
          [l for l in LOGS if NOTE in l or NAME in l][:3])
    check("logs were captured (the check is not vacuous)", len(LOGS) > 20, len(LOGS))
    check("no log line records that someone created a regimen, logged a dose or deleted data (S2)",
          not any(l.startswith("glp1: user") and "failed" not in l for l in LOGS),
          [l for l in LOGS if l.startswith("glp1:")][:3])
    gl = [e for e in EVENTS if "glp" in json.dumps(e, default=str).lower()
          or NOTE in json.dumps(e, default=str)]
    check("no analytics event mentions GLP-1 or carries logged text", not gl, gl[:3])
    other = [e for e in EVENTS if e[1] != "$mcp_tools_list"]
    check("no analytics event at all from the toggle, the GLP-1 API or a GLP-1 tool call, refused or not (S1)",
          not other, other[:3])


def _run():
    global A, B
    _reset()
    try:
        print("bootstrap")
        _bootstrap()
        _seed()
        _setup()
        A, B = _client(A_ID, A_EMAIL), _client(B_ID, B_EMAIL)
        for name in ("test_off_by_default", "test_regimens_warnings_units", "test_doses_dates_and_double_tap",
                     "test_symptoms_prompts_context", "test_series", "test_tenancy", "test_mcp_tools",
                     "test_off_then_on_restores", "test_export_delete_and_account_deletion",
                     "test_no_text_in_logs_and_no_events"):
            print(f"\n{name}")
            try:
                globals()[name]()
            except Exception as e:  # noqa: BLE001 — a crash is a failure
                import traceback
                traceback.print_exc()
                check(f"{name} raised", False, repr(e))
    finally:
        try:
            from backend import database
            if database._pool is not None:
                database._pool.closeall()
                database._pool = None
        except Exception:  # noqa: BLE001
            pass
        try:
            import dna_server as D
            if D._pg_conn is not None:
                D._pg_conn.close()
        except Exception:  # noqa: BLE001
            pass
        _drop()
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
