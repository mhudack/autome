#!/usr/bin/env python3
"""First-time Oura and Withings: connect, first sync, and what's reported.

What these pin, and why (Oct 2026):

* No server sync path can reach the clients' authorize() — the terminal
  OAuth flow, which starts a localhost callback server and waits two
  minutes. From the web app's thread it could only stall the sync behind a
  "Connecting…" that never moved.
* One device account per person, claimed on a UNIQUE index in the same
  transaction as the token. A refusal stores nothing.
* The landing URL carries only allowlisted error codes and paths — the
  providers' own ?error= used to be reflected raw.
* Heart rate is fetched with the parameter names its endpoint reads, in
  30-day windows, newest first (it used to get only the last few days).
* History completion is recorded per collection, so a first sync that dies
  partway resumes the unfinished collections instead of leaving gaps.
* Funnel events carry only allowlisted, non-health properties and go to the
  canonical lowercase email; first-sync events fire only on a first sync.
* Sync status: claiming is atomic and a stalled sync stops looking alive.
"""

import contextlib
import os
import sys
from datetime import date, datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://test@127.0.0.1:1/test")
for k in ("OURA_CLIENT_ID", "OURA_CLIENT_SECRET", "WITHINGS_CLIENT_ID", "WITHINGS_CLIENT_SECRET"):
    os.environ.setdefault(k, "x")

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


# ─── Fakes ────────────────────────────────────────────────────────────


class FakeConn:
    """Records statements; answers fetchone with None unless told."""
    def __init__(self, answers=None, raise_on=None):
        self.sql: list[str] = []
        self.answers = answers or {}
        self.raise_on = raise_on
        self.committed = False

    def execute(self, sql, params=None):
        self.sql.append(sql)
        if self.raise_on and self.raise_on in sql and "SAVEPOINT" not in sql:
            raise Exception('duplicate key value violates unique constraint "x"')
        conn = self

        class R:
            rowcount = 0

            def fetchone(self_inner):
                for k, v in conn.answers.items():
                    if k in sql:
                        return v
                return None

            def fetchall(self_inner):
                return []
        return R()

    def commit(self):
        self.committed = True

    def rollback(self):
        pass

    def close(self):
        pass


# ─── No terminal OAuth from the server ────────────────────────────────


def test_no_server_sync_can_reach_authorize():
    from pipeline import oura_client, withings_client

    for mod, cls, err in ((oura_client, "OuraClient", oura_client.OuraAuthError),
                          (withings_client, "WithingsClient", withings_client.WithingsAuthError)):
        class Unauthed:
            def __init__(self, user_id=None):
                pass

            def is_authenticated(self):
                return False

            def authorize(self, *a, **k):
                raise AssertionError("authorize() reached from a server sync")

        saved = getattr(mod, cls)
        setattr(mod, cls, Unauthed)
        fn = oura_client.sync_oura_data if mod is oura_client else withings_client.sync_withings_data
        try:
            fn(user_id=1)
            check(f"{cls}: unauthenticated sync raises", False)
        except AssertionError as e:
            check(f"{cls}: authorize() not reached", False, str(e))
        except err as e:
            check(f"{cls}: raises a reconnect error instead", "Reconnect" in str(e), str(e))
        finally:
            setattr(mod, cls, saved)


# ─── One device account per person ────────────────────────────────────


def test_a_held_account_is_refused_and_nothing_is_stored():
    from backend.services import device_connect as dc
    conn = FakeConn(raise_on="INSERT INTO oura_accounts")
    try:
        dc.claim_account(conn, "oura", 2, "OURA-ID")
        check("claim raises AlreadyLinked", False)
    except dc.AlreadyLinked:
        check("claim raises AlreadyLinked", True)
    check("rolled back to its savepoint, leaving the transaction usable",
          any("ROLLBACK TO SAVEPOINT" in q for q in conn.sql))

    from backend.routers import oura
    conn2 = FakeConn(raise_on="INSERT INTO oura_accounts")
    saved_ctx, saved_track = oura.get_db_context, dc.track
    oura.get_db_context = contextlib.contextmanager(lambda: (yield conn2))
    dc.track = lambda *a, **k: None
    try:
        oura._finish_connect(2, {"access_token": "t", "refresh_token": "r", "expires_in": 60}, "OURA-ID")
        check("_finish_connect refuses", False)
    except dc.AlreadyLinked:
        check("_finish_connect refuses", True)
    finally:
        oura.get_db_context, dc.track = saved_ctx, saved_track
    check("and no token was written", not any("oauth_tokens" in q and "INSERT" in q for q in conn2.sql))
    check("and nothing committed", not conn2.committed)


