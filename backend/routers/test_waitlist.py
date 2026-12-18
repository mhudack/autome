#!/usr/bin/env python3
"""The waitlist (HUD-17) and the database-backed allowlist (HUD-16).

`python backend/routers/test_waitlist.py`. No database: statements go to a
fake that records them and answers what each test sets up.
"""

import contextlib
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from fastapi import HTTPException  # noqa: E402

from backend.auth import config as C  # noqa: E402
from backend.auth.token_manager import token_manager  # noqa: E402
from backend.routers import waitlist as W  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


class FakeConn:
    def __init__(self, answers=None):
        self.sql: list[tuple[str, tuple]] = []
        self.answers = list(answers or [])
        # Spent waitlist tokens (HUD-105), kept apart from the scripted
        # answers so each test's script stays about the waitlist table.
        self.spent: set[str] = set()

    def execute(self, sql, params=()):
        q = " ".join(sql.split())
        if "oauth_states" in q:
            return self._states(q, tuple(params or ()))
        self.sql.append((q, tuple(params or ())))
        answer = self.answers.pop(0) if self.answers else None

        class R:
            def fetchone(_):
                return answer[0] if isinstance(answer, list) and answer else answer

            def fetchall(_):
                return answer if isinstance(answer, list) else ([] if answer is None else [answer])

            rowcount = 1
        return R()

    def _states(self, q, params):
        hit = None
        if q.startswith("SELECT 1 FROM oauth_states"):
            hit = {"?column?": 1} if params[0] in self.spent else None
        elif q.startswith("INSERT INTO oauth_states"):
            assert params[2] == "waitlist_spent", params
            hit = None if params[0] in self.spent else {"state": params[0]}
            self.spent.add(params[0])
        elif q.startswith("DELETE FROM oauth_states"):
            self.spent.discard(params[0])
        else:
            raise AssertionError(f"unexpected oauth_states statement: {q}")

        class R:
            def fetchone(_):
                return hit
        return R()

    def commit(self):
        pass


class Req:
    """A request from the browser holding the waitlist binding cookie."""
    def __init__(self, cookies=None):
        self.cookies = dict(cookies or {})
        self.headers = {}


AID = "5d3c2b1a-0f9e-4d8c-a7b6-c5d4e3f2a1b0"   # the analytics id the fakes hand out (HUD-125)

@contextlib.contextmanager
def using(conn):
    saved = W.get_db_context
    W.get_db_context = contextlib.contextmanager(lambda: (yield conn))
    events: list[tuple] = []
    saved_cap = (W.analytics.capture, W.analytics.capture_email, W.analytics.capture_user,
                 W.analytics.id_for_new_row)
    # capture() gets an analytics id; capture_email() an address it only
    # looks the id up by (HUD-125). Both are recorded as sent.
    W.analytics.capture = lambda d, e, p=None: events.append((d, e, p or {}))
    W.analytics.capture_email = lambda d, e, p=None: events.append((d, e, p or {}))
    W.analytics.capture_user = lambda d, e, p=None: events.append((d, e, p or {}))
    W.analytics.id_for_new_row = lambda conn, email: AID
    # Email (HUD-55) has its own tests (backend/services/mail/); here the
    # outbox is a recorder, so these fakes' scripted answers stay theirs.
    saved_mail = W.mail
    W.mail = _MailRecorder()
    try:
        yield events
    finally:
        W.get_db_context = saved
        (W.analytics.capture, W.analytics.capture_email, W.analytics.capture_user,
         W.analytics.id_for_new_row) = saved_cap
        W.mail = saved_mail


class _MailRecorder:
    last = None

    def __init__(self):
        self.queued, self.kicks = [], 0
        _MailRecorder.last = self

    def enqueue(self, conn, kind, to, context=None, dedupe_key="", **kw):
        from backend.services.mail.outbox import Enqueued
        self.queued.append((kind, to, dedupe_key))
        return Enqueued(len(self.queued), "pending")

    def kick_after_commit(self):
        self.kicks += 1


from fastapi import Response  # noqa: E402
from backend.utils import oauth_binding as B  # noqa: E402

NONCE, TAG = B.new_waitlist()
BROWSER = {B.waitlist_cookie(): NONCE}


def mint(email="New@Example.com", name="New Person", tag=TAG):
    return token_manager.create_waitlist_token(email, name, binding=tag)


def join(cookies=BROWSER, response=None, **kw):
    base = dict(token=mint(), tracks=["oura"], ai="claude")
    base.update(kw)
    return W.join_waitlist(W.WaitlistJoin(**base), Req(cookies), response or Response())


