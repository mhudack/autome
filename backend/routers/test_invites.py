#!/usr/bin/env python3
"""Invite codes (HUD-18), revoke and the access list (HUD-19), and MCP as a
front door (HUD-23).

`python backend/routers/test_invites.py`. No database: statements go to a
fake that records them and answers what each test sets up. The real-Postgres
race (two redeems of one code at once) is checked separately against a
throwaway database; here the SQL shape that makes it safe is pinned.
"""

import contextlib
import inspect
import os
import sys
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from fastapi import HTTPException  # noqa: E402

from backend.auth.token_manager import token_manager  # noqa: E402
from backend.services import invites as inv  # noqa: E402

failures: list[str] = []
NOW = datetime.now(timezone.utc)


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


class FakeConn:
    """Answers queries in order; records every statement."""

    def __init__(self, answers=None):
        self.sql: list[tuple[str, tuple]] = []
        self.answers = list(answers or [])

    def execute(self, sql, params=()):
        self.sql.append((" ".join(sql.split()), tuple(params or ())))
        answer = self.answers.pop(0) if self.answers else None

        class R:
            def fetchone(_):
                return answer[0] if isinstance(answer, list) and answer else (None if isinstance(answer, list) else answer)

            def fetchall(_):
                return answer if isinstance(answer, list) else ([] if answer is None else [answer])
        return R()

    def commit(self):
        pass

    def has(self, fragment):
        return any(fragment in s for s, _ in self.sql)


@contextlib.contextmanager
def patched(module, conn, allowed=False):
    """Route `module`'s database and analytics to fakes; fix the allow-list."""
    saved_db = module.get_db_context
    module.get_db_context = contextlib.contextmanager(lambda: (yield conn))
    events: list[tuple] = []
    saved_cap = (inv.analytics.capture, inv.analytics.capture_email, inv.analytics.capture_user,
                 inv.analytics.id_for_new_row)
    # capture_email() gets the address only to look up its analytics id;
    # it's never sent (HUD-125). Recorded the same as capture().
    inv.analytics.capture = lambda d, e, p=None: events.append((d, e, p or {}))
    inv.analytics.capture_email = lambda d, e, p=None: events.append((d, e, p or {}))
    inv.analytics.capture_user = lambda d, e, p=None: events.append((d, e, p or {}))
    inv.analytics.id_for_new_row = lambda conn, email: "5d3c2b1a-0f9e-4d8c-a7b6-c5d4e3f2a1b0"
    saved_allowed, saved_forget = inv.auth_config.is_email_allowed, inv.auth_config.forget_grants
    inv.auth_config.is_email_allowed = lambda e: allowed
    forgot = []
    inv.auth_config.forget_grants = lambda: forgot.append(1)
    try:
        yield events, forgot
    finally:
        module.get_db_context = saved_db
        (inv.analytics.capture, inv.analytics.capture_email, inv.analytics.capture_user,
         inv.analytics.id_for_new_row) = saved_cap
        inv.auth_config.is_email_allowed = saved_allowed
        inv.auth_config.forget_grants = saved_forget


def code_row(**over):
    row = {"code": "ABCD2345", "inviter_user_id": 9, "reason": "activation",
           "created_at": NOW - timedelta(days=2), "expires_at": NOW + timedelta(days=28),
           "revoked_at": None, "redeemed_at": None}
    row.update(over)
    return row


# ─── Codes ────────────────────────────────────────────────────────────


def test_codes_are_readable():
    codes = {inv.new_code() for _ in range(200)}
    check("8 characters", all(len(c) == 8 for c in codes))
    check("no look-alikes (0 O 1 I L U)", not any(ch in c for c in codes for ch in "0O1ILU"))
    check("normalize forgives case, spaces and dashes", inv.normalize(" abcd-2345 ") == "ABCD2345")
    check("normalize refuses junk", inv.normalize("'; drop") is None and inv.normalize("") is None)
    check("states", inv.code_state(code_row()) == "unused"
          and inv.code_state(code_row(redeemed_at=NOW)) == "joined"
          and inv.code_state(code_row(revoked_at=NOW)) == "revoked"
          and inv.code_state(code_row(expires_at=NOW - timedelta(seconds=1))) == "expired")


# ─── Redeem ───────────────────────────────────────────────────────────


