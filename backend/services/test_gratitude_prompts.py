#!/usr/bin/env python3
"""The daily gratitude prompt (HUD-320): the window, the dedupe, and one
run's claim-then-send, with no database.

    .venv/bin/python backend/services/test_gratitude_prompts.py
"""

from __future__ import annotations

import os
import sys
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services import gratitude_prompts as GP  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:300]}"))
    if not cond:
        failures.append(name)


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


LDN, NY, TOKYO = "Europe/London", "America/New_York", "Asia/Tokyo"


def test_window_bounds():
    # Oct 20 2026: London is BST (UTC+1).
    check("before the time: no", GP.prompt_window(utc(2026, 10, 20, 19, 59), LDN, "21:00") is None)
    check("at the time: yes", GP.prompt_window(utc(2026, 10, 20, 20, 0), LDN, "21:00") == date(2026, 10, 20))
    check("59 minutes in: yes", GP.prompt_window(utc(2026, 10, 20, 20, 59, 59), LDN, "21:00") == date(2026, 10, 20))
    check("60 minutes in: no", GP.prompt_window(utc(2026, 10, 20, 21, 0), LDN, "21:00") is None)
    check("the person's zone, not the server's: 21:00 New York is 01:00 UTC next day",
          GP.prompt_window(utc(2026, 10, 21, 1, 5), NY, "21:00") == date(2026, 10, 20))
    check("Tokyo's local date is ahead of UTC's",
          GP.prompt_window(utc(2026, 10, 20, 22, 30), TOKYO, "07:30") == date(2026, 10, 21))
    check("a bad time falls back to 21:00", GP.prompt_window(utc(2026, 10, 20, 20, 10), LDN, "9pm") == date(2026, 10, 20))
    check("an unknown zone falls back to London", GP.prompt_window(utc(2026, 10, 20, 20, 10), "Mars/Base", "21:00")
          == date(2026, 10, 20))
    check("a naive datetime is read as UTC", GP.prompt_window(datetime(2026, 10, 20, 20, 10), LDN, "21:00")
          == date(2026, 10, 20))


def test_window_never_crosses_midnight():
    check("23:30 at 23:45 local: yes", GP.prompt_window(utc(2026, 10, 20, 22, 45), LDN, "23:30") == date(2026, 10, 20))
    check("23:30 at 00:10 local the next day: no (it's tomorrow now)",
          GP.prompt_window(utc(2026, 10, 20, 23, 10), LDN, "23:30") is None)


def test_window_on_daylight_saving_days():
    # London falls back on Oct 25 2026 (BST -> GMT at 02:00 local).
    check("after the change, 21:00 GMT is 21:00 UTC",
          GP.prompt_window(utc(2026, 10, 25, 21, 15), LDN, "21:00") == date(2026, 10, 25))
    check("and 20:15 UTC that day is 20:15 local: not yet",
          GP.prompt_window(utc(2026, 10, 25, 20, 15), LDN, "21:00") is None)


def test_spring_forward_gap_still_prompts():
    # New York springs forward on Mar 14 2027: 02:00 EST becomes 03:00 EDT.
    # 02:00 doesn't exist that day; the first instant after it is 07:00 UTC.
    check("New York 02:00 on Mar 14 2027 starts at the first instant after the gap",
          GP.window_start(date(2027, 3, 14), NY, "02:00") == utc(2027, 3, 14, 7, 0), GP.window_start(date(2027, 3, 14), NY, "02:00"))
    check("02:30 in the gap starts there too", GP.window_start(date(2027, 3, 14), NY, "02:30") == utc(2027, 3, 14, 7, 0))
    check("it fires then", GP.prompt_window(utc(2027, 3, 14, 7, 0), NY, "02:00") == date(2027, 3, 14))
    check("and for the 60 minutes after", GP.prompt_window(utc(2027, 3, 14, 7, 59), NY, "02:00") == date(2027, 3, 14)
          and GP.prompt_window(utc(2027, 3, 14, 8, 0), NY, "02:00") is None)
    check("not before the gap", GP.prompt_window(utc(2027, 3, 14, 6, 59), NY, "02:00") is None)
    # Santiago springs forward at midnight on Sep 6 2026: 00:00 -04 becomes
    # 01:00 -03, so the day starts at 01:00 and 00:00 never happens.
    SCL = "America/Santiago"
    check("Santiago 00:00 on Sep 6 2026 starts at 01:00 local (04:00 UTC)",
          GP.window_start(date(2026, 9, 6), SCL, "00:00") == utc(2026, 9, 6, 4, 0),
          GP.window_start(date(2026, 9, 6), SCL, "00:00"))
    check("it fires for Sep 6", GP.prompt_window(utc(2026, 9, 6, 4, 30), SCL, "00:00") == date(2026, 9, 6))
    fired = [m for m in range(0, 24 * 60) if GP.prompt_window(utc(2026, 9, 5, 12, 0) + timedelta(minutes=m), SCL, "00:00")]
    check("…in exactly 60 minutes of the day around the change", len(fired) == 60, len(fired))