def test_disconnect_removes_the_mapping():
    import inspect
    from backend.routers import oura, withings
    check("oura disconnect deletes oura_accounts", "'oura_accounts'" in inspect.getsource(oura.disconnect_oura))
    check("oura disconnect deletes tags and cardiovascular age",
          "'oura_tags'" in inspect.getsource(oura.disconnect_oura)
          and "'oura_daily_cardiovascular_age'" in inspect.getsource(oura.disconnect_oura))
    check("oura disconnect deletes VO2 max (HUD-489)",
          "'oura_vo2_max'" in inspect.getsource(oura.disconnect_oura))
    check("oura disconnect deletes daily SpO2",
          "'oura_daily_spo2'" in inspect.getsource(oura.disconnect_oura))
    check("withings disconnect deletes withings_accounts",
          "'withings_accounts'" in inspect.getsource(withings.disconnect_withings))


# ─── Landing URLs ─────────────────────────────────────────────────────


def test_landing_urls_carry_only_allowlisted_values():
    from backend.services import device_connect as dc
    check("provider error reduced", dc.provider_error_code("<script>") == "provider_error")
    check("access_denied kept", dc.provider_error_code("access_denied") == "access_denied")
    u = dc.landing_url("withings", error="api_error_601")
    check("unknown code becomes provider_error", "error=provider_error" in u and "api_error" not in u, u)
    check("withings lands on /scales, not /withings", "/scales?" in u, u)
    u = dc.landing_url("oura", "https://evil.example", connected=True)
    check("return_to outside the allowlist falls back", u.endswith("/oura?connected=oura"), u)
    u = dc.landing_url("oura", "/settings", connected=True)
    check("allowlisted return_to kept", "/settings?connected=oura" in u, u)
    u = dc.landing_url("withings", "/upload", connected=True)
    check("Add data's return_to kept (HUD-78)", "/upload?connected=withings" in u, u)
    u = dc.landing_url("oura", "/upload/../admin", connected=True)
    check("a path under /upload is not", "/admin" not in u, u)
    u = dc.landing_url("oura", "/", native=True, confirm="abc")
    check("native lands on the app's deep link", u.startswith("fulldna://home?") and "confirm=abc" in u, u)


def test_a_pending_app_connect_needs_the_right_person_and_code():
    from backend.services import device_connect as dc
    code = dc.hold_pending("oura", 7, {"token_data": {}})
    check("someone else can't confirm it", dc.take_pending("oura", 8, code) is None)
    code = dc.hold_pending("oura", 7, {"token_data": {}})
    check("the starter can", dc.take_pending("oura", 7, code) is not None)
    check("once", dc.take_pending("oura", 7, code) is None)
    check("a guessed code can't", dc.take_pending("oura", 7, "guess") is None)


# ─── Heart rate ───────────────────────────────────────────────────────


def test_heart_rate_uses_its_own_parameter_names():
    from pipeline import oura_client
    c = oura_client.OuraClient.__new__(oura_client.OuraClient)
    seen = []
    c._fetch_paginated = lambda endpoint, start_date=None, end_date=None, params=None: (seen.append(params) or iter([]))
    c.get_heart_rate("2026-01-01", "2026-01-31")
    p = seen[0] or {}
    check("start_datetime sent", p.get("start_datetime", "").startswith("2026-01-01T"), str(p))
    check("not start_date", "start_date" not in p, str(p))


# ─── A first sync, end to end with fakes ──────────────────────────────


def _run_fake_oura_sync(state, *, fail_on=None, has_sleep=False, error=None, items=None):
    """`error`: what `fail_on` raises (default a RuntimeError). `items`:
    method name -> what it returns."""
    from pipeline import oura_client as oc
    calls, saved_states, phases = [], [], []

    class Client:
        def __init__(self, user_id=None):
            pass

        def is_authenticated(self):
            return True

        def __getattr__(self, name):
            def fetch(start, end):
                calls.append((name, start, end))
                if fail_on and name == fail_on:
                    raise error or RuntimeError("boom")
                if items and name in items:
                    return items[name]
                if name == "get_daily_sleep":
                    return [{"day": "2024-03-01"}]
                return []
            return fetch

    saved = (oc.OuraClient, oc.load_sync_state, oc.get_connection, oc._save_state,
             oc._upsert_daily_sleep)
    oc.OuraClient = Client
    oc.load_sync_state = lambda uid: state
    oc.get_connection = lambda: FakeConn({"FROM oura_daily_sleep WHERE user_id = ? LIMIT 1": {"x": 1} if has_sleep else None,
                                         "MIN(day)": {"d": "2024-03-01"}})
    oc._save_state = lambda db, uid, key, n, last, **kw: saved_states.append((key, kw))
    oc._upsert_daily_sleep = lambda db, item, uid: None
    try:
        err = None
        try:
            oc.sync_oura_data(user_id=1, on_phase=lambda p, s, r: phases.append((p, r)))
        except Exception as e:
            err = e
    finally:
        (oc.OuraClient, oc.load_sync_state, oc.get_connection, oc._save_state,
         oc._upsert_daily_sleep) = saved
    return calls, saved_states, phases, err