def lookup(token, cookies=BROWSER):
    return W.waitlist_token(W.TokenBody(token=token), Req(cookies))


def refused(fn, detail, status=422):
    try:
        fn()
    except HTTPException as e:
        return e.status_code == status and e.detail == detail
    except Exception as e:  # pydantic
        return detail == "pydantic" and type(e).__name__ == "ValidationError"
    return False


# ─── HUD-17 / HUD-54 ──────────────────────────────────────────────────

def test_validation():
    with using(FakeConn([{"id": 1, "inserted": True}] * 20)):
        check("unknown tracker refused", refused(lambda: join(tracks=["unknown_service"]), "invalid_tracks"))
        check("'nothing' with others refused", refused(lambda: join(tracks=["nothing", "oura"]), "invalid_tracks"))
        check("no trackers refused", refused(lambda: join(tracks=[]), "pydantic"))
        check("bad AI value refused", refused(lambda: join(ai="gemini"), "pydantic"))
        check("unknown country refused", refused(lambda: join(country="XX"), "invalid_country"))
        check("tracks_other over 40 refused", refused(lambda: join(tracks=["other"], tracks_other="x" * 41), "pydantic"))
        check("new service options accepted",
              join(tracks=["apple_watch", "google_health", "samsung_health", "fitbit", "strong"])["ok"] is True)
        check("anyone may join: no country is fine", join(country=None)["ok"] is True)
        check("anyone may join: any real country is fine", join(country="gb")["ok"] is True)


def test_email_entry_and_no_overwrite_of_verified_or_reviewed():
    """Typed email joins work directly without Google sign-in, validate email,
    never return analytics_id or set person properties, and never overwrite a
    Google-verified or already-reviewed row."""
    conn = FakeConn([None, {"id": 1, "inserted": True}])
    with using(conn) as events:
        check("missing email and token: invalid_email",
              refused(lambda: join(token=None, email=None), "invalid_email"))
        check("malformed email refused",
              refused(lambda: join(token=None, email="not-an-email"), "invalid_email"))
        check("a garbage token: token_expired", refused(lambda: join(token="garbage"), "token_expired"))
        session = token_manager.create_session_token("a@b.com", "", "")
        check("a session token isn't a waitlist token", refused(lambda: join(token=session), "token_expired"))
        out = join(token=None, email="  Typed@Example.com ", tracks=["oura"], ai="claude", entry="landing")
    check("typed email returns {ok: True} with no analytics_id", out == {"ok": True}, str(out))
    ins = [s for s in conn.sql if "INSERT INTO waitlist" in s[0]]
    check("stored lowercase and unverified",
          len(ins) == 1 and ins[0][1][0] == "typed@example.com" and ins[0][1][1] is None and ins[0][1][2] is False)
    check("analytics marks unverified and sets no $set_once person props",
          len(events) == 1 and events[0][2]["email_verified"] is False and "$set_once" not in events[0][2])

    # Must not overwrite a Google-verified row or an approved/declined/revoked row,
    # and must return the identical {ok: True} so nothing is enumerable.
    for existing in ({"email_verified": True, "status": "pending"},
                     {"email_verified": False, "status": "approved"},
                     {"email_verified": False, "status": "declined"}):
        c2 = FakeConn([existing])
        with using(c2) as ev2:
            r2 = join(token=None, email="protected@example.com")
        check(f"no overwrite when {existing}",
              r2 == {"ok": True} and not any("INSERT INTO waitlist" in q for q, _ in c2.sql) and not ev2)


def test_same_answer_new_or_repeat_and_no_values_in_events():
    conn = FakeConn([{"id": 1, "inserted": True}, {"id": 1, "inserted": False}])
    with using(conn) as events:
        a = join(tracks=["other", "withings"], tracks_other="my scale", invite_code="FRIEND-1",
                 channel_first={"utm_source": "x", "evil": "y"}, country="US", entry="landing")
        b = join()
    check("identical response for new and existing, with the analytics id to identify with",
          a == b == {"ok": True, "analytics_id": AID}, str((a, b)))
    ins = conn.sql[0]
    check("email stored lowercase and verified", ins[1][0] == "new@example.com" and ins[1][2] is True)
    check("channel keys allowlisted", '"evil"' not in ins[1][10] and '"utm_source": "x"' in ins[1][10], str(ins[1][10]))
    check("an invite code takes attribution priority", '"source": "invite"' in ins[1][10])
    check("upsert keeps first touch and created_at",
          "WHEN waitlist.channel_first = '{}'::jsonb THEN EXCLUDED.channel_first" in ins[0] and "created_at =" not in ins[0])
    check("an invite on resubmit takes attribution", "THEN waitlist.channel_first || '{\"source\": \"invite\"}'::jsonb" in ins[0])
    props = events[0][2]
    flat = repr(props)
    check("event carries no email or free text", "example.com" not in flat and "my scale" not in flat and "FRIEND" not in flat, flat)
    check("event has the funnel fields", props["entry"] == "landing" and props["country"] == "US"
          and props["tracks_count"] == 2 and props["invite_code_present"] is True and props["first_time"] is True)
    check("repeat marked not first time", events[1][2]["first_time"] is False)
    check("every join is verified and sets person properties",
          all(e[2]["email_verified"] is True and "$set_once" in e[2] for e in events))
    check("distinct id is the analytics id, never the address (HUD-125)", events[0][0] == AID, str(events[0][0]))
    check("the row stores that id", ins[1][-1] == AID)


