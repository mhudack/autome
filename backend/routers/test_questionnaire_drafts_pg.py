#!/usr/bin/env python3
"""Questionnaire drafts on a real Postgres (HUD-303).

A PHQ-9 kept its answers only in the browser until Submit, so Alice's
skipped items and any reload left nothing on the server. Each answer now saves
as chosen. This runs the real routes against a throwaway database, as a
non-superuser app role:

  persist    an answer saved, then read back as a fresh request (a reload, or
             another device), comes back in its place with the rest unanswered
  merge      a second save adds to the draft; a stale client re-saving an
             older answer for one item never wipes the others (the sequence
             that would lose answers under a whole-array overwrite)
  range      an index past the end or a value above the scale's top is a 422
             and stores nothing; an unknown questionnaire is a 404
  isolation  another person's draft is never visible and never touched
  submit     submitting clears that questionnaire's draft, not the others'
  expiry     a draft older than 14 days reads blank and is replaced, not merged
  skipped    a PHQ-9 with items 3 and 5 skipped reads back with exactly those
             two open, so the form can point at them

`QUESTIONNAIRE_TEST_DATABASE_URL` names a superuser login on a local throwaway
cluster; it creates and drops one database and one role. Unset under
./scripts/test.sh (FULLDNA_TEST_SUITE=1) it reports and exits 0; unset anywhere
else it fails. scripts/pg-suite.sh runs it.
"""

from __future__ import annotations

import io
import os
import sys
import types
from contextlib import redirect_stdout
from pathlib import Path

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

URL = os.environ.get("QUESTIONNAIRE_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs QUESTIONNAIRE_TEST_DATABASE_URL; run in CI or scripts/pg-suite.sh")
        sys.exit(0)
    print("FAIL: QUESTIONNAIRE_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres; "
          "see the top of this file. (Under ./scripts/test.sh it reports and exits 0.)")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_qdrafts_test"
APP_ROLE = "hh_qdrafts_app"
APP_PASSWORD = "hh-qdrafts-app"
_dsn = parse_dsn(URL)
if _dsn.get("host", "") not in ("localhost", "127.0.0.1", "::1") or \
        _dsn.get("hostaddr") not in (None, "127.0.0.1", "::1"):
    sys.exit("FAIL: QUESTIONNAIRE_TEST_DATABASE_URL must be a local throwaway cluster.")
for _var in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
    if os.environ.get(_var):
        sys.exit(f"FAIL: {_var} is set; unset it so the URL alone decides where this connects.")
APP_URL = f"postgresql://{APP_ROLE}:{APP_PASSWORD}@{_dsn.get('host')}:{_dsn.get('port', '5432')}/{TEST_DB}"

os.environ["DATABASE_URL"] = APP_URL
os.environ.setdefault("JWT_SECRET_KEY", "qdrafts-pg-test")
os.environ["USAGE_RECORDING"] = "0"
try:
    import sentry_sdk  # noqa: F401
except ImportError:  # pragma: no cover
    sys.modules["sentry_sdk"] = types.ModuleType("sentry_sdk")

A, B = 1401, 1402
failures: list[str] = []


def check(name, cond, detail=""):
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
    cur.execute(f"DROP ROLE IF EXISTS {APP_ROLE}")
    c.close()


def _reset():
    _drop()
    c = _admin()
    cur = c.cursor()
    cur.execute(f"CREATE ROLE {APP_ROLE} LOGIN NOSUPERUSER CREATEROLE PASSWORD %s", (APP_PASSWORD,))
    cur.execute(f"CREATE DATABASE {TEST_DB} OWNER {APP_ROLE}")
    c.close()


def _bootstrap():
    from backend import database
    log = io.StringIO()
    with redirect_stdout(log):
        database._get_pool()
    bad = [line for line in log.getvalue().splitlines() if "failed" in line.lower()]
    check("schema and migrations bootstrap as a non-superuser", not bad, bad)


def sql(q, params=None, fetch=True):
    c = psycopg2.connect(APP_URL)
    c.autocommit = True
    cur = c.cursor()
    cur.execute(q, params)
    out = cur.fetchall() if fetch and cur.description else None
    c.close()
    return out


def user(uid):
    from backend.auth.dependencies import User
    return User(email=f"p{uid}@qdrafts.test", name="", picture="", user_id=uid)


def _http(fn, *a, **kw):
    from fastapi import HTTPException
    try:
        return 200, fn(*a, **kw)
    except HTTPException as e:
        return e.status_code, e


def put(uid, kind, index, value):
    from backend.routers import mood
    return _http(mood.save_draft_answer, kind, mood.DraftAnswer(index=index, value=value), user(uid))


def get(uid, kind):
    from backend.routers import mood
    code, r = _http(mood.get_draft, kind, user(uid))
    return code, (r.answers if code == 200 else r)


