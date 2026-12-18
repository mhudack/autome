#!/usr/bin/env python3
"""The weekly digest on a real Postgres (HUD-43).

The SQL only means something against the real schema, so this runs against a
throwaway database bootstrapped from the code (backend/database.py and every
migration), with synthetic people only:

  gather      the 7 days ending yesterday against the 7 before, per person; a
              person with one metric or none gets nothing; person B's rows
              never reach person A's facts
  sentences   the facts turn into the fixed sentences, with the change
  run         one email per person per week (a second pass queues nothing), to
              the account's own address, with the one-click unsubscribe
              headers; an agent and an opted-out person are never candidates
  address     enqueue refuses any address but the account's own
  send time   an address changed, or the digest turned off, after queueing:
              dropped, body cleared
  opt-out     the email's unsubscribe turns the preference off; Settings
              turning it on lifts the unsubscribe
  send now    an operator's own account, queued again each time

`DIGEST_TEST_DATABASE_URL` names a superuser login on a local throwaway
cluster (CI: the `rls` job's postgres service). It creates and drops one
database, `hh_digest_test`. Unset under ./scripts/test.sh
(FULLDNA_TEST_SUITE=1) it reports and exits 0; unset anywhere else it fails.
"""

from __future__ import annotations

import io
import os
import sys
import tempfile
from contextlib import contextmanager
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

URL = os.environ.get("DIGEST_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs DIGEST_TEST_DATABASE_URL; run in CI (tests.yml job 'rls')")
        sys.exit(0)
    print("FAIL: DIGEST_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres; "
          "see the top of this file. (Under ./scripts/test.sh it reports and exits 0.)")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_digest_test"
_dsn = parse_dsn(URL)
if _dsn.get("host", "") not in ("localhost", "127.0.0.1", "::1") or \
        _dsn.get("hostaddr") not in (None, "127.0.0.1", "::1"):
    sys.exit("FAIL: DIGEST_TEST_DATABASE_URL must be a local throwaway cluster.")
for _var in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
    if os.environ.get(_var):
        sys.exit(f"FAIL: {_var} is set; unset it so the URL alone decides where this connects.")
DB_URL = (f"postgresql://{_dsn.get('user', 'postgres')}"
          + (f":{_dsn['password']}" if _dsn.get("password") else "")
          + f"@{_dsn.get('host')}:{_dsn.get('port', '5432')}/{TEST_DB}")

TMP = Path(tempfile.mkdtemp(prefix="digest_pg_test_"))
os.environ["DATABASE_URL"] = DB_URL
os.environ.setdefault("JWT_SECRET_KEY", "digest-test")
os.environ["EMAIL_KICK"] = "0"
os.environ.pop("FRONTEND_URL", None)
os.environ.pop("EMAIL_SITE_URL", None)
os.environ.pop("POSTHOG_ENABLED", None)

A_ID, B_ID, OP_ID = 1001, 1002, 1003
A_EMAIL, B_EMAIL, OP_EMAIL = "a@support.test", "b@support.test", "op@support.test"
SENTINEL = "SENTINEL-7f3a ferritin 12 not 120 BRCA1 metformin"

A_ID, B_ID, C_ID, AGENT_ID = 2001, 2002, 2003, 2004
A_EMAIL, B_EMAIL, C_EMAIL = "a@digest.test", "b@digest.test", "c@digest.test"
TODAY = date(2026, 10, 26)          # a Monday: the window is Oct 19-25, the prior Oct 12-18

failures: list[str] = []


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
    c = _admin()
    c.cursor().execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    c.close()


def _bootstrap():
    import contextlib
    from backend import database
    log = io.StringIO()
    with contextlib.redirect_stdout(log):
        database._get_pool()
    bad = [l for l in log.getvalue().splitlines() if "failed" in l.lower()]
    check("schema and migrations bootstrap", not bad, bad)


def wrapped():
    from backend.database import ConnectionWrapper
    raw = psycopg2.connect(DB_URL)

    class W(ConnectionWrapper):
        def close(self):
            raw.close()
    return W(raw)


@contextmanager
def conn_ctx():
    c = wrapped()
    try:
        yield c
    finally:
        c.close()


def sql(q, params=None, fetch=True):
    c = psycopg2.connect(DB_URL)
    c.autocommit = True
    cur = c.cursor()
    cur.execute(q, params)
    out = cur.fetchall() if fetch and cur.description else None
    c.close()
    return out


def code_of(fn, *a, **kw):
    from backend.services.support import SupportError
    try:
        fn(*a, **kw)
        return None
    except SupportError as e:
        return e.code




# ─── Fixtures ─────────────────────────────────────────────────────────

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
    c = _admin()
    c.cursor().execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    c.close()