def test_token_flow():
    t = mint("Someone@Gmail.com", "Some One")
    conn = FakeConn([{"id": 1, "inserted": True}])
    with using(conn):
        check("token decodes to the verified address (POST body)",
              lookup(t) == {"email": "someone@gmail.com", "name": "Some One"})
        join(email="typed@else.com", token=t)
    params = conn.sql[0][1]
    check("the token's address is the row; a typed one is ignored",
          params[0] == "someone@gmail.com" and params[1] == "Some One" and params[2] is True)
    with using(FakeConn()):
        try:
            lookup("garbage")
            check("a bad token is refused", False)
        except HTTPException as e:
            check("a bad token is refused", e.status_code == 400)
    from jose import jwt
    from datetime import datetime, timedelta, timezone
    old = jwt.encode({"sub": "x@y.com", "email": "x@y.com", "name": "", "token_type": "waitlist",
                      "iat": datetime.now(timezone.utc) - timedelta(hours=2),
                      "exp": datetime.now(timezone.utc) - timedelta(hours=1)},
                     token_manager.secret_key, algorithm=token_manager.algorithm)
    check("an expired token is refused", token_manager.decode_waitlist_token(old) is None)


# ─── HUD-105: the token works once, briefly, in one browser ──────────

def test_the_token_is_bound_to_the_browser():
    t = mint()
    conn = FakeConn([{"id": 1, "inserted": True}] * 3)
    with using(conn):
        check("no binding cookie (the link opened anywhere else): the lookup is refused",
              refused(lambda: lookup(t, cookies={}), "invalid or expired", 400))
        other_nonce, _ = B.new_waitlist()
        check("someone else's binding cookie: refused",
              refused(lambda: lookup(t, cookies={B.waitlist_cookie(): other_nonce}), "invalid or expired", 400))
        check("the join is refused the same way",
              refused(lambda: join(token=t, cookies={}), "token_expired"))
        check("the right browser: the address comes back", lookup(t)["email"] == "new@example.com")
    check("nothing written for the refusals, nothing spent", not conn.sql and not conn.spent)
    from jose import jwt
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    old = jwt.encode({"sub": "x@y.com", "email": "x@y.com", "name": "", "token_type": "waitlist",
                      "iat": now, "exp": now + timedelta(minutes=5)},
                     token_manager.secret_key, algorithm=token_manager.algorithm)
    with using(FakeConn()):
        check("a token from before HUD-105 (no binding, no id): refused",
              refused(lambda: lookup(old), "invalid or expired", 400))
    check("the tag in the token is not the nonce", TAG != NONCE and NONCE not in t)


def test_the_token_is_single_use():
    t = mint()
    conn = FakeConn([{"id": 1, "inserted": True}, {"id": 1, "inserted": False}])
    with using(conn):
        resp = Response()
        check("first join with it: ok", join(token=t, response=resp)["ok"] is True)
        check("the binding cookie is cleared with it",
              any(B.waitlist_cookie() in v.decode() and "Max-Age=0" in v.decode()
                  for k, v in resp.raw_headers if k.decode().lower() == "set-cookie"))
        check("a second join with the same token: refused",
              refused(lambda: join(token=t), "token_expired"))
        check("and the lookup too", refused(lambda: lookup(t), "invalid or expired", 400))
    check("one waitlist write", sum("INSERT INTO waitlist" in q for q, _ in conn.sql) == 1)
    t2 = mint()
    conn = FakeConn()
    with using(conn):
        check("a join that fails validation doesn't spend the token",
              refused(lambda: join(token=t2, tracks=["unknown_service"]), "invalid_tracks") and not conn.spent)