def test_redeem_grants_once_under_a_lock():
    conn = FakeConn([code_row(), None, {"id": 42}, None, None])
    with patched(inv, conn) as (events, forgot):
        r = inv.redeem("abcd-2345", "New@Person.com", path="signin")
    check("granted", r.outcome == "granted" and r.inviter_user_id == 9)
    check("the code row is locked (FOR UPDATE)", conn.sql[0][0].endswith("FOR UPDATE"))
    check("the grant is checked under the lock", "FROM access_grants" in conn.sql[1][0])
    ins = [s for s in conn.sql if "INSERT INTO access_grants" in s[0]]
    check("grant written: source invite, traceable to inviter and code",
          ins and "'invite'" in ins[0][0] and ins[0][1] == ("new@person.com", "invite:ABCD2345", 9, "ABCD2345",
                                                            "5d3c2b1a-0f9e-4d8c-a7b6-c5d4e3f2a1b0"))
    check("code marked used with the grant", conn.has("UPDATE invite_codes SET redeemed_at = now()"))
    check("a waitlist row is settled", conn.has("UPDATE waitlist SET status = 'approved'"))
    check("applies at once", forgot == [1])
    names = [e[1] for e in events]
    check("invite_accepted and access_granted", names == ["invite_accepted", "access_granted"], names)
    acc = events[0][2]
    check("invite_accepted props", set(acc) == {"path", "days_since_issued", "inviter_activated"}
          and acc["path"] == "signin" and acc["days_since_issued"] == 2 and acc["inviter_activated"] is True)
    check("access_granted props", events[1][2] == {"source": "invite", "has_inviter": True})


def test_redeem_for_someone_on_the_waitlist_is_an_approval():
    # HUD-56: the waitlist row is approved by the invite, so the funnel
    # records the approval too, marked as coming from an invite.
    waited = {"created_at": NOW - timedelta(days=6), "fit_score": 5}
    conn = FakeConn([code_row(), None, {"id": 42}, None, waited])
    with patched(inv, conn) as (events, _):
        r = inv.redeem("ABCD2345", "waiting@person.com", path="waitlist")
    upd = [s for s in conn.sql if s[0].startswith("UPDATE waitlist")]
    check("granted", r.outcome == "granted")
    check("the approval returns what the event needs", upd and "RETURNING created_at" in upd[0][0])
    check("and clears a past decline or revoke, as an operator approval does",
          upd and "declined_at = NULL, declined_by = NULL, revoked_at = NULL, revoked_by = NULL" in upd[0][0])
    names = [e[1] for e in events]
    check("invite_accepted, access_granted, waitlist_approved",
          names == ["invite_accepted", "access_granted", "waitlist_approved"], names)
    props = events[-1][2] if events else {}
    check("waitlist_approved props match an operator's, source invite",
          props == {"days_waited": 6, "fit_score_bucket": "high", "source": "invite"}, props)
    check("looked up by the redeeming address (sent as its analytics id)",
          events and events[-1][0] == "waiting@person.com")


def test_redeem_refuses_dead_codes_without_granting():
    for label, row in (("unknown", None), ("used", code_row(redeemed_at=NOW)),
                       ("revoked", code_row(revoked_at=NOW)),
                       ("expired", code_row(expires_at=NOW - timedelta(hours=1)))):
        conn = FakeConn([row])
        with patched(inv, conn) as (events, _):
            r = inv.redeem("ABCD2345", "x@y.com", path="signin")
        check(f"{label}: invalid, nothing written",
              r.outcome == "invalid" and not conn.has("INSERT INTO access_grants") and not events)


def test_an_admitted_address_does_not_spend_a_code():
    conn = FakeConn()
    with patched(inv, conn, allowed=True) as (events, _):
        r = inv.redeem("ABCD2345", "alice@example.com", path="signin")
    check("already admitted (cache)", r.outcome == "already_admitted" and not conn.sql and not events)
    conn = FakeConn([code_row(), {"?column?": 1}])
    with patched(inv, conn) as (events, _):
        r = inv.redeem("ABCD2345", "fresh@grant.com", path="signin")
    check("already admitted (table, under the lock): code not spent",
          r.outcome == "already_admitted" and not conn.has("UPDATE invite_codes") and not events)


def test_one_message_for_every_failure():
    check("constant text", inv.INVALID == "This invitation isn't valid. It may have been used or expired.")


# ─── Issue ────────────────────────────────────────────────────────────