def test_drafts():
    blank = [-1] * 9
    check("no draft reads back as all unanswered", get(A, "phq9") == (200, blank), get(A, "phq9"))

    # Alice's sequence: answers 1, 2, 4, 6-9 chosen; 3 and 5 skipped.
    for i in (0, 1, 3, 5, 6, 7, 8):
        put(A, "phq9", i, 1)
    code, ans = get(A, "phq9")
    check("persist: a fresh read returns every saved answer", code == 200 and [i for i, a in enumerate(ans) if a == 1] == [0, 1, 3, 5, 6, 7, 8], ans)
    check("skipped: exactly the skipped items are open", [i + 1 for i, a in enumerate(ans) if a < 0] == [3, 5], ans)

    # A stale tab that only knows item 3 saves it; nothing else may change.
    put(A, "phq9", 2, 3)
    code, ans = get(A, "phq9")
    check("merge: saving one item leaves the others", ans[2] == 3 and ans[0] == 1 and ans[8] == 1 and ans[4] == -1, ans)
    put(A, "phq9", 2, 0)
    check("merge: re-saving an item replaces only that item", get(A, "phq9")[1][2] == 0 and get(A, "phq9")[1][8] == 1)
    check("a zero answer is an answer, not a gap", get(A, "phq9")[1][2] == 0)

    before = get(A, "phq9")[1]
    check("range: index past the end is 422", put(A, "phq9", 9, 1)[0] == 422)
    check("range: value above the scale is 422", put(A, "phq9", 0, 4)[0] == 422)
    check("range: the ASRM scale goes to 4", put(A, "asrm", 0, 4)[0] == 200)
    check("range: unknown questionnaire is 404", put(A, "nope", 0, 1)[0] == 404 and get(A, "nope")[0] == 404)
    check("range: refused saves store nothing", get(A, "phq9")[1] == before)

    check("isolation: another person sees no draft", get(B, "phq9") == (200, blank), get(B, "phq9"))
    put(B, "phq9", 0, 3)
    check("isolation: their save doesn't touch mine", get(A, "phq9")[1] == before and get(B, "phq9")[1][0] == 3)


def test_submit_clears():
    from backend.routers import mood
    mood.today_for = lambda conn, uid: __import__("datetime").date(2026, 10, 19)
    put(A, "gad7", 0, 2)
    for i in (0, 1, 2, 3, 4, 5, 6, 7, 8):
        put(A, "phq9", i, 1)
    r = mood.submit_phq9(mood.PHQ9Create(q1=1, q2=1, q3=1, q4=1, q5=1, q6=1, q7=1, q8=1, q9=1), user(A))
    check("submit: the score is unchanged", r.total_score == 9, r.total_score)
    check("submit: clears that questionnaire's draft", get(A, "phq9")[1] == [-1] * 9, get(A, "phq9"))
    check("submit: leaves other drafts", get(A, "gad7")[1][0] == 2, get(A, "gad7"))
    check("submit: leaves another person's draft", get(B, "phq9")[1][0] == 3)

    # Every questionnaire's submit clears its own draft.
    for kind, n, create in (
        ("gad7", 7, lambda: mood.GAD7Create(q1=1, q2=1, q3=1, q4=1, q5=1, q6=1, q7=1)),
        ("asrm", 5, lambda: mood.ASRMCreate(q1=1, q2=1, q3=1, q4=1, q5=1)),
        ("shaps", 14, lambda: mood.SHAPSCreate(**{f"q{i}": 1 for i in range(1, 15)})),
    ):
        put(A, kind, 0, 1)
        getattr(mood, f"submit_{kind}")(create(), user(A))
        check(f"submit: {kind} clears its draft", get(A, kind)[1] == [-1] * n, get(A, kind))


def test_expiry():
    """The instruments ask about the last two weeks: an older draft is ignored
    and the next save starts a fresh one rather than merging into it."""
    put(A, "phq9", 0, 2)
    put(A, "phq9", 1, 2)
    sql("UPDATE questionnaire_drafts SET updated_at = now() - interval '15 days' "
        "WHERE user_id = %s AND kind = 'phq9'", (A,), fetch=False)
    check("expiry: a 15-day-old draft reads back blank", get(A, "phq9")[1] == [-1] * 9, get(A, "phq9"))
    put(A, "phq9", 4, 3)
    ans = get(A, "phq9")[1]
    check("expiry: the next save starts fresh, not merged into the stale one",
          ans[4] == 3 and ans[0] == -1 and ans[1] == -1, ans)
    sql("UPDATE questionnaire_drafts SET updated_at = now() - interval '13 days' "
        "WHERE user_id = %s AND kind = 'phq9'", (A,), fetch=False)
    check("expiry: a 13-day-old draft is still there", get(A, "phq9")[1][4] == 3)


def _run():
    _reset()
    try:
        _bootstrap()
        for uid in (A, B):
            sql("INSERT INTO users (id, email) VALUES (%s, %s)", (uid, f"p{uid}@qdrafts.test"), fetch=False)
        test_drafts()
        test_submit_clears()
        test_expiry()
    finally:
        _drop()
    if failures:
        print(f"\n{len(failures)} FAILED: {failures}")
        sys.exit(1)
    print("\nall passed")


if __name__ == "__main__":
    _run()