def test_a_first_sync_imports_recent_days_then_history_in_windows():
    calls, states, phases, err = _run_fake_oura_sync({})
    check("no error", err is None, repr(err))
    check("two phases reported", [p for p, _ in phases] == ["recent", "history"], str(phases))
    first_sleep = next(c for c in calls if c[0] == "get_daily_sleep")
    check("recent phase first (last 14 days)",
          date.fromisoformat(first_sleep[1]) >= date.today() - timedelta(days=15), str(first_sleep))
    hr = [c for c in calls if c[0] == "get_heart_rate"]
    spans = [(date.fromisoformat(e) - date.fromisoformat(s)).days for _, s, e in hr]
    check("heart rate in windows of at most 30 days", hr and max(spans) <= 30, str(spans[:5]))
    starts = [date.fromisoformat(s) for _, s, _ in hr]
    hist = starts[1:]
    check("history windows go newest first", hist == sorted(hist, reverse=True), str(hist[:4]))
    check("history reaches back to the first night", min(starts) <= date(2024, 3, 1), str(min(starts)))
    complete = {k for k, kw in states if kw.get("history_complete")}
    check("every collection marked history-complete",
          {"daily_sleep", "daily_readiness", "workouts", "heart_rate"} <= complete, str(sorted(complete)))


def test_a_failed_first_sync_leaves_history_unfinished_and_resumes_it():
    calls, states, phases, err = _run_fake_oura_sync({}, fail_on="get_workouts")
    check("the failure names its step", getattr(err, "step", None) == "workouts", repr(err))
    complete = {k for k, kw in states if kw.get("history_complete")}
    check("workouts not marked complete", "workouts" not in complete, str(complete))
    # Next sync: sleep's history is done, workouts' isn't, data exists.
    done = {k: {"history_complete": True, "last_sync_date": date.today().isoformat()}
            for k in ("daily_sleep", "daily_readiness", "daily_activity", "daily_stress",
                      "cardiovascular_age", "sleep_sessions", "tags", "heart_rate")}
    calls, states, phases, err = _run_fake_oura_sync(done, has_sleep=True)
    w = [c for c in calls if c[0] == "get_workouts"]
    check("the resumed sync fetches workouts from the beginning", w and w[0][1] == "2015-01-01", str(w))
    s = [c for c in calls if c[0] == "get_daily_sleep"]
    check("and sleep only incrementally", s and s[0][1] > "2015-01-01", str(s))
    check("no 'recent' phase on a resume", "recent" not in [p for p, _ in phases])


# ─── VO2 max (HUD-489) ────────────────────────────────────────────────

_ALL_BUT_VO2 = ("daily_sleep", "daily_readiness", "daily_activity", "daily_stress", "cardiovascular_age",
                "sleep_sessions", "workouts", "tags", "daily_spo2", "heart_rate")


def _everything_done_but_vo2():
    return {k: {"history_complete": True, "last_sync_date": date.today().isoformat()} for k in _ALL_BUT_VO2}


def test_vo2_max_is_synced_and_its_whole_history_loaded_for_people_already_connected():
    from pipeline import oura_client as oc
    check("VO2 max is a collection the sync fetches, and optional",
          ("VO2 max", "vo2_max", "get_vo2_max", "_upsert_vo2_max", True) in oc._COLLECTIONS)
    check("its history is loaded like any collection's", "vo2_max" in oc._ALL_KEYS)
    asked = []
    client = oc.OuraClient.__new__(oc.OuraClient)
    client._fetch_paginated = lambda endpoint, s=None, e=None, **kw: asked.append((endpoint, s, e)) or iter(())
    client.get_vo2_max("2015-01-01", "2026-11-28")
    check("the endpoint is Oura's vO2_max, capitalized as its spec has it",
          asked == [("vO2_max", "2015-01-01", "2026-11-28")], str(asked))

    # Someone connected before this shipped: every other history is in.
    stored = []
    saved = oc._upsert_vo2_max
    oc._upsert_vo2_max = lambda db, item, uid: stored.append((item["id"], uid))
    try:
        calls, states, phases, err = _run_fake_oura_sync(
            _everything_done_but_vo2(), has_sleep=True,
            items={"get_vo2_max": [{"id": "a", "day": "2023-05-01", "timestamp": "t", "vo2_max": 46}]})
    finally:
        oc._upsert_vo2_max = saved
    check("no error", err is None, repr(err))
    v = [c for c in calls if c[0] == "get_vo2_max"]
    check("VO2 max is fetched once, from the beginning", len(v) == 1 and v[0][1] == "2015-01-01", str(v))
    check("every estimate is stored for that person", stored == [("a", 1)], str(stored))
    check("its history is then marked complete", ("vo2_max", {"history_complete": True}) in states, str(states))
    s_ = [c for c in calls if c[0] == "get_daily_sleep"]
    check("and nothing else is re-imported", s_ and all(c[1] > "2015-01-01" for c in calls if c[0] != "get_vo2_max"),
          str([c for c in calls if c[1] <= "2015-01-01"]))

    # Afterwards it is incremental like the rest.
    done = _everything_done_but_vo2()
    done["vo2_max"] = {"history_complete": True, "last_sync_date": date.today().isoformat()}
    calls, states, phases, err = _run_fake_oura_sync(done, has_sleep=True)
    v = [c for c in calls if c[0] == "get_vo2_max"]
    check("once loaded, later syncs fetch only recent days", len(v) == 1 and v[0][1] > "2015-01-01", str(v))
    # No webhook announces VO2 max or cardiovascular age, so a late estimate
    # (a ring that hadn't synced for days) only arrives if the sync looks back.
    back = lambda name: (date.today() - date.fromisoformat(next(c for c in calls if c[0] == name)[1])).days  # noqa: E731
    check("VO2 max and cardiovascular age look back two weeks",
          back("get_vo2_max") == 14 and back("get_daily_cardiovascular_age") == 14,
          (back("get_vo2_max"), back("get_daily_cardiovascular_age")))
    check("the collections webhooks cover still look back two days", back("get_daily_sleep") == 2, back("get_daily_sleep"))