def test_issuance_is_idempotent():
    conn = FakeConn([None, {"?column?": 1}])
    with patched(inv, conn) as (events, _):
        out = inv.issue_for_activation(9)
    check("serialized per person (advisory lock)", "pg_advisory_xact_lock" in conn.sql[0][0])
    check("a person with codes gets none", out == [] and not conn.has("INSERT INTO invite_codes") and not events)

    conn = FakeConn([None, None, {"code": "A"}, {"code": "B"}, {"code": "C"}])
    with patched(inv, conn) as (events, _):
        out = inv.issue_for_activation(9)
    check("three codes", len(out) == 3)
    check("activation codes are the person's", all(s[1][1] == 9 and s[1][3] == "activation"
                                                    for s in conn.sql if "INSERT INTO invite_codes" in s[0]))
    check("invite_issued, for the user id (sent as their analytics id, HUD-125)", events == [(9, "invite_issued",
                                       {"count": 3, "reason": "activation", "label_present": False})])

    def boom():
        raise RuntimeError("db down")
    saved = inv.get_db_context
    inv.get_db_context = boom
    try:
        check("never raises into activation", inv.issue_for_activation(9) == [])
    finally:
        inv.get_db_context = saved


# ─── The routes ───────────────────────────────────────────────────────


class _States:
    """oauth_states as the waitlist token's spent list (HUD-105)."""
    def __init__(self):
        self.spent: set[str] = set()

    def execute(self, sql, params=()):
        q = " ".join(sql.split())
        hit = None
        if q.startswith("SELECT 1 FROM oauth_states"):
            hit = 1 if params[0] in self.spent else None
        elif q.startswith("INSERT INTO oauth_states"):
            hit = None if params[0] in self.spent else {"state": params[0]}
            self.spent.add(params[0])
        elif q.startswith("DELETE FROM oauth_states"):
            self.spent.discard(params[0])
        else:
            raise AssertionError(q)

        class R:
            def fetchone(_):
                return hit
        return R()

    def commit(self):
        pass


@contextlib.contextmanager
def _routes():
    from backend.routers import invites as R
    from backend.routers import waitlist as W
    states = _States()
    ctx = contextlib.contextmanager(lambda: (yield states))
    saved = R.get_db_context, W.get_db_context, inv.redeem
    R.get_db_context = W.get_db_context = ctx
    try:
        yield R, states
    finally:
        R.get_db_context, W.get_db_context, inv.redeem = saved


class _Req:
    def __init__(self, cookies):
        self.cookies, self.headers = cookies, {}


def _redeem(R, token, cookies, code="ABCD2345"):
    from fastapi import Response
    return R.redeem_invite(R.RedeemBody(token=token, code=code), _Req(cookies), Response())


def _refused(fn, detail=inv.INVALID):
    try:
        fn()
        return False
    except HTTPException as e:
        return e.status_code == 400 and e.detail == detail


def _signed_out(fn):
    """A refused token reads as a sign-in that ended, not a dead code
    (HUD-105, product review): the page sends them back through Google."""
    return _refused(fn, "token_expired")


def test_redeem_route_needs_a_verified_address():
    from backend.utils import oauth_binding as B
    nonce, tag = B.new_waitlist()
    here = {B.waitlist_cookie(): nonce}
    with _routes() as (R, states):
        check("garbage token: the sign-in ended, not the code", _signed_out(lambda: _redeem(R, "not-a-token", here)))
        tok = token_manager.create_waitlist_token("someone@gmail.com", "Some One", binding=tag)
        seen = {}
        inv.redeem = lambda code, email, path: (seen.update(email=email, path=path) or inv.Redeemed("invalid"))
        check("dead code → the one message", _refused(lambda: _redeem(R, tok, here)))
        check("redeems for the token's address only", seen == {"email": "someone@gmail.com", "path": "waitlist"})
        check("a refused code leaves the token usable (they can still join)", not states.spent)
        session = token_manager.create_session_token("someone@gmail.com", "x", "")
        check("a session token is not a waitlist token", _signed_out(lambda: _redeem(R, session, here)))

        # HUD-105: only in the browser it was minted for, and only once.
        seen.clear()
        inv.redeem = lambda code, email, path: (seen.update(email=email) or inv.Redeemed("granted"))
        check("another browser (no binding cookie): refused, code never tried",
              _signed_out(lambda: _redeem(R, tok, {})) and not seen)
        check("the right browser: redeemed", _redeem(R, tok, here) == {"ok": True}
              and seen == {"email": "someone@gmail.com"})
        seen.clear()
        tok2 = token_manager.create_waitlist_token("someone@gmail.com", "Some One", binding=tag)

        def boom(code, email, path):
            raise RuntimeError("db down")
        inv.redeem = boom
        try:
            _redeem(R, tok2, here)
            check("a redeem that errors: raised", False)
        except RuntimeError:
            check("a redeem that errors gives the token back", len(states.spent) == 1)
        inv.redeem = lambda code, email, path: (seen.update(email=email) or inv.Redeemed("granted"))
        check("the same token again: refused as a spent sign-in, code never tried",
              _signed_out(lambda: _redeem(R, tok, here)) and not seen)