def sql(q, params=None, fetch=True):
    c = psycopg2.connect(DB_URL)
    c.autocommit = True
    cur = c.cursor()
    cur.execute(q, params)
    out = cur.fetchall() if fetch and cur.description else None
    c.close()
    return out


def _bootstrap():
    import contextlib
    from backend import database
    log = io.StringIO()
    with contextlib.redirect_stdout(log):
        database._get_pool()
    bad = [l for l in log.getvalue().splitlines() if "failed" in l.lower()]
    check("schema and migrations bootstrap", not bad, bad)


def _digest_router():
    """routers.digest, its clock pinned to TODAY. Send-now reads the real
    date, and the seeded week is fixed: from Oct 27 2026 every send-now here
    found "not enough data" and five checks failed on an unchanged main."""
    from datetime import datetime as _dt, timezone as _tz
    from backend.routers import digest as D

    class _Pinned(_dt):
        @classmethod
        def now(cls, tz=None):
            # TODAY's date at the real time of day: send-now's dedupe key is
            # the timestamp, so each call must still be a different instant.
            return _dt.combine(TODAY, _dt.now(_tz.utc).timetz())
    D.datetime = _Pinned
    return D


def _seed_person(uid: int, sleep_only: bool = False):
    """A synthetic week. Window Oct 19-25, prior Oct 12-18. Sleep: 7.5 h
    except 6 h on Oct 20, 21 and 23 (the nights after alcohol on Oct 19, 20
    and 22); HRV 50 both weeks; steps 8000 vs 10000; 3 workouts; 2000 kcal and
    100 mg caffeine a day, 7 drinks; weight 80 kg vs 82 kg."""
    short = {"2026-10-20", "2026-10-21", "2026-10-23"}
    for d in range(12, 26):
        day = f"2026-10-{d:02d}"
        hours = 6 if day in short else 7.5
        sql("INSERT INTO oura_sleep_sessions (id, user_id, day, type, total_sleep_duration, average_hrv, "
            "lowest_heart_rate) VALUES (%s, %s, %s, 'long_sleep', %s, 50, 52)",
            (f"s-{uid}-{d}", uid, day, int(hours * 3600)), fetch=False)
        if sleep_only:
            continue
        sql("INSERT INTO oura_daily_activity (id, user_id, day, steps) VALUES (%s, %s, %s, %s)",
            (f"a-{uid}-{d}", uid, day, 8000 if d >= 19 else 10000), fetch=False)
        sql("INSERT INTO food_log (user_id, log_date, meal, food_name, calories, caffeine, alcohol_drinks) "
            "VALUES (%s, %s, 'dinner', 'dinner', 2000, 100, %s)",
            (uid, day, {19: 2, 20: 2, 22: 3}.get(d, 0)), fetch=False)
    # Poisoned rows just outside the window (Oct 11, before the prior week, and
    # Oct 26, today): none of them may move any figure.
    for d in (11, 26):
        day = f"2026-10-{d:02d}"
        sql("INSERT INTO oura_sleep_sessions (id, user_id, day, type, total_sleep_duration, average_hrv, "
            "lowest_heart_rate) VALUES (%s, %s, %s, 'long_sleep', 7200, 5, 99)", (f"x-{uid}-{d}", uid, day), fetch=False)
        if sleep_only:
            continue
        sql("INSERT INTO oura_daily_activity (id, user_id, day, steps) VALUES (%s, %s, %s, 99999)",
            (f"xa-{uid}-{d}", uid, day), fetch=False)
        sql("INSERT INTO food_log (user_id, log_date, meal, food_name, calories, caffeine, alcohol_drinks) "
            "VALUES (%s, %s, 'dinner', 'dinner', 5000, 900, 9)", (uid, day), fetch=False)
        sql("INSERT INTO oura_workouts (id, user_id, day, activity) VALUES (%s, %s, %s, 'run')",
            (f"xw-{uid}-{d}", uid, day), fetch=False)
        sql("INSERT INTO withings_measurements (user_id, grpid, date, timestamp, weight) VALUES (%s, %s, %s, %s, 150)",
            (uid, uid * 10 + d, day, day + "T07:00:00"), fetch=False)
    if sleep_only:
        return
    for d in (20, 22, 24):
        sql("INSERT INTO oura_workouts (id, user_id, day, activity) VALUES (%s, %s, %s, 'run')",
            (f"w-{uid}-{d}", uid, f"2026-10-{d:02d}"), fetch=False)
    for gid, d, kg in ((uid * 10 + 1, "2026-10-24", 80.0), (uid * 10 + 2, "2026-10-14", 82.0)):
        sql("INSERT INTO withings_measurements (user_id, grpid, date, timestamp, weight) VALUES (%s, %s, %s, %s, %s)",
            (uid, gid, d, d + "T07:00:00", kg), fetch=False)