def test_a_newly_added_collection_is_not_a_first_sync():
    """Adding VO2 max must not make everyone already connected look as if
    they never finished connecting (qa-engineer review, HUD-489)."""
    from pipeline import oura_client as oc
    from backend.services import device_sync as ds, device_connect as dc
    from backend.utils.sync_status import SyncTracker
    check("a first sync waits on the required collections and heart rate only",
          oc._REQUIRED_KEYS == ["daily_sleep", "daily_readiness", "daily_activity", "daily_stress",
                                "sleep_sessions", "workouts", "heart_rate"], str(oc._REQUIRED_KEYS))
    saved_state, saved_track = oc.load_sync_state, dc.track
    sent, seen = [], {}
    dc.track = lambda uid, event, **p: sent.append(event)
    try:
        oc.load_sync_state = lambda uid: _everything_done_but_vo2()
        check("someone whose only missing history is VO2 max has finished their first sync", oc.history_complete(1))
        oc.load_sync_state = lambda uid: {k: v for k, v in _everything_done_but_vo2().items() if k != "workouts"}
        check("someone missing a required collection has not", not oc.history_complete(1))

        oc.load_sync_state = lambda uid: _everything_done_but_vo2()
        t = SyncTracker("Oura")
        t.claim(1)

        def sync(**kw):
            seen["on_phase"] = kw.get("on_phase")
            return {}
        ds.run_claimed_sync("oura", t, 1, sync, oc.history_complete)
        check("their next sync is not flagged a first sync", t.get(1).get("first_sync") is False, str(t.get(1)))
        check("and reports no first-sync phase or event",
              seen["on_phase"] is None and not [e for e in sent if e.startswith("device_first_sync")], str(sent))
    finally:
        oc.load_sync_state, dc.track = saved_state, saved_track


def test_a_reconnect_reloads_history_a_scope_refusal_skipped():
    """A token without heart_health is refused VO2 max, and the refusal is
    recorded as that history being complete. A new grant must ask again."""
    import inspect
    from pipeline import oura_client as oc
    from backend.routers import oura
    check("the scope-gated collections", oc.SCOPE_GATED_KEYS == ("cardiovascular_age", "vo2_max", "daily_spo2"))
    conn = FakeConn()
    params = []
    real = conn.execute
    conn.execute = lambda sql, p=None: (params.append(p), real(sql, p))[1]
    oc.reset_scope_gated_history(conn, 7)
    check("a reset clears history_complete for exactly those, for one person",
          len(conn.sql) == 1 and "UPDATE oura_sync_state SET history_complete = FALSE" in conn.sql[0]
          and "WHERE user_id = ? AND data_type IN (?, ?, ?)" in conn.sql[0]
          and params == [(7, "cardiovascular_age", "vo2_max", "daily_spo2")], f"{conn.sql} {params}")
    check("and leaves the commit to the caller", not conn.committed)
    src = inspect.getsource(oura)
    store = src.index("INSERT OR REPLACE INTO oauth_tokens")
    reset = src.index("reset_scope_gated_history(conn, owner_id)")
    check("the connect callback resets them in the transaction that stores the new token",
          store < reset < src.index("conn.commit()", reset) and "conn.commit()" not in src[store:reset])
    # The next sync then loads the history from the beginning.
    state = _everything_done_but_vo2()
    state["vo2_max"] = {"history_complete": False, "last_sync_date": date.today().isoformat()}
    calls, states, phases, err = _run_fake_oura_sync(state, has_sleep=True)
    v = [c for c in calls if c[0] == "get_vo2_max"]
    check("after a reset the next sync fetches VO2 max from the beginning",
          err is None and len(v) == 1 and v[0][1] == "2015-01-01", f"{err!r} {v}")