def test_routes_are_public_on_purpose_and_rate_limited():
    from backend.middleware.rate_limit import LIMITS
    src = open(os.path.join(ROOT, "backend", "test_route_auth.py"), encoding="utf-8").read()
    public = src[src.index("PUBLIC = {"):src.index("def all_api_routes")]
    for path in ("/api/invites/lookup", "/api/invites/redeem"):
        lim = LIMITS.get(("POST", path))
        check(f"{path} limited to 20/h", lim is not None and lim.requests <= 20 and lim.window_seconds == 3600, lim)
        check(f"{path} on the PUBLIC list", f'("POST", "{path}")' in public)
    check("resume on the PUBLIC list", '("GET", "/api/auth/oauth/resume")' in public)
    check("mcp.json on the PUBLIC list", '("GET", "/.well-known/mcp.json")' in public)


def test_invite_codes_are_denied_to_the_sql_tool():
    src = open(os.path.join(ROOT, "mcp_server", "dna_server.py"), encoding="utf-8").read()
    i = src.index("_SQL_DENIED_TABLES = {")
    check("invite_codes denied", '"invite_codes"' in src[i:i + 2000])


# ─── Revoke (HUD-19) ──────────────────────────────────────────────────


def test_revoke_skips_operators_and_drops_the_cache():
    from backend.routers import waitlist as W
    from backend.auth.dependencies import User
    conn = FakeConn([[{"id": 1, "email": "alice@example.com"}, {"id": 2, "email": "ann@x.com"}]])
    saved_db, saved_op, saved_forget = W.get_db_context, W.auth_config.is_operator, W.auth_config.forget_grants
    W.get_db_context = contextlib.contextmanager(lambda: (yield conn))
    W.auth_config.is_operator = lambda e: e == "alice@example.com"
    forgot = []
    W.auth_config.forget_grants = lambda: forgot.append(1)
    try:
        out = W.revoke_waitlist(W.Ids(ids=[1, 2]), user=User("alice@example.com", "", "", 1, "alice@example.com"))
    finally:
        W.get_db_context, W.auth_config.is_operator, W.auth_config.forget_grants = saved_db, saved_op, saved_forget
    check("operator skipped, the other revoked", out == {"revoked": [2]})
    revokes = [p for s, p in conn.sql if s.startswith("UPDATE access_grants SET revoked_at")]
    check("only the non-operator's grant is revoked", revokes == [("ann@x.com",)], revokes)
    check("status becomes revoked", conn.has("SET status = 'revoked'"))
    check("cache dropped", forgot == [1])


# ─── MCP as a front door (HUD-23) ─────────────────────────────────────


def test_pending_authorization_expires_and_binds_to_its_address():
    from backend.routers import auth as A
    pending = {"client_id": "hh_dcr_x", "redirect_uri": "https://claude.ai/cb", "state": "s",
               "code_challenge": "c", "code_challenge_method": "S256", "email": "ann@x.com"}
    conn = FakeConn([{"params": __import__("json").dumps(pending)}])
    saved = A.get_db_context if hasattr(A, "get_db_context") else None
    import backend.database as D
    saved_d = D.get_db_context
    D.get_db_context = contextlib.contextmanager(lambda: (yield conn))
    try:
        url = A.resume_url_for("NONCE", "Ann@X.com")
        q = conn.sql[0]
        check("only unexpired nonces of the resume flow are read",
              "flow = 'oauth_resume'" in q[0] and "expires_at > ?" in q[0])
        check("the resume link for the same address", url == "/api/auth/oauth/resume?nonce=NONCE")
        conn.answers = [{"params": __import__("json").dumps(pending)}]
        check("no resume link for anyone else", A.resume_url_for("NONCE", "eve@x.com") is None)
        conn.answers = [None]
        check("an expired or unknown nonce gives nothing", A.resume_url_for("NONCE", "ann@x.com") is None)
        check("an absurd nonce isn't even looked up", A._pending_authorization("x" * 500) is None)
    finally:
        D.get_db_context = saved_d