def test_the_token_is_short_lived():
    check("fifteen minutes", token_manager.WAITLIST_TOKEN_MINUTES == 15)
    claims = token_manager.decode_waitlist_token(mint())
    check("and says so", 14 * 60 <= (claims.exp - claims.iat).total_seconds() <= 15 * 60)
    check("each token has its own id", mint() != mint() and bool(claims.jti))


def test_join_the_waitlist_is_a_google_sign_in():
    import inspect
    from backend.routers import auth
    check("login accepts intent", "intent" in inspect.signature(auth.login).parameters)
    check("mobile login accepts intent", "intent" in inspect.signature(auth.mobile_login).parameters)


def test_refused_sign_in_goes_to_the_waitlist():
    import inspect
    from backend.routers import auth
    src = inspect.getsource(auth)
    i = src.find("create_waitlist_token")
    check("callback redirects a refused sign-in to /waitlist with the token in the fragment",
          i != -1 and 'frag = f"token=' in src[i:i + 400] and "/waitlist#{frag}" in src[i:i + 2600]
          and "/waitlist?token=" not in src)
    check("no users row before the gate", src.find("create_waitlist_token") < src.find("INSERT INTO users"))


def test_approve_grants_access_and_reports():
    from datetime import datetime, timedelta, timezone
    created = datetime.now(timezone.utc) - timedelta(days=3)
    conn = FakeConn([[{"id": 7, "email": "Ann@Example.com", "created_at": created, "status": "pending", "fit_score": 6}]])
    forgot = []
    saved = W.auth_config.forget_grants
    W.auth_config.forget_grants = lambda: forgot.append(1)
    try:
        with using(conn) as events:
            out = W.approve_waitlist(W.Ids(ids=[7]), user=W.User("ops@x.com", "", "", 1, "ops@x.com"))
    finally:
        W.auth_config.forget_grants = saved
    check("row approved, with the address for Copy emails",
          out["approved"] == [7] and out["emails"] == ["ann@example.com"])
    grant = [s for s in conn.sql if "INSERT INTO access_grants" in s[0]]
    # Written through services/access.grant_access (the one grant path, which
    # also fires access_granted): source and address are parameters.
    check("an access grant is written, source waitlist",
          grant and "waitlist" in grant[0][1] and grant[0][1][0] == "ann@example.com")
    check("the grant cache is dropped so it applies at once", forgot == [1])
    check("waitlist_approved has only allowed props",
          events and set(events[0][2]) == {"days_waited", "fit_score_bucket", "source"} and events[0][2]["days_waited"] == 3
          and events[0][2]["fit_score_bucket"] == "high")
    check("approve is idempotent (skips approved rows in SQL)", "status <> 'approved'" in conn.sql[0][0])


def test_first_sign_in_fires_once():
    from datetime import datetime, timedelta, timezone
    conn = FakeConn([{"created_at": datetime.now(timezone.utc) - timedelta(days=2), "source": "waitlist"}, None])
    with using(conn) as events:
        W.note_sign_in("Ann@Example.com")
        W.note_sign_in("Ann@Example.com")
    check("fires on the first sign-in only", [e[1] for e in events] == ["first_sign_in"])
    check("with days and source", events[0][2] == {"days_since_approved": 2, "grant_source": "waitlist"})
    check("guarded in SQL by first_sign_in_at IS NULL", "first_sign_in_at IS NULL" in conn.sql[0][0])


# ─── HUD-16: the gate reads access_grants ─────────────────────────────

def _cfg(grants=None, fail=False, env=(), any_user=False):
    c = C.AuthConfig.from_env()
    c.allowed_users = list(env)
    c.allow_any_google_user = any_user
    state = {"grants": set(grants or ()), "fail": fail, "reads": 0}

    def loader():
        state["reads"] += 1
        if state["fail"]:
            raise RuntimeError("db down")
        return set(state["grants"])
    c.grants_loader = loader
    return c, state


def test_the_table_decides():
    c, s = _cfg(grants={"ann@example.com"}, env=["env-only@example.com"])
    check("a granted address is allowed", c.is_email_allowed("ANN@example.com"))
    check("the env list no longer admits once the table is readable", not c.is_email_allowed("env-only@example.com"))
    c, s = _cfg(grants=set())
    check("an empty table admits nobody", not c.is_email_allowed("ann@example.com"))
    c, s = _cfg(grants=set(), any_user=True)
    check("…unless ALLOW_ANY_GOOGLE_USER", c.is_email_allowed("anyone@example.com"))