def test_an_optional_collection_that_fails_is_retried_unless_oura_gave_an_answer():
    from pipeline import oura_client as oc
    # No answer, or a 5xx: nothing is known about what Oura holds.
    for label, e in (("a timeout", oc.OuraAPIError("Oura didn't answer: timed out")),
                     ("a 503", oc.OuraAPIError("API request failed (503): x", status=503)),
                     ("a 429", oc.OuraAPIError("API request failed (429): x", status=429))):
        calls, states, phases, err = _run_fake_oura_sync(
            _everything_done_but_vo2(), has_sleep=True, fail_on="get_vo2_max", error=e)
        check(f"{label} on VO2 max does not fail the sync", err is None, repr(err))
        check(f"{label}: nothing is recorded for it, so the next sync loads the history again",
              "vo2_max" not in [k for k, _ in states], str(states))
        check(f"{label}: the collections after it still sync",
              "heart_rate" in [k for k, _ in states], str(states))
    # 404 (no such collection for this ring), 401/403 (the grant doesn't cover
    # it), 426 (their Oura app is too old to share it).
    for status in (401, 403, 404, 426):
        calls, states, phases, err = _run_fake_oura_sync(
            _everything_done_but_vo2(), has_sleep=True, fail_on="get_vo2_max",
            error=oc.OuraAPIError(f"API request failed ({status}): x", status=status))
        check(f"a {status} is an answer: no error, history complete, not asked for from 2015 every sync",
              err is None and ("vo2_max", {"history_complete": True}) in states, f"{err!r} {states}")
    check("an error that isn't Oura's answer at all is retried too", oc.is_transient(RuntimeError("boom")))
    # The rule is every optional collection's, in an ordinary incremental sync too.
    done = _everything_done_but_vo2()
    done["vo2_max"] = {"history_complete": True, "last_sync_date": date.today().isoformat()}
    calls, states, phases, err = _run_fake_oura_sync(
        done, has_sleep=True, fail_on="get_tags", error=oc.OuraAPIError("API request failed (502): x", status=502))
    saved_keys = [k for k, _ in states]
    check("a 5xx on tags in an incremental sync: no error, nothing recorded for tags, the rest still syncs",
          err is None and "tags" not in saved_keys and "vo2_max" in saved_keys and "heart_rate" in saved_keys,
          f"{err!r} {saved_keys}")

    class Resp:
        status_code, text = 404, "nope"

    client = oc.OuraClient.__new__(oc.OuraClient)
    client.is_authenticated = lambda: True
    client._get = lambda url, params: Resp()
    try:
        client._api_request("vO2_max", {})
        check("a refused request raises", False)
    except oc.OuraAPIError as e:
        check("the API error carries Oura's status", e.status == 404, repr(e.status))
    check("an error with no answer carries none", oc.OuraAPIError("x").status is None)


def test_vo2_max_upsert_keeps_only_usable_estimates():
    from pipeline import oura_client as oc

    class Rec:
        def __init__(self):
            self.rows = []

        def execute(self, sql, params=None):
            self.rows.append((sql, params))

    db = Rec()
    good = {"id": "doc1", "day": "2026-11-03", "timestamp": "2026-11-03T08:00:00+00:00", "vo2_max": 47}
    check("a good estimate is stored", oc._upsert_vo2_max(db, good, 7) is True and len(db.rows) == 1)
    sql, params = db.rows[0]
    check("for its person, keyed on person and document id",
          params == (7, "doc1", "2026-11-03", 47.0, "2026-11-03T08:00:00+00:00")
          and "ON CONFLICT (user_id, id)" in sql and "INTO oura_vo2_max" in sql, f"{params} {sql}")
    for label, item in (("no value", {**good, "vo2_max": None}),
                        ("a value below the plausible range", {**good, "vo2_max": 0}),
                        ("a value above it", {**good, "vo2_max": 250}),
                        ("a value that isn't a number", {**good, "vo2_max": "47"}),
                        ("a boolean", {**good, "vo2_max": True}),
                        ("no id", {**good, "id": None}),
                        ("no day", {**good, "day": None})):
        n = len(db.rows)
        check(f"{label}: not stored and not counted", oc._upsert_vo2_max(db, item, 7) is False and len(db.rows) == n)
    import inspect
    check("the health payload is not kept as raw JSON", "raw_json" not in inspect.getsource(oc._upsert_vo2_max))
    n = len(db.rows)
    check("a timestamp that isn't a string is stored as bounded text, not passed through",
          oc._upsert_vo2_max(db, {**good, "timestamp": {"a": "x" * 100}}, 7) is True
          and isinstance(db.rows[n][1][4], str) and len(db.rows[n][1][4]) <= 40, str(db.rows[n][1]))
    check("no timestamp stays null", oc._upsert_vo2_max(db, {**good, "timestamp": None}, 7) and db.rows[-1][1][4] is None)
    src = inspect.getsource(oc.sync_oura_data)
    check("a skipped optional collection logs Oura's status, not its response body",
          "type(e).__name__}, status" in src and "unavailable ({e})" not in src)