def test_resume_reenters_authorize_only_once_admitted():
    import json
    from backend.routers import auth as A
    import backend.database as D
    pending = {"response_type": "code", "client_id": "hh_dcr_x", "redirect_uri": "https://claude.ai/cb",
               "state": "s", "code_challenge": "c", "code_challenge_method": "S256", "email": "ann@x.com"}
    saved_d, saved_allowed = D.get_db_context, A.auth_config.is_email_allowed
    try:
        conn = FakeConn([{"params": json.dumps(pending)}])
        D.get_db_context = contextlib.contextmanager(lambda: (yield conn))
        A.auth_config.is_email_allowed = lambda e: False
        r = A.oauth_resume(nonce="N")
        check("not admitted yet → back to the waitlist", "/waitlist" in r.headers["location"]
              and not conn.has("DELETE FROM oauth_states"))

        conn = FakeConn([{"params": json.dumps(pending)}, None])
        D.get_db_context = contextlib.contextmanager(lambda: (yield conn))
        A.auth_config.is_email_allowed = lambda e: e == "ann@x.com"
        r = A.oauth_resume(nonce="N")
        loc = r.headers["location"]
        check("admitted → /oauth/authorize with the original parameters",
              loc.startswith("/api/auth/oauth/authorize?") and "client_id=hh_dcr_x" in loc
              and "code_challenge=c" in loc and "redirect_uri=https%3A%2F%2Fclaude.ai%2Fcb" in loc)
        check("the email isn't put in the URL", "ann%40x.com" not in loc and "ann@x.com" not in loc)
        check("the nonce is single-use", conn.has("DELETE FROM oauth_states WHERE state = ? AND flow = 'oauth_resume'"))

        conn = FakeConn([None])
        D.get_db_context = contextlib.contextmanager(lambda: (yield conn))
        r = A.oauth_resume(nonce="gone")
        check("expired nonce → waitlist with a note", "resume_expired=1" in r.headers["location"])
    finally:
        D.get_db_context, A.auth_config.is_email_allowed = saved_d, saved_allowed


def test_the_callback_is_a_front_door_not_a_refusal():
    import inspect
    from backend.routers import auth as A
    src = inspect.getsource(A.callback)
    gate = src.index("if not auth_config.is_email_allowed(google_user.email):")
    block = src[gate:src.index("INSERT INTO users")]
    check("an AI connector's sign-in keeps its authorization", "_store_pending_authorization(oauth_params" in block)
    check("…and goes to the waitlist with the nonce and client name",
          "&resume=" in block and "&client=" in block and "/waitlist#{frag}" in block)
    check("not refused with access_denied any more", "error=access_denied" not in block)
    check("an invite carried through sign-in is redeemed for the verified address",
          "_inv.redeem(invite_code, google_user.email" in block)
    check("an invalid invite is said so", "invite_error=1" in block)
    check("no users row is written before the gate", src.find("INSERT INTO users") > gate + 500)


def test_no_onboarding_detour_in_the_authorization():
    # HUD-294: the welcome screen is gone, so a directory user goes
    # invite/waitlist -> straight back to the authorization.
    from backend.routers import auth as A
    check("the detour helpers are gone",
          not hasattr(A, "_onboarding_detour") and not hasattr(A, "_needs_onboarding"))
    check("nothing redirects to /welcome", "/welcome" not in inspect.getsource(A))


def test_directory_metadata():
    import asyncio
    from backend.routers import well_known as K

    class Req:
        headers = {"x-forwarded-proto": "https", "x-forwarded-host": "example.com"}

        class url:
            scheme, netloc = "http", "x"
    m = asyncio.run(K.mcp_directory_metadata(Req()))
    check("name, descriptions, URLs", m["name"] == "Autome" and len(m["description"]) <= 80
          and len(m["long_description"]) <= 500 and m["url"] == "https://example.com/api/mcp"
          and m["privacy_policy_url"].endswith("/privacy") and m["terms_of_service_url"].endswith("/terms"))


def test_the_migration():
    import backend.migrations.m154_invite_codes as M
    conn = FakeConn()
    M.migrate(conn)
    sql = " ".join(s for s, _ in conn.sql)
    check("version 154", M.MIGRATION_VERSION == 154)
    check("invite_codes with expiry, revoke, redemption",
          "CREATE TABLE IF NOT EXISTS invite_codes" in sql and "expires_at TIMESTAMPTZ NOT NULL" in sql
          and "redeemed_email" in sql and "revoked_at" in sql)
    check("grants traceable to inviter and code",
          "access_grants ADD COLUMN IF NOT EXISTS inviter_user_id" in sql
          and "access_grants ADD COLUMN IF NOT EXISTS invite_code" in sql)
    check("waitlist can be revoked", "'revoked'" in sql)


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