def test_fall_back_sends_once():
    # New York falls back on Nov 1 2026: 01:00-02:00 happens twice.
    check("01:30 starts at its first occurrence (05:30 UTC, EDT)",
          GP.window_start(date(2026, 11, 1), NY, "01:30") == utc(2026, 11, 1, 5, 30))
    db = FakeDB()
    db.people = [(1, "01:30", "person")]
    calls = []
    t = utc(2026, 11, 1, 3, 0)
    while t < utc(2026, 11, 1, 10, 0):    # every minute through both 01:30s
        GP.run(get_conn=db.ctx, now_utc=t, notify_fn=_notify_rec(calls), zone_fn=lambda c, u, n: NY)
        t += timedelta(minutes=1)
    check("one prompt across the repeated hour", [c[0] for c in calls] == [1], calls)


def test_stored_browser_zone_without_fixes():
    """PM must-fix: no location fixes, the browser said Los Angeles. 21:00
    there is 04:00 UTC (PDT), not 21:00 London."""
    db = FakeDB()
    db.people = [(1, "21:00", "person")]
    db.zones = {1: "America/Los_Angeles"}
    calls = []
    GP.run(get_conn=db.ctx, now_utc=utc(2026, 10, 20, 20, 30), notify_fn=_notify_rec(calls))
    check("not at 21:00 London", calls == [], calls)
    GP.run(get_conn=db.ctx, now_utc=utc(2026, 10, 21, 4, 0), notify_fn=_notify_rec(calls))
    check("at 04:00 UTC, for Oct 20 in Los Angeles",
          [(c[0], c[2]["email_dedupe_key"]) for c in calls] == [(1, "gratitude_prompt:1:2026-10-20")], calls)
    db2 = FakeDB()
    db2.people = [(1, "21:00", "person")]
    calls2 = []
    GP.run(get_conn=db2.ctx, now_utc=utc(2026, 10, 20, 20, 30), notify_fn=_notify_rec(calls2))
    check("with nothing stored and no fixes, London is the last resort", [c[0] for c in calls2] == [1], calls2)


def test_due_rules():
    now, t = utc(2026, 10, 20, 20, 30), "21:00"
    check("in the window, no entry, not sent: due today", GP.due(now, LDN, t, False, False) == date(2026, 10, 20))
    check("already wrote today: not due", GP.due(now, LDN, t, True, False) is None)
    check("already sent today: not due", GP.due(now, LDN, t, False, True) is None)
    check("turned on at 22:30 with a 21:00 time: nothing tonight",
          GP.due(utc(2026, 10, 20, 21, 30), LDN, t, False, False) is None)
    check("…and it comes tomorrow", GP.due(utc(2026, 10, 21, 20, 0), LDN, t, False, False) == date(2026, 10, 21))


# ─── run() over a fake database ─────────────────────────────────────

class _Cur:
    def __init__(self, rows):
        self.rows = rows

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return list(self.rows)