def _seed():
    for uid, email, kind in ((A_ID, A_EMAIL, "person"), (B_ID, B_EMAIL, "person"), (C_ID, C_EMAIL, "person"),
                             (AGENT_ID, "agent-digest-test@agents.invalid", "agent")):
        sql("INSERT INTO users (id, email, kind, slug) VALUES (%s, %s, %s, %s)",
            (uid, email, kind, "digest-test" if kind == "agent" else None), fetch=False)
    _seed_person(A_ID)
    _seed_person(B_ID, sleep_only=True)
    _seed_person(C_ID)
    _seed_person(AGENT_ID)
    sql("INSERT INTO user_preferences (user_id, key, value) VALUES (%s, 'digest.enabled', 'false'::jsonb)",
        (C_ID,), fetch=False)


@contextmanager
def conn_ctx():
    from backend.database import get_db_context
    with get_db_context() as c:
        yield c


def _by_metric(facts):
    return {f["metric"]: f for f in facts}


# ─── Tests ────────────────────────────────────────────────────────────

def test_gather_and_sentences():
    from backend.services import weekly_digest as W
    with conn_ctx() as c:
        facts = W.gather(c, A_ID, TODAY)
        none = W.gather(c, B_ID, TODAY)
    m = _by_metric(facts)
    check("A: every metric is there, the weight in kg (no address: metric)",
          set(m) == (set(W.METRICS) - W.WEIGHTS) | {"weight_kg", W.CROSS}, sorted(m))
    check("A: sleep 6.9 h against 7.5 h", abs(m["sleep_hours"]["value"] - 6.857) < 0.01
          and m["sleep_hours"]["prior"] == 7.5, m["sleep_hours"])
    check("A: steps 8000 against 10000", m["steps"]["value"] == 8000 and m["steps"]["prior"] == 10000)
    check("A: 3 workouts, no prior", m["workouts"]["value"] == 3 and "prior" not in m["workouts"])
    check("A: 7 drinks, 2000 kcal over 7 days, 100 mg over 7 days (no decoy day counted)",
          m["alcohol_drinks"]["value"] == 7 and m["calories"] == {"metric": "calories", "value": 2000, "prior": 2000, "days": 7}
          and m["caffeine_mg"]["value"] == 100 and m["caffeine_mg"]["days"] == 7, (m["alcohol_drinks"], m["calories"]))
    check("A: the decoys outside the window moved nothing", m["steps"]["value"] == 8000 and m["steps"]["prior"] == 10000
          and m["workouts"]["value"] == 3 and m["hrv"]["value"] == 50 and m["resting_hr"]["value"] == 52)
    check("A: weight in kg", m["weight_kg"]["value"] == 80.0 and m["weight_kg"]["prior"] == 82.0, m["weight_kg"])
    x = m[W.CROSS]
    check("A: sleep after alcohol 6.0 h (3 nights), otherwise 7.5 h (4 nights); the Oct 26 session is not used",
          (x["with"], x["without"], x["nights_with"], x["nights_without"]) == (6.0, 7.5, 3, 4), x)
    W.check_facts(facts)
    check("A: the facts pass the kind's own check", True)
    lines = [W.sentence(f) for f in facts]
    check("sentence: sleep with its change", "Sleep averaged 6.9 hours a night, down 9% from the week before." in lines, lines)
    check("sentence: HRV the same", "Overnight HRV averaged 50 ms, the same as the week before." in lines, lines)
    check("sentence: steps down 20%", "You averaged 8,000 steps a day, down 20% from the week before." in lines, lines)
    check("sentence: weight as a difference",
          "Your last weigh-in was 80.0 kg, down 2.0 kg from the week before." in lines, lines)
    check("sentence: the food average says how many days",
          "Your logged food averaged 2,000 calories on the 7 days you logged it, the same as the week before." in lines, lines)
    check("sentence: the alcohol and sleep comparison",
          "Sleep averaged 6.0 hours after 3 nights with alcohol logged and 7.5 hours after 4 nights without." in lines, lines)
    check("B: one metric is not a digest", none == [], none)