# ─── Daily SpO2 & breathing disturbances ──────────────────────────────


def test_daily_spo2_is_synced_backfilled_and_validated():
    import inspect
    from pipeline import oura_client as oc
    from backend.services import oura_webhooks as W
    from backend.routers import oura as O

    check("daily_spo2 is a collection the sync fetches, and optional",
          ("blood oxygen", "daily_spo2", "get_daily_spo2", "_upsert_daily_spo2", True) in oc._COLLECTIONS)
    check("its history is loaded like any collection's", "daily_spo2" in oc._ALL_KEYS)
    check("daily_spo2 is in Oura webhook subscriptions", "daily_spo2" in W.DATA_TYPES)
    check("webhook targeted sync handles daily_spo2",
          "data_type == 'daily_spo2'" in inspect.getsource(O._run_targeted_sync))
    check("receive_webhook spawns targeted sync with bound user principal",
          "db_context.spawn(" in inspect.getsource(O.receive_webhook)
          and "as_user_id=owner" in inspect.getsource(O.receive_webhook))

    asked = []
    client = oc.OuraClient.__new__(oc.OuraClient)
    client._fetch_paginated = lambda endpoint, s=None, e=None, **kw: asked.append((endpoint, s, e)) or iter(())
    client.get_daily_spo2("2015-01-01", "2026-11-28")
    check("the endpoint is Oura's daily_spo2",
          asked == [("daily_spo2", "2015-01-01", "2026-11-28")], str(asked))

    # Already-connected user backfills daily_spo2 from 2015 without re-importing other collections.
    done_but_spo2 = {k: {"history_complete": True, "last_sync_date": date.today().isoformat()}
                     for k in oc._ALL_KEYS if k != "daily_spo2"}
    stored = []
    saved = oc._upsert_daily_spo2
    oc._upsert_daily_spo2 = lambda db, item, uid: stored.append((item["id"], uid))
    try:
        calls, states, phases, err = _run_fake_oura_sync(
            done_but_spo2, has_sleep=True,
            items={"get_daily_spo2": [{"id": "s1", "day": "2024-05-01",
                                       "spo2_percentage": {"average": 97.4},
                                       "breathing_disturbance_index": 1}]})
    finally:
        oc._upsert_daily_spo2 = saved
    check("daily_spo2 backfill has no error", err is None, repr(err))
    sp = [c for c in calls if c[0] == "get_daily_spo2"]
    check("daily_spo2 is fetched once from HISTORICAL_START",
          len(sp) == 1 and sp[0][1] == "2015-01-01", str(sp))
    check("daily_spo2 rows are stored for that user", stored == [("s1", 1)], str(stored))
    check("daily_spo2 history is marked complete",
          ("daily_spo2", {"history_complete": True}) in states, str(states))
    check("nothing else is re-imported from 2015",
          all(c[1] > "2015-01-01" for c in calls if c[0] != "get_daily_spo2"))

    # Optional error handling for daily_spo2: 401/403/404/426 complete; 429/500/timeout stay pending.
    for status in (401, 403, 404, 426):
        calls, states, phases, err = _run_fake_oura_sync(
            done_but_spo2, has_sleep=True, fail_on="get_daily_spo2",
            error=oc.OuraAPIError(f"API request failed ({status}): x", status=status))
        check(f"daily_spo2 {status} completes history without error",
              err is None and ("daily_spo2", {"history_complete": True}) in states, f"{err!r} {states}")
    for label, e in (("timeout", oc.OuraAPIError("Oura didn't answer: timed out")),
                     ("429", oc.OuraAPIError("API request failed (429): x", status=429)),
                     ("503", oc.OuraAPIError("API request failed (503): x", status=503))):
        calls, states, phases, err = _run_fake_oura_sync(
            done_but_spo2, has_sleep=True, fail_on="get_daily_spo2", error=e)
        check(f"daily_spo2 {label} stays pending for retry",
              err is None and "daily_spo2" not in [k for k, _ in states], f"{err!r} {states}")

    # Runtime execution of _run_targeted_sync("daily_spo2")
    import pipeline.database as pd_mod
    wh_calls, wh_rows, wh_committed = [], [], []

    class FakeWhClient:
        def __init__(self, user_id=None):
            self.user_id = user_id

        def is_authenticated(self):
            return True

        def get_daily_spo2(self, start, end):
            wh_calls.append((start, end))
            return [{"id": "wh-1", "day": "2026-11-28", "spo2_percentage": {"average": 97.2},
                     "breathing_disturbance_index": 2}]

    class FakeWhConn:
        def execute(self, sql, params=None):
            wh_rows.append((sql, params))

        def commit(self):
            wh_committed.append(True)

        def close(self):
            pass

    saved_wh = (oc.OuraClient, pd_mod.get_connection)
    oc.OuraClient = FakeWhClient
    pd_mod.get_connection = lambda: FakeWhConn()
    try:
        O._run_targeted_sync(7, "daily_spo2")
    finally:
        oc.OuraClient, pd_mod.get_connection = saved_wh
    today_d = date.today()
    check("webhook targeted sync gives +2d exclusive end_date slack and commits",
          wh_calls == [((today_d - timedelta(days=2)).isoformat(), (today_d + timedelta(days=2)).isoformat())]
          and len(wh_rows) == 1 and wh_rows[0][1] == (7, "wh-1", "2026-11-28", 97.2, 2.0)
          and wh_committed == [True], (wh_calls, wh_rows, wh_committed))

    # Upsert validation.
    class Rec:
        def __init__(self):
            self.rows = []

        def execute(self, sql, params=None):
            self.rows.append((sql, params))

    db = Rec()
    good = {"id": "sp1", "day": "2026-11-27", "spo2_percentage": {"average": 97.4},
            "breathing_disturbance_index": 1}
    check("a good daily_spo2 record is stored", oc._upsert_daily_spo2(db, good, 7) is True and len(db.rows) == 1)
    sql, params = db.rows[0]
    check("keyed on (user_id, id) with both values",
          params == (7, "sp1", "2026-11-27", 97.4, 1.0)
          and "ON CONFLICT (user_id, id)" in sql and "INTO oura_daily_spo2" in sql, f"{params} {sql}")
    check("SpO2-only record (null BDI) is stored",
          oc._upsert_daily_spo2(db, {**good, "id": "sp2", "breathing_disturbance_index": None}, 7) is True
          and db.rows[-1][1] == (7, "sp2", "2026-11-27", 97.4, None))
    check("BDI-only record (null SpO2, zero BDI) is stored",
          oc._upsert_daily_spo2(db, {**good, "id": "sp3", "spo2_percentage": None,
                                     "breathing_disturbance_index": 0}, 7) is True
          and db.rows[-1][1] == (7, "sp3", "2026-11-27", None, 0.0))
    check("partial validity: valid SpO2 + implausible BDI stores SpO2 and nulls BDI",
          oc._upsert_daily_spo2(db, {**good, "id": "sp4", "breathing_disturbance_index": 150}, 7) is True
          and db.rows[-1][1] == (7, "sp4", "2026-11-27", 97.4, None))
    check("partial validity: implausible SpO2 + valid BDI stores BDI and nulls SpO2",
          oc._upsert_daily_spo2(db, {**good, "id": "sp5", "spo2_percentage": {"average": 65.0},
                                     "breathing_disturbance_index": 4}, 7) is True
          and db.rows[-1][1] == (7, "sp5", "2026-11-27", None, 4.0))
    check("exact lower/upper bounds accepted (70.0, 100.0, 0.0, 100.0)",
          oc._upsert_daily_spo2(db, {**good, "id": "sp6", "spo2_percentage": {"average": 70.0},
                                     "breathing_disturbance_index": 0.0}, 7) is True
          and oc._upsert_daily_spo2(db, {**good, "id": "sp7", "spo2_percentage": {"average": 100.0},
                                         "breathing_disturbance_index": 100.0}, 7) is True)
    for label, item in (("non-dict item", "not-a-dict"),
                        ("both null", {**good, "spo2_percentage": None, "breathing_disturbance_index": None}),
                        ("SpO2 out of range high + no BDI", {**good, "spo2_percentage": {"average": 105},
                                                             "breathing_disturbance_index": None}),
                        ("SpO2 below 70 calibration floor + no BDI", {**good, "spo2_percentage": {"average": 69.9},
                                                                      "breathing_disturbance_index": None}),
                        ("BDI negative + no SpO2", {**good, "spo2_percentage": None,
                                                    "breathing_disturbance_index": -1}),
                        ("BDI above 100 + no SpO2", {**good, "spo2_percentage": None,
                                                     "breathing_disturbance_index": 101}),
                        ("boolean values", {**good, "spo2_percentage": {"average": True},
                                            "breathing_disturbance_index": False}),
                        ("NaN/inf values", {**good, "spo2_percentage": {"average": float("nan")},
                                            "breathing_disturbance_index": float("inf")}),
                        ("no id", {**good, "id": None}),
                        ("non-string id", {**good, "id": 12345}),
                        ("NUL byte in id", {**good, "id": "abc\x00def"}),
                        ("no day", {**good, "day": None}),
                        ("non-ISO day", {**good, "day": "not-a-date"}),
                        ("NUL byte in day", {**good, "day": "2026-11-2\x00"})):
        n = len(db.rows)
        check(f"{label}: rejected", oc._upsert_daily_spo2(db, item, 7) is False and len(db.rows) == n)
    check("no raw_json stored", "raw_json" not in inspect.getsource(oc._upsert_daily_spo2))