def test_cache_and_revocation():
    c, s = _cfg(grants={"ann@example.com"})
    c.is_email_allowed("ann@example.com"); c.is_email_allowed("ann@example.com")
    check("cached: one read for many checks", s["reads"] == 1)
    s["grants"] = set()  # revoked in the table
    check("within the window the old answer stands", c.is_email_allowed("ann@example.com"))
    c._grants_at = time.monotonic() - C.GRANTS_TTL_S - 1
    check("after the window the revocation lands", not c.is_email_allowed("ann@example.com"))
    s["grants"] = {"bob@example.com"}
    c.forget_grants()
    check("forget_grants applies a new grant at once", c.is_email_allowed("bob@example.com"))


def test_unreadable_table():
    c, s = _cfg(fail=True, env=["seed@example.com"])
    check("never read: falls back to ALLOWED_USERS", c.is_email_allowed("seed@example.com"))
    check("…and only that", not c.is_email_allowed("other@example.com"))
    c, s = _cfg(grants={"ann@example.com"}, env=["seed@example.com"])
    c.is_email_allowed("ann@example.com")
    s["fail"] = True
    c._grants_at = time.monotonic() - C.GRANTS_TTL_S - 1
    check("after a good read, an outage keeps the last good set", c.is_email_allowed("ann@example.com")
          and not c.is_email_allowed("seed@example.com"))
    reads = s["reads"]
    c.is_email_allowed("ann@example.com")
    check("and doesn't retry on every request", s["reads"] == reads)


def test_the_migrations():
    import importlib
    m151 = importlib.import_module("backend.migrations.m151_access_grants")
    m152 = importlib.import_module("backend.migrations.m152_waitlist")
    check("numbered after the live 150", m151.MIGRATION_VERSION == 151 and m152.MIGRATION_VERSION == 152)
    os.environ["ALLOWED_USERS"] = "A@x.com, b@y.com"
    conn = FakeConn()
    try:
        m151.migrate(conn)
    finally:
        os.environ.pop("ALLOWED_USERS", None)
    seeds = [s for s in conn.sql if "INSERT INTO access_grants" in s[0]]
    check("seeds every ALLOWED_USERS address, lowercase", [s[1][0] for s in seeds] == ["a@x.com", "b@y.com"])
    check("seeded grants count as already signed in", all("first_sign_in_at" in s[0] for s in seeds))
    src = open(os.path.join(ROOT, "backend", "migrations", "m152_waitlist.py")).read()
    check("no US-only column", "us_resident" not in src and "country" in src)


def test_admin_filters_are_server_side():
    conn = FakeConn([[], []])
    with using(conn):
        out = W.list_waitlist(user=None, status="pending", tracks="oura", tracks_min=None, has_blood_test=True, ai="claude",
                              utm_source="x", invite=True, country="us", email_verified=True, limit=1000)
    q, params = conn.sql[0]
    for frag in ("status = %s", "jsonb_exists(tracks, %s)", "has_blood_test = %s", "ai = %s",
                 "channel_first->>'utm_source' = %s", "country = %s", "email_verified = %s", "invite_code IS NOT NULL"):
        check(f"filter in SQL: {frag}", frag in q)
    check("country upper-cased", "US" in params)
    check("counts for every status", set(out["counts"]) == {"pending", "approved", "declined", "revoked"})


def test_rate_limits_count_visitors_not_the_proxy():
    from backend.middleware import rate_limit as R

    class Req:
        def __init__(self, xff, host):
            self.headers = {"x-forwarded-for": xff} if xff else {}
            self.client = type("C", (), {"host": host})()
    check("visitor from the forwarded header", R.caller_key(Req("203.0.113.9", "172.16.8.186")) == "203.0.113.9")
    check("first entry of a chain", R.caller_key(Req("203.0.113.9, 172.16.8.186", "172.16.8.186")) == "203.0.113.9")
    check("no header: the peer", R.caller_key(Req("", "10.0.0.1")) == "10.0.0.1")
    check("waitlist limits", str(R.LIMITS[("POST", "/api/waitlist")]) == "30/3600s"
          and str(R.LIMITS[("POST", "/api/waitlist/token")]) == "60/3600s")
    caddy = open(os.path.join(ROOT, "Caddyfile")).read()
    check("Caddy forwards Cloudflare's visitor address", "header_up X-Forwarded-For {http.request.header.CF-Connecting-IP}" in caddy)


def test_the_tables_are_denied_to_the_sql_tool():
    src = open(os.path.join(ROOT, "mcp_server", "dna_server.py")).read()
    block = src[src.index("_SQL_DENIED_TABLES = {"):src.index("_SQL_SHARED_TABLES")]
    check("access_grants and waitlist are denied", '"access_grants"' in block and '"waitlist"' in block)


def _run():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            try:
                fn()
            except Exception as e:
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