def test_weight_in_the_persons_units():
    """HUD-425: units.body_weight, or a US address, picks the weigh-in's unit."""
    from backend.services import weekly_digest as W

    def weight_line(uid):
        with conn_ctx() as c:
            facts = W.gather(c, uid, TODAY)
        W.check_facts(facts)
        found = [f for f in facts if f["metric"] in W.WEIGHTS]
        return found, [W.sentence(f) for f in found]

    try:
        for unit, metric, want in (
                ("lb", "weight_lb", "Your last weigh-in was 176.4 lb, down 4.4 lb from the week before."),
                ("st", "weight_st", "Your last weigh-in was 12 st 8 lb, down 4.4 lb from the week before."),
                ("kg", "weight_kg", "Your last weigh-in was 80.0 kg, down 2.0 kg from the week before.")):
            sql("DELETE FROM user_preferences WHERE user_id = %s AND key = 'units.body_weight'", (A_ID,), fetch=False)
            sql("INSERT INTO user_preferences (user_id, key, value) VALUES (%s, 'units.body_weight', %s::jsonb)",
                (A_ID, f'"{unit}"'), fetch=False)
            found, lines = weight_line(A_ID)
            check(f"{unit}: one weight fact, {metric}", [f["metric"] for f in found] == [metric], found)
            check(f"{unit}: the sentence", lines == [want], lines)
        sql("DELETE FROM user_preferences WHERE user_id = %s AND key = 'units.body_weight'", (A_ID,), fetch=False)
        sql("INSERT INTO user_addresses (user_id, label, address, postcode, timezone, is_primary) VALUES "
            "(%s, 'Home', '1 Main St, Springfield, IL 62701', NULL, 'America/Chicago', TRUE)", (A_ID,), fetch=False)
        found, lines = weight_line(A_ID)
        check("US address, nothing chosen: pounds", [f["metric"] for f in found] == ["weight_lb"], found)
    finally:
        sql("DELETE FROM user_preferences WHERE user_id = %s AND key = 'units.body_weight'", (A_ID,), fetch=False)
        sql("DELETE FROM user_addresses WHERE user_id = %s", (A_ID,), fetch=False)


def test_run_sends_once_per_week():
    from backend.services import weekly_digest as W
    pushed = []
    first = W.run(today=TODAY, notify_fn=lambda uid, kind: pushed.append((uid, kind)))
    check("first pass: A queued, B has too little", first == {"people": 2, "queued": 1, "skipped": 1, "errors": 0}, first)
    check("a push to A only, with the weekly_digest kind", pushed == [(A_ID, "weekly_digest")], pushed)
    rows = sql("SELECT user_id, to_address, status, subject, headers, text, html, dedupe_key FROM email_outbox "
               "WHERE kind = 'weekly_digest' ORDER BY id")
    check("one email, to A's own address, pending", len(rows) == 1 and rows[0][0] == A_ID
          and rows[0][1] == A_EMAIL and rows[0][2] == "pending", rows)
    uid, to, status, subject, headers, text, html, key = rows[0]
    check("the subject carries no numbers", subject == "Your week in Autome", subject)
    check("the body has A's numbers", "Sleep averaged 6.9 hours a night" in text and "8,000 steps" in text, text)
    check("one-click unsubscribe headers", "List-Unsubscribe" in headers
          and headers.get("List-Unsubscribe-Post") == "List-Unsubscribe=One-Click", headers)
    golden = ("Oct 19 to Oct 25, from your own data:\n\n"
              "- Sleep averaged 6.9 hours a night, down 9% from the week before.\n"
              "- Overnight HRV averaged 50 ms, the same as the week before.\n"
              "- Lowest overnight heart rate averaged 52 bpm, the same as the week before.\n"
              "- You averaged 8,000 steps a day, down 20% from the week before.\n"
              "- You logged 3 workouts.\n"
              "- Your logged food averaged 2,000 calories on the 7 days you logged it, the same as the week before.\n"
              "- You logged 7 alcoholic drinks.\n"
              "- Caffeine averaged 100 mg on the 7 days you logged it, the same as the week before.\n"
              "- Your last weigh-in was 80.0 kg, down 2.0 kg from the week before.\n"
              "- Sleep averaged 6.0 hours after 3 nights with alcohol logged and 7.5 hours after 4 nights without.\n\n"
              "See it in Autome:\nhttps://example.com\n\nAutome\n\n"
              "Turn off the weekly digest in Settings, or unsubscribe:\n")
    check("golden copy: the whole text for the seeded synthetic person", text.startswith(golden)
          and text[len(golden):].startswith("https://example.com/api/mail/unsubscribe?a="), text)
    check("deduped per person per week", key == f"weekly_digest:{A_ID}:2026-10-25", key)
    ledger = sql("SELECT user_id, channels FROM notification_sends WHERE kind = 'weekly_digest' ORDER BY user_id")
    check("ledger: A email, B none", ledger == [(A_ID, "email"), (B_ID, "none")], ledger)
    second = W.run(today=TODAY, notify_fn=lambda *a: pushed.append(a))
    check("second pass the same week queues nothing", second["queued"] == 0 and second["skipped"] == 2, second)
    check("still one email, one push", sql("SELECT count(*) FROM email_outbox WHERE kind = 'weekly_digest'")[0][0] == 1
          and len(pushed) == 1)
    nxt = W.run(today=date(2026, 11, 9), notify_fn=lambda *a: None)
    check("the next week is a new pass (no data in its window here)", nxt["queued"] == 0 and nxt["skipped"] == 2, nxt)
    people = {r[0] for r in sql("SELECT user_id FROM notification_sends WHERE kind = 'weekly_digest'")}
    check("an opted-out person and an agent never reach the ledger", C_ID not in people and AGENT_ID not in people, people)