# ─── Funnel events ────────────────────────────────────────────────────


def test_events_carry_only_allowed_properties_for_the_user_id():
    from backend.services import analytics, device_connect as dc
    sent = []
    saved = analytics.capture_user
    analytics.capture_user = lambda d, e, p=None: sent.append((d, e, p))
    try:
        dc.track(1, "device_connected", device="oura", first_time=True)
        try:
            dc.track(1, "device_connected", device="oura", weight_kg=80)
            check("a non-allowlisted property is refused", False)
        except ValueError:
            check("a non-allowlisted property is refused", True)
    finally:
        analytics.capture_user = saved
    check("sent for the user id, which goes out as their analytics id (HUD-125)",
          sent and sent[0][0] == 1, str(sent))
    for event, props in dc.EVENT_PROPS.items():
        check(f"{event}: no health-valued property names",
              not any(w in p for p in props for w in ("weight", "score", "hr", "sleep", "value")), str(props))


def test_first_sync_events_fire_only_on_a_first_sync():
    from backend.services import device_sync as ds, device_connect as dc
    from backend.utils.sync_status import SyncTracker
    sent = []
    saved = dc.track
    dc.track = lambda uid, event, **p: sent.append((event, p))
    try:
        t = SyncTracker("Oura")

        def ok_sync(**kw):
            if kw.get("on_phase"):
                kw["on_phase"]("recent", 3, {"collections_ok": 9, "records": 1234})
            return {}

        t.claim(1)
        ds.run_claimed_sync("oura", t, 1, ok_sync, lambda uid: False)
        check("first sync: completed sent", any(e == "device_first_sync_completed" for e, _ in sent), str(sent))
        p = next(p for e, p in sent if e == "device_first_sync_completed")
        check("records bucketed, not counted", p["records_bucket"] == "1k-10k", str(p))
        sent.clear()
        t.claim(1)
        ds.run_claimed_sync("oura", t, 1, ok_sync, lambda uid: True)
        check("a routine sync sends no first-sync event", not sent, str(sent))

        class Refused(Exception):
            pass

        def bad_sync(**kw):
            raise Refused("Token refresh failed")
        sent.clear()
        t.claim(1)
        ds.run_claimed_sync("oura", t, 1, bad_sync, lambda uid: False, refresh_error_types=(Refused,))
        names = [e for e, _ in sent]
        check("refresh failure reported", "device_token_refresh_failed" in names, str(names))
        f = next(p for e, p in sent if e == "device_first_sync_failed")
        check("failure carries only the error class", f.get("error_class") == "Refused", str(f))
        check("the status says to reconnect", "Reconnect" in (t.get(1).get("error") or ""), str(t.get(1)))
    finally:
        dc.track = saved