class FakeDB:
    def __init__(self):
        self.zones = {}         # user_id -> stored browser zone
        self.people = []        # (user_id, time value or None, kind)
        self.entries = set()    # (user_id, date)
        self.ledger = {}        # (user_id, kind, date) -> channels
        self._pending = {}
        self.commits = 0
        self.fail_for = None

    @contextmanager
    def ctx(self):
        yield self

    def execute(self, sql, params=()):
        q = " ".join(sql.split())
        p = list(params)
        if q.startswith("SELECT p.user_id, t.value AS time FROM user_preferences p"):
            assert "p.value = 'true'::jsonb" in q and "COALESCE(u.kind, 'person') = 'person'" in q
            return _Cur([{"user_id": u, "time": t} for u, t, k in self.people if k == "person"])
        if q.startswith("SELECT tz FROM user_time_zones WHERE user_id = %s"):
            z = self.zones.get(p[0])
            return _Cur([{"tz": z}] if z else [])
        if q.startswith("SELECT lat, lon FROM location_fixes"):
            return _Cur([])         # nobody here has a location fix
        if q.startswith("SELECT primary_tz FROM location_days"):
            return _Cur([])
        if q.startswith("SELECT 1 FROM gratitude_entries WHERE user_id = %s AND entry_date = %s"):
            if p[0] == self.fail_for:
                raise RuntimeError("boom")
            return _Cur([{"?": 1}] if (p[0], p[1]) in self.entries else [])
        if q.startswith("SELECT 1 FROM notification_sends"):
            return _Cur([{"?": 1}] if (p[0], p[1], p[2]) in self.ledger else [])
        if q.startswith("INSERT INTO notification_sends"):
            assert "ON CONFLICT (user_id, kind, local_date) DO NOTHING RETURNING" in q
            k = (p[0], p[1], p[2])
            if k in self.ledger or k in self._pending:
                return _Cur([])
            self._pending[k] = ""
            return _Cur([{"user_id": p[0]}])
        if q.startswith("UPDATE notification_sends SET channels"):
            self.ledger[(p[1], p[2], p[3])] = p[0]
            return _Cur([])
        raise AssertionError(f"unexpected SQL: {q}")

    def commit(self):
        self.ledger.update(self._pending)
        self._pending = {}
        self.commits += 1

    def rollback(self):
        self._pending = {}


def _notify_rec(calls, result=None):
    def f(user_id, kind, **kw):
        calls.append((user_id, kind, kw))
        return result or {"apns": 1, "web": 0, "email": False}
    return f


def test_run_claims_then_sends_once():
    db = FakeDB()
    db.people = [(1, "21:00", "person"), (2, None, "person"), (3, "21:00", "person"),
                 (4, "07:00", "person"), (5, "21:00", "agent"), (6, "21:00", "person")]
    db.entries = {(3, date(2026, 10, 20))}
    zones = {1: LDN, 2: LDN, 3: LDN, 4: LDN, 5: LDN, 6: NY}
    calls = []
    now = utc(2026, 10, 20, 20, 5)   # 21:05 London; 16:05 New York
    out = GP.run(get_conn=db.ctx, now_utc=now, notify_fn=_notify_rec(calls), zone_fn=lambda c, u, n: zones[u])
    who = [c[0] for c in calls]
    check("prompts 1 and 2 (default time); not 3 (wrote today), 4 (other time), 5 (agent), 6 (not yet in NY)",
          who == [1, 2], who)
    check("the registry kind and a per-day email dedupe key, nothing else",
          calls[0][1:] == ("gratitude_prompt", {"email_dedupe_key": "gratitude_prompt:1:2026-10-20"}), calls[0])
    check("the ledger records where it went", db.ledger.get((1, "gratitude_prompt", date(2026, 10, 20))) == "apns", db.ledger)
    check("counts, no names", out == {"enabled": 5, "due": 2, "sent": 2, "errors": 0}, out)
    calls.clear()
    out = GP.run(get_conn=db.ctx, now_utc=utc(2026, 10, 20, 20, 6), notify_fn=_notify_rec(calls),
                 zone_fn=lambda c, u, n: zones[u])
    check("the next minute sends nothing again", calls == [] and out["sent"] == 0, (calls, out))
    calls.clear()
    GP.run(get_conn=db.ctx, now_utc=utc(2026, 10, 21, 20, 1), notify_fn=_notify_rec(calls),
           zone_fn=lambda c, u, n: zones[u])
    check("tomorrow, again", sorted(c[0] for c in calls) == [1, 2, 3], calls)


def test_concurrent_claim_sends_once():
    """Two runs that both saw 'not sent': only the one whose INSERT made the
    row sends."""
    db = FakeDB()
    db.people = [(1, "21:00", "person")]
    day = date(2026, 10, 20)
    db._pending[(1, "gratitude_prompt", day)] = ""   # the other run's uncommitted claim
    real_rollback = db.rollback
    db.rollback = lambda: None                        # keep the other run's claim in place
    calls = []
    GP.run(get_conn=db.ctx, now_utc=utc(2026, 10, 20, 20, 5), notify_fn=_notify_rec(calls),
           zone_fn=lambda c, u, n: LDN)
    db.rollback = real_rollback
    check("the losing run sends nothing", calls == [], calls)