def test_enqueue_is_the_accounts_own_address_only():
    from backend.services import weekly_digest as W
    from backend.services.mail import enqueue
    facts = [{"metric": "steps", "value": 1}]
    with conn_ctx() as c:
        for label, to, uid in (("another person's address", B_EMAIL, A_ID), ("no account", A_EMAIL, None),
                               ("an unknown account", A_EMAIL, 999999)):
            try:
                enqueue(c, "weekly_digest", to, context={"facts": facts, "period": "Oct 19 to Oct 25"}, dedupe_key=f"x:{label}", user_id=uid)
                check(f"enqueue refuses {label}", False)
            except ValueError as e:
                check(f"enqueue refuses {label}", "own address" in str(e), str(e))
            c.rollback()
        try:
            enqueue(c, "weekly_digest", A_EMAIL, context={"facts": facts, "period": "Oct 19 to Oct 25"}, dedupe_key="x:agent", user_id=AGENT_ID)
            check("enqueue refuses an agent", False)
        except ValueError:
            check("enqueue refuses an agent", True)
        c.rollback()
        q = enqueue(c, "weekly_digest", A_EMAIL.upper(), context={"facts": facts, "period": "Oct 19 to Oct 25"}, dedupe_key="x:own", user_id=A_ID)
        check("enqueue accepts the account's own address (case aside)", q is not None and q.will_send)
        c.rollback()


def _claim(row_id):
    sql("UPDATE email_outbox SET status = 'sending', attempts = attempts + 1, send_started_at = NULL WHERE id = %s",
        (row_id,), fetch=False)
    r = sql("SELECT id, kind, to_address, user_id, attempts, dedupe_key FROM email_outbox WHERE id = %s", (row_id,))[0]
    return dict(zip(("id", "kind", "to_address", "user_id", "attempts", "dedupe_key"), r))


def test_recheck_before_send():
    D = _digest_router()
    from backend.services import weekly_digest as W

    def queue():
        D._send_now(A_ID)
        return sql("SELECT max(id) FROM email_outbox WHERE kind = 'weekly_digest'")[0][0]

    rid = queue()
    with conn_ctx() as c:
        check("still opted in and the address matches: sends", W.recheck_before_send(c, _claim(rid)) is None)
    rid = queue()
    sql("INSERT INTO user_preferences (user_id, key, value) VALUES (%s, 'digest.enabled', 'false'::jsonb) "
        "ON CONFLICT (user_id, key) DO UPDATE SET value = 'false'::jsonb", (A_ID,), fetch=False)
    with conn_ctx() as c:
        got = W.recheck_before_send(c, _claim(rid))
    check("turned off after queueing: dropped", got == {"drop": "digest turned off"}, got)
    body = sql("SELECT html, text FROM email_outbox WHERE id = %s", (rid,))[0]
    check("and the body is cleared", body == ("", ""), body)
    sql("DELETE FROM user_preferences WHERE user_id = %s AND key = 'digest.enabled'", (A_ID,), fetch=False)
    rid = queue()
    sql("UPDATE users SET email = 'moved@digest.test' WHERE id = %s", (A_ID,), fetch=False)
    with conn_ctx() as c:
        got = W.recheck_before_send(c, _claim(rid))
    check("address changed after queueing: dropped", got == {"drop": "address is no longer the account's own"}, got)
    check("and the body is cleared (address)", sql("SELECT html, text FROM email_outbox WHERE id = %s", (rid,))[0] == ("", ""))
    sql("UPDATE users SET email = %s WHERE id = %s", (A_EMAIL, A_ID), fetch=False)
    rid = queue()
    row = _claim(rid)
    row["user_id"] = None
    with conn_ctx() as c:
        check("no account on the row: dropped", W.recheck_before_send(c, row) == {"drop": "no account"})


def test_dispatcher_honors_the_recheck():
    """Through dispatcher.send_one with a provider that records sends."""
    D = _digest_router()
    from backend.services.mail import dispatcher as X
    sent = []

    class P:
        name = "test"

        def send(self, msg):
            sent.append(msg)
            raise AssertionError("a dropped digest must not reach the provider")
    D._send_now(A_ID)
    rid = sql("SELECT max(id) FROM email_outbox WHERE kind = 'weekly_digest'")[0][0]
    sql("INSERT INTO user_preferences (user_id, key, value) VALUES (%s, 'digest.enabled', 'false'::jsonb) "
        "ON CONFLICT (user_id, key) DO UPDATE SET value = 'false'::jsonb", (A_ID,), fetch=False)
    with conn_ctx() as c:
        row = X.claim(c, 50)
        mine = [r for r in row if r["id"] == rid]
        d = X.send_one(c, P(), mine[0]) if mine else None
        c.commit()
    check("the dispatcher suppresses a digest turned off", d is not None and d.status == "suppressed" and not sent, (d, sent))
    st = sql("SELECT status FROM email_outbox WHERE id = %s", (rid,))[0][0]
    check("and the row is suppressed", st == "suppressed", st)
    sql("DELETE FROM user_preferences WHERE user_id = %s AND key = 'digest.enabled'", (A_ID,), fetch=False)