# ─── Sync status ──────────────────────────────────────────────────────


def test_claiming_is_exclusive_and_a_stall_releases_it():
    from backend.utils.sync_status import SyncTracker, STALE_AFTER_S
    t = SyncTracker("Oura")
    check("first claim wins", t.claim(5))
    check("second is refused", not t.claim(5))
    t._age(5, STALE_AFTER_S + 1)
    st = t.get(5)
    check("a stalled sync reads as not running, with an error", not st["running"] and st["error"], str(st))
    check("and can be claimed again", t.claim(5))


def test_durable_state():
    from backend.services.device_sync import sync_state
    check("running", sync_state({"running": True}, True, False) == "running")
    check("failed", sync_state({"error": "x"}, True, False) == "failed")
    check("interrupted after a reload", sync_state({}, True, False) == "interrupted")
    check("complete", sync_state({}, True, True) == "complete")
    check("idle when not connected", sync_state({}, False, False) == "idle")


def _run():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            try:
                fn()
            except Exception as e:
                import traceback
                traceback.print_exc()
                failures.append(name)
                print(f"  FAIL {name}: {type(e).__name__}: {e}")
    print()
    if failures:
        print(f"\033[31m{len(failures)} failed\033[0m: {', '.join(failures)}")
        return 1
    print("\033[32mall passed\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