def test_one_person_failing_doesnt_stop_the_rest():
    db = FakeDB()
    db.people = [(1, "21:00", "person"), (2, "21:00", "person")]
    db.fail_for = 1
    calls = []
    out = GP.run(get_conn=db.ctx, now_utc=utc(2026, 10, 20, 20, 5), notify_fn=_notify_rec(calls),
                 zone_fn=lambda c, u, n: LDN)
    check("2 is still prompted", [c[0] for c in calls] == [2] and out["errors"] == 1, (calls, out))


def test_email_fallback_recorded():
    db = FakeDB()
    db.people = [(1, "21:00", "person")]
    calls = []
    GP.run(get_conn=db.ctx, now_utc=utc(2026, 10, 20, 20, 5),
           notify_fn=_notify_rec(calls, {"apns": 0, "web": 0, "email": True}), zone_fn=lambda c, u, n: LDN)
    check("ledger says email", db.ledger.get((1, "gratitude_prompt", date(2026, 10, 20))) == "email", db.ledger)


def test_cron_door_is_gated_and_registered():
    import inspect
    from backend.routers import reminders as R
    from backend.services import cron_registry as CR
    src = inspect.getsource(R.cron_gratitude_prompts)
    check("the door checks the cron caller first", src.index("_cron_caller(request)") < src.index("gratitude_prompts.run"))
    job = [j for j in CR.REQUIRED_JOBS if j["shell"].endswith("/gratitude-prompts.sh")]
    check("registered every minute", job and job[0]["schedule"]["expr"] == "* * * * *" and job[0]["enabled"], job)
    script = (ROOT / "scripts" / "gratitude-prompts.sh").read_text()
    check("the script dials uvicorn's loopback door with the token on stdin",
          "http://127.0.0.1:8001/api/internal/gratitude/prompts" in script and "-H @-" in script
          and os.access(ROOT / "scripts" / "gratitude-prompts.sh", os.X_OK))

    class Req:
        def __init__(self, host, auth="Bearer x"):
            self.client = type("C", (), {"host": host})()
            self.headers = {"authorization": auth}
    import tempfile
    from backend.routers import email_admin as A
    with tempfile.TemporaryDirectory() as d:
        tok = Path(d) / "t"
        tok.write_text("cron-secret\n")
        saved = A.CRON_TOKEN_FILE
        A.CRON_TOKEN_FILE = tok
        ran = []
        saved_run = GP.run
        GP.run = lambda: ran.append(1) or {"enabled": 0, "due": 0, "sent": 0, "errors": 0}
        try:
            for label, req in (("a remote caller", Req("203.0.113.9", "Bearer cron-secret")),
                               ("loopback with a bad token", Req("127.0.0.1", "Bearer wrong")),
                               ("loopback with no token", Req("127.0.0.1", ""))):
                try:
                    R.cron_gratitude_prompts(req)
                    check(f"{label} is refused", False)
                except Exception as e:  # noqa: BLE001
                    check(f"{label} is refused (404)", getattr(e, "status_code", None) == 404)
            check("refusals run nothing", ran == [])
            out = R.cron_gratitude_prompts(Req("127.0.0.1", "Bearer cron-secret"))
            check("loopback + token runs once", ran == [1], out)
            # The script's success match against the body FastAPI really sends.
            import re
            from fastapi.responses import JSONResponse
            body = JSONResponse(out).body.decode()
            pats = re.search(r"case \"\$resp\" in\n\s*(.+?)\) exit 0", script).group(1).split("|")
            globs = [p.strip().strip("*").strip("'") for p in pats]
            check("the script's success pattern matches a real run's body",
                  any(g in body for g in globs), (globs, body))
            R._gratitude_lock.acquire()
            try:
                skipped = JSONResponse(R.cron_gratitude_prompts(Req("127.0.0.1", "Bearer cron-secret"))).body.decode()
            finally:
                R._gratitude_lock.release()
            check("…and an overlapping run's 'skipped' body", any(g in skipped for g in globs), (globs, skipped))
            check("…and not an error body", not any(g in '{"detail":"Not found"}' for g in globs))
        finally:
            A.CRON_TOKEN_FILE = saved
            GP.run = saved_run


def test_no_item_text_read():
    import inspect
    src = inspect.getsource(GP)
    check("the run reads whether an entry exists, never items", "items" not in src.replace("# ", ""))


def _run():
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                check(f"{name} raised", False, repr(e))
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