def test_opt_out_both_ways():
    from types import SimpleNamespace
    from fastapi import HTTPException
    from backend.routers import preferences as P
    from backend.services import weekly_digest as W
    from backend.services.mail import unsubscribe as U
    with conn_ctx() as c:
        U.record(c, A_EMAIL, "digest")
        c.commit()
        check("the unsubscribe link turns the preference off, for the push too", not W.enabled(c, A_ID))
        check("and records the address", c.execute("SELECT 1 FROM email_preferences WHERE address = %s AND category = 'digest'",
                                                 (A_EMAIL,)).fetchone() is not None)
        check("an opted-out person is no candidate", A_ID not in W.candidates(c))
    P.set_preferences(P.PreferenceUpdate(values={"digest.enabled": True}), user=SimpleNamespace(user_id=A_ID))
    with conn_ctx() as c:
        check("Settings turning it on lifts both", W.enabled(c, A_ID) and c.execute(
            "SELECT 1 FROM email_preferences WHERE address = %s AND category = 'digest'", (A_EMAIL,)).fetchone() is None)
        check("and A is a candidate again", A_ID in W.candidates(c))
    P.set_preferences(P.PreferenceUpdate(values={"digest.enabled": False}), user=SimpleNamespace(user_id=A_ID))
    with conn_ctx() as c:
        check("Settings turning it off stops the digest", not W.enabled(c, A_ID) and A_ID not in W.candidates(c))
    try:
        P.set_preferences(P.PreferenceUpdate(values={"digest.enabled": "yes"}), user=SimpleNamespace(user_id=A_ID))
        check("a non-boolean is refused", False)
    except HTTPException as e:
        check("a non-boolean is refused", e.status_code == 400)
    P.set_preferences(P.PreferenceUpdate(values={"digest.enabled": True}), user=SimpleNamespace(user_id=A_ID))


def test_send_now_is_own_account_and_repeatable():
    D = _digest_router()
    before = sql("SELECT count(*) FROM email_outbox WHERE kind = 'weekly_digest' AND user_id = %s", (A_ID,))[0][0]
    one, two = D._send_now(A_ID), D._send_now(A_ID)
    after = sql("SELECT count(*) FROM email_outbox WHERE kind = 'weekly_digest' AND user_id = %s", (A_ID,))[0][0]
    check("send now queues each time, without any numbers in the reply", one == {"queued": True, "will_send": True}
          and two == one and after == before + 2, (one, two, before, after))
    import inspect
    dep = inspect.signature(D.digest_send_now).parameters["user"].default
    check("the send-now door requires an operator", dep.dependency.__name__ == "require_operator")
    src = inspect.getsource(D.cron_digest_run)
    check("the weekly door requires the cron caller", "_cron_caller(request)" in src)


def test_a_suppressed_digest_keeps_no_copy_of_the_numbers():
    D = _digest_router()
    from backend.services.mail import dispatcher as X
    sql("INSERT INTO email_suppressions (address, reason, source) VALUES (%s, 'hard_bounce', 'test')", (A_EMAIL,), fetch=False)
    out = D._send_now(A_ID)
    rid = sql("SELECT max(id) FROM email_outbox WHERE kind = 'weekly_digest'")[0][0]
    row = sql("SELECT status, html, text FROM email_outbox WHERE id = %s", (rid,))[0]
    check("suppressed at enqueue: status suppressed, empty body", out["queued"] and row == ("suppressed", "", ""), row)
    sql("DELETE FROM email_suppressions WHERE address = %s", (A_EMAIL,), fetch=False)
    D._send_now(A_ID)
    rid = sql("SELECT max(id) FROM email_outbox WHERE kind = 'weekly_digest'")[0][0]
    sql("INSERT INTO email_suppressions (address, reason, source) VALUES (%s, 'complaint', 'test')", (A_EMAIL,), fetch=False)

    class P:
        name = "test"

        def send(self, msg):
            raise AssertionError("a suppressed digest must not reach the provider")
    with conn_ctx() as c:
        mine = [r for r in X.claim(c, 50) if r["id"] == rid]
        d = X.send_one(c, P(), mine[0])
        c.commit()
    row = sql("SELECT status, html, text FROM email_outbox WHERE id = %s", (rid,))[0]
    check("suppressed after queueing: dropped with an empty body", d.status == "suppressed" and row == ("suppressed", "", ""), row)
    sql("DELETE FROM email_suppressions WHERE address = %s", (A_EMAIL,), fetch=False)


def test_send_now_says_why_when_it_queues_nothing():
    D = _digest_router()
    sql("INSERT INTO user_preferences (user_id, key, value) VALUES (%s, 'digest.enabled', 'false'::jsonb) "
        "ON CONFLICT (user_id, key) DO UPDATE SET value = 'false'::jsonb", (A_ID,), fetch=False)
    check("turned off: nothing queued, and it says so", D._send_now(A_ID) == {"queued": False, "reason": "turned off"})
    sql("DELETE FROM user_preferences WHERE user_id = %s AND key = 'digest.enabled'", (A_ID,), fetch=False)
    check("no data: nothing queued, and it says so", D._send_now(B_ID) == {"queued": False, "reason": "not enough data"})


def test_a_count_that_fell_to_nothing_is_said_as_zero():
    from backend.services import weekly_digest as W
    D_ID = 2005
    sql("INSERT INTO users (id, email, kind) VALUES (%s, 'd@digest.test', 'person')", (D_ID,), fetch=False)
    # Prior week: 3 workouts and 5 drinks (with food logged); this week: steps and food only.
    for d in range(12, 26):
        sql("INSERT INTO oura_daily_activity (id, user_id, day, steps) VALUES (%s, %s, %s, 9000)",
            (f"da-{d}", D_ID, f"2026-10-{d:02d}"), fetch=False)
        sql("INSERT INTO food_log (user_id, log_date, meal, food_name, calories, alcohol_drinks) "
            "VALUES (%s, %s, 'dinner', 'dinner', 1800, %s)", (D_ID, f"2026-10-{d:02d}", 5 if d == 14 else 0), fetch=False)
    for d in (13, 15, 17):
        sql("INSERT INTO oura_workouts (id, user_id, day, activity) VALUES (%s, %s, %s, 'run')",
            (f"dw-{d}", D_ID, f"2026-10-{d:02d}"), fetch=False)
    with conn_ctx() as c:
        m = _by_metric(W.gather(c, D_ID, TODAY))
    check("workouts 0 against 3", m.get("workouts", {}).get("value") == 0 and m["workouts"]["prior"] == 3, m.get("workouts"))
    check("drinks 0 against 5", m.get("alcohol_drinks", {}).get("value") == 0 and m["alcohol_drinks"]["prior"] == 5)
    check("said as 0, down 100%", W.sentence(m["workouts"]) == "You logged 0 workouts, down 100% from the week before.")


def test_apple_health_stands_in_when_oura_has_nothing():
    from backend.services import weekly_digest as W
    E_ID = 2006
    sql("INSERT INTO users (id, email, kind) VALUES (%s, 'e@digest.test', 'person')", (E_ID,), fetch=False)
    for d in range(12, 26):
        day = f"2026-10-{d:02d}"
        sql("INSERT INTO apple_health_daily_totals (user_id, metric, day, value, unit) VALUES (%s, 'steps', %s, %s, 'count')",
            (E_ID, day, 6000 if d >= 19 else 5000), fetch=False)
        sql("INSERT INTO apple_health_sleep_sessions (user_id, day, start_at, end_at, asleep_seconds, is_primary) "
            "VALUES (%s, %s, %s, %s, %s, TRUE)",
            (E_ID, day, f"{day}T00:00:00Z", f"{day}T08:00:00Z", 7 * 3600), fetch=False)
    with conn_ctx() as c:
        m = _by_metric(W.gather(c, E_ID, TODAY))
    check("Apple Health sleep and steps make a digest", m.get("sleep_hours", {}).get("value") == 7.0
          and m.get("steps", {}).get("value") == 6000 and m["steps"]["prior"] == 5000, m)


def _lab(uid, test_date, rows):
    rid = sql("INSERT INTO blood_test_reports (user_id, test_date) VALUES (%s, %s) RETURNING id",
              (uid, test_date))[0][0]
    for canon, name, value, unit, flag, crit in rows:
        sql("INSERT INTO blood_test_results (report_id, biomarker_name, canonical_id, value, unit, flag, "
            "flag_critical) VALUES (%s, %s, %s, %s, %s, %s, %s)", (rid, name, canon, value, unit, flag, crit),
            fetch=False)


def test_labs_and_the_retest_reminder():
    """HUD-402: lab values drawn in the window ride in the digest; a marker
    whose latest result was flagged (never critical) is raised in the week
    its retest came due, and not the weeks around it."""
    from backend.services import weekly_digest as W
    D, F, G, H = 2105, 2106, 2107, 2108
    for uid in (D, F, G, H):
        sql("INSERT INTO users (id, email, kind) VALUES (%s, %s, 'person')", (uid, f"u{uid}@digest.test"),
            fetch=False)
        _seed_person(uid, sleep_only=True)
    # D: a flagged LDL drawn 120 days before Oct 25 = due exactly in this window; a value drawn in it.
    _lab(D, "2026-06-27", [("ldl_cholesterol", "LDL", 4.1, "mmol/L", "H", False)])
    _lab(D, "2026-10-21", [("hba1c", "HbA1c", 38.0, "mmol/mol", None, False)])
    # F: same flagged LDL, but a later in-range one clears it.
    _lab(F, "2026-06-27", [("ldl_cholesterol", "LDL", 4.1, "mmol/L", "H", False)])
    _lab(F, "2026-09-01", [("ldl_cholesterol", "LDL", 2.0, "mmol/L", None, False)])
    # G: flagged but critical, and a flagged one not yet due.
    _lab(G, "2026-06-27", [("ldl_cholesterol", "LDL", 9.9, "mmol/L", "H", True)])
    _lab(G, "2026-10-10", [("tsh", "TSH", 9.0, "mIU/L", "H", False)])
    # I: L and A flags raise it; J: an unresolved row and a "<" row neither show nor raise it;
    # K: labs and no other source is not a digest; M: a critical-NULL legacy row raises it.
    I, J, K, M, N = 2109, 2110, 2111, 2112, 2113
    for uid in (I, J, K, M, N):
        sql("INSERT INTO users (id, email, kind) VALUES (%s, %s, 'person')", (uid, f"u{uid}@digest.test"),
            fetch=False)
    _seed_person(I)
    _seed_person(J)
    _seed_person(M)
    _seed_person(N)
    _lab(I, "2026-08-26", [("tsh", "TSH", 0.1, "mIU/L", "L", False)])
    _lab(N, "2026-07-27", [("ferritin", "F", 5, "ug/L", "A", False)])
    _lab(J, "2026-10-22", [("hs_crp", "CRP", 0.3, "mg/L", None, False)])
    sql("UPDATE blood_test_results SET value_comparator = '<' WHERE canonical_id = 'hs_crp' AND abs(value - 0.3) < 0.001", fetch=False)
    _lab(J, "2026-10-23", [("hba1c", "A1c", 99.0, "mmol/mol", "H", False)])
    sql("UPDATE blood_test_results SET unresolved = 'unit unknown' WHERE canonical_id = 'hba1c' AND value = 99.0", fetch=False)
    _lab(K, "2026-10-21", [("hba1c", "A1c", 38.0, "mmol/mol", None, False)])
    _lab(M, "2026-06-27", [("ldl_cholesterol", "LDL", 4.1, "mmol/L", "H", None)])
    with conn_ctx() as c:
        i, j, k, mm, nn = (W.gather(c, u, TODAY) for u in (I, J, K, M, N))
    check("I: an L flag past its interval raises the reminder", any(x["metric"] == "retest" for x in i), i)
    check("N: an A flag past its interval raises the reminder", any(x["metric"] == "retest" for x in nn), nn)
    check("J: has a digest (so the absence below means something)", any(x["metric"] == "steps" for x in j), j)
    check("J: a '<' row and an unresolved row are not lab facts and raise nothing",
          not any(x["metric"] in ("lab", "retest") for x in j),
          [x for x in j if x["metric"] in ("lab", "retest")])
    check("K: labs and no other source is not a digest", k == [], k)
    check("M: a legacy NULL flag_critical counts as not critical", any(x["metric"] == "retest" for x in mm), mm)
    # H: due two weeks ago (outside this window's 7 days, so not raised again).
    _lab(H, "2026-06-13", [("ldl_cholesterol", "LDL", 4.1, "mmol/L", "H", False)])
    with conn_ctx() as c:
        d = W.gather(c, D, TODAY)
        f = W.gather(c, F, TODAY)
        g = W.gather(c, G, TODAY)
        h = W.gather(c, H, TODAY)
    W.check_facts(d)
    lines = [W.sentence(x) for x in d]
    check("D: a lab drawn in the window is a fact, named from the registry",
          "HbA1c was 38.0 mmol/mol, drawn Oct 21." in lines, lines)
    check("D: the retest line is there and does not name the test",
          "A lab result is due for a retest." in lines and not any("LDL" in l for l in lines), lines)
    check("D: the draw before the window is not a lab fact", not any(x.get("marker") == "ldl_cholesterol" for x in d), d)
    check("F: a later in-range result clears the reminder", not any(x["metric"] == "retest" for x in f), f)
    check("G: a critical result and a not-yet-due one raise nothing", not any(x["metric"] == "retest" for x in g), g)
    check("H: the reminder is once per interval, not every week", not any(x["metric"] == "retest" for x in h), h)
    check("another person's labs never reach D", not any(x.get("marker") == "tsh" for x in d), d)


def _run():
    try:
        _reset()
        _bootstrap()
        _seed()
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        check("setup", False, repr(e))
        print(f"{len(failures)} failed")
        return 1
    try:
        for name in [n for n in list(globals()) if n.startswith("test_")]:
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
        _drop()
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
