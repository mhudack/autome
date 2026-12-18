#!/usr/bin/env python3
"""The sign-in paths' real queries, each under the role it will use (HUD-438 b).

test_app_rls_pg.py shows hh_auth's policies hold. This shows the code still
works under them, by calling the actual routes and functions, so the query
strings are the ones that ship, not copies:

  routed      every connection is taken from the pool for the principal the
              code bound: an AuthKey as hh_auth, a Person as hh_app, a
              registered cross-user reason as hh_ops. Bound and strict, so a
              transaction with no principal raises. Every flow must both
              succeed and leave the right rows, so a missing column, a missing
              row or a query in the wrong role fails under the flow's name.
  owner       the same flows, connected as the owner in shadow mode: what
              production does until HUD-438 (c). They must pass the same
              assertions, which pins that binding changes no result.

A swallowed database error (the callback catches everything and redirects) is
still a failure: every query error in a flow is recorded and fails it.

`AUTH_QUERIES_TEST_DATABASE_URL` names a superuser login on a local throwaway
cluster (scripts/pg-suite.sh). Unset under ./scripts/test.sh
(FULLDNA_TEST_SUITE=1) it reports and exits 0; unset anywhere else it fails.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import os
import secrets
import time
import sys
import traceback
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "mcp_server"))

URL = os.environ.get("AUTH_QUERIES_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs AUTH_QUERIES_TEST_DATABASE_URL; run scripts/pg-suite.sh")
        sys.exit(0)
    print("FAIL: AUTH_QUERIES_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres.")
    sys.exit(1)

import psycopg2  # noqa: E402
import psycopg2.pool  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_auth_queries_test"
OWNER, OWNER_PW = "hh_auth_q_owner", "hh-auth-q-owner"
RUNTIME_PW = "hh-auth-q-runtime"
_d = parse_dsn(URL)
HOST, PORT = _d.get("host"), _d.get("port", "5432")
if HOST not in ("localhost", "127.0.0.1", "::1"):
    sys.exit("FAIL: AUTH_QUERIES_TEST_DATABASE_URL must be a local throwaway cluster.")
OWNER_URL = f"postgresql://{OWNER}:{OWNER_PW}@{HOST}:{PORT}/{TEST_DB}"
os.environ.update({
    "DATABASE_URL": OWNER_URL, "HH_DB_CONTEXT": "bound", "JWT_SECRET_KEY": "auth-queries-test-secret-0123456789",
    "GOOGLE_CLIENT_ID": "test-client", "GOOGLE_CLIENT_SECRET": "test-secret", "EMAIL_KICK": "0",
    "USAGE_RECORDING": "0", "ALLOWED_USERS": "", "SESSION_COOKIE_SECURE": "1",
})
for k in list(os.environ):
    if k.startswith(("ANTHROPIC", "CLOUDFLARE", "SENTRY", "POSTHOG", "FLY_", "EMAIL_PROVIDER", "SINGLE_USER")):
        os.environ.pop(k, None)

failures: list[str] = []
query_errors: list[str] = []


def check(name, cond, detail=""):
    print(f"    {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:600]}"))
    if not cond:
        failures.append(name)


def _admin(db=None):
    c = psycopg2.connect(dbname=db or _d.get("dbname", "postgres"), user=_d.get("user", "postgres"),
                         password=_d.get("password", ""), host=HOST, port=PORT)
    c.autocommit = True
    return c


def _refuse_unless_throwaway():
    cur = _admin().cursor()
    cur.execute("SELECT datname FROM pg_database WHERE datname NOT IN ('postgres', 'template0', 'template1')")
    other = [r[0] for r in cur.fetchall() if not r[0].startswith(("hh_", "rls_", "fulldna_test"))]
    if other:
        sys.exit(f"FAIL: the cluster holds databases that are not a test's ({other}); refusing to touch it.")


def _drop_all():
    cur = _admin().cursor()
    cur.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    cur.execute("SELECT rolname FROM pg_roles WHERE rolname LIKE 'hh_reader_%'")
    for (r,) in cur.fetchall():
        cur.execute(f"DROP ROLE IF EXISTS {r}")
    for r in ("hh_readers", "hh_app", "hh_auth", "hh_ops", OWNER):
        cur.execute(f"DROP ROLE IF EXISTS {r}")


def _bootstrap():
    _drop_all()
    cur = _admin().cursor()
    cur.execute(f"CREATE ROLE {OWNER} LOGIN CREATEROLE NOSUPERUSER PASSWORD %s", (OWNER_PW,))
    cur.execute(f"CREATE DATABASE {TEST_DB} OWNER {OWNER}")
    from backend import database
    with redirect_stdout(io.StringIO()):
        database._get_pool()
    import dna_server as D
    from backend.services import app_rls
    o = psycopg2.connect(OWNER_URL)
    result = app_rls.ensure(o, D.reader_lists())
    o.close()
    if result["failed"] or result["skipped"]:
        sys.exit(f"FAIL: app upkeep: {result}")
    cur = _admin().cursor()
    for r in ("hh_app", "hh_auth", "hh_ops"):
        cur.execute(f"ALTER ROLE {r} LOGIN PASSWORD %s", (RUNTIME_PW,))


class RoutingPool:
    """What HUD-438 (c)'s pools will do: the connection's role follows the
    principal in force when it is taken."""

    def __init__(self):
        from backend.services.db_context import HHConnection
        self.pools = {
            role: psycopg2.pool.ThreadedConnectionPool(
                1, 12, f"postgresql://{role}:{RUNTIME_PW}@{HOST}:{PORT}/{TEST_DB}", connection_factory=HHConnection)
            for role in ("hh_app", "hh_auth", "hh_ops")}
        self.taken: dict[int, str] = {}

    def role_for(self):
        from backend.services import db_context as C
        p = C.current()
        if isinstance(p, C.Person):
            return "hh_app"
        if isinstance(p, C.CrossUser):
            return "hh_ops"
        return "hh_auth"       # AuthKey, PRE_AUTH, or nobody (strict raises on the first statement)

    def getconn(self, key=None):
        role = self.role_for()
        c = self.pools[role].getconn()
        self.taken[id(c)] = role
        return c

    def putconn(self, conn, key=None, close=False):
        self.pools[self.taken.pop(id(conn))].putconn(conn, close=close)

    def closeall(self):
        for p in self.pools.values():
            p.closeall()


def _record_query_errors():
    """Every query that raises is on the record, including ones the code catches."""
    from backend import database as DB
    real = DB.ConnectionWrapper.execute

    def execute(self, query, params=None):
        try:
            return real(self, query, params)
        except Exception as e:  # noqa: BLE001
            query_errors.append(f"{type(e).__name__}: {str(e).splitlines()[0][:140]} | {' '.join(str(query).split())[:140]}")
            raise
    DB.ConnectionWrapper.execute = execute


# ── Helpers ────────────────────────────────────────────────────────────────

class Env:
    """Rows and clients for one pass; addresses are unique per pass."""

    def __init__(self, tag):
        from fastapi.testclient import TestClient
        from backend.main import app
        self.tag = tag
        self.client = TestClient(app, base_url="https://example.com", raise_server_exceptions=True,
                                 follow_redirects=False)
        self.origin = {"Origin": "https://example.com"}
        self.o = psycopg2.connect(OWNER_URL)
        self.o.autocommit = True

    def addr(self, who):
        return f"{who}-{self.tag}@auth-test.example"

    def q(self, sql, params=()):
        cur = self.o.cursor()
        cur.execute(sql, params)
        return cur.fetchall() if cur.description else None

    def one(self, sql, params=()):
        rows = self.q(sql, params)
        return rows[0] if rows else None

    def person(self, who, grant=True):
        email = self.addr(who)
        uid = self.one("INSERT INTO users (email, name, analytics_id) VALUES (%s, %s, %s) RETURNING id",
                       (email, who, secrets.token_hex(8)))[0]
        if grant:
            self.grant(email)
        return uid, email

    def grant(self, email):
        from backend.auth.config import auth_config
        self.q("INSERT INTO access_grants (email, granted_by, source, analytics_id) VALUES (%s, 'test', 'admin', %s)",
               (email, secrets.token_hex(8)))
        auth_config.forget_grants()


def _google(env, email, name="N"):
    from backend.auth import google_oauth as G
    from backend.routers import auth as R
    target = G.google_oauth

    async def exchange(code):
        return {"access_token": "at"}

    async def info(token):
        return G.GoogleUser(email=email, name=name, picture="pic", google_id=f"sub-{email}")

    target.exchange_code, target.get_user_info = exchange, info
    R.oauth_binding.login_refusal = lambda request, state: None


def _new_state(env, flow):
    return env.one("SELECT state FROM oauth_states WHERE flow = %s ORDER BY expires_at DESC LIMIT 1", (flow,))[0]


# ── Flows ──────────────────────────────────────────────────────────────────

def web_sign_in_new_person(env):
    email = env.addr("newbie")
    env.grant(email)
    r = env.client.get("/api/auth/login")
    assert r.status_code in (302, 307), r.status_code
    state = _new_state(env, "google")
    _google(env, email, "Newbie")
    r = env.client.get(f"/api/auth/callback?state={state}&code=abc")
    assert r.status_code == 302 and "error" not in r.headers["location"], r.headers.get("location")
    uid = env.one("SELECT id FROM users WHERE email = %s", (email,))
    assert uid, "no users row"
    idn = env.one("SELECT user_id, provider_subject FROM user_identities WHERE lower(email) = %s", (email,))
    assert idn and idn[0] == uid[0], "the identity row was not written as the person"
    assert env.one("SELECT first_sign_in_at FROM access_grants WHERE email = %s", (email,))[0], "first_sign_in"
    from backend.auth.config import auth_config
    env.cookie = r.cookies.get(auth_config.cookie_name)
    assert env.cookie, "no session cookie"
    env.email = email
    assert env.one("SELECT count(*) FROM oauth_states WHERE state = %s", (state,))[0] == 0, "state not spent"


def _cookies(env, value=None):
    from backend.auth.config import auth_config
    return {auth_config.cookie_name: value or env.cookie}


def session_cookie_reads_me(env):
    r = env.client.get("/api/auth/me", cookies=_cookies(env))
    assert r.status_code == 200 and r.json()["email"] == env.email, (r.status_code, r.text[:200])


def second_sign_in_updates_the_identity(env):
    env.client.get("/api/auth/login")
    state = _new_state(env, "google")
    _google(env, env.email, "Again")
    r = env.client.get(f"/api/auth/callback?state={state}&code=abc")
    assert r.status_code == 302 and "error" not in r.headers["location"], r.headers.get("location")
    assert env.one("SELECT name FROM users WHERE email = %s", (env.email,))[0] == "Again"
    assert env.one("SELECT last_login FROM user_identities WHERE lower(email) = %s", (env.email,))[0]


def linked_alias_resolves_to_its_person(env):
    from backend.auth.token_manager import token_manager as T
    uid, email = env.person("canon")
    alias = env.addr("alias")
    env.q("INSERT INTO user_identities (user_id, provider, email, is_primary) VALUES (%s, 'google', %s, FALSE)", (uid, alias))
    env.grant(alias)
    tok = T.create_session_token(email=alias, name="x", picture="")
    r = env.client.get("/api/auth/me", cookies=_cookies(env, tok))
    assert r.status_code == 200 and r.json()["email"] == email, (r.status_code, r.text[:200])


def logout_revokes_the_session(env):
    from backend.auth.token_manager import token_manager as T, TokenManager
    tok = T.create_session_token(email=env.email, name="x", picture="")
    payload = T.decode_token(tok)
    r = env.client.post("/api/auth/logout", cookies=_cookies(env, tok), headers=env.origin)
    assert r.status_code == 200, (r.status_code, r.text[:200])
    assert env.one("SELECT user_id FROM revoked_sessions WHERE jti = %s", (payload.jti,)), "no revoked row"
    TokenManager._revoked, TokenManager._revoked_until = set(), 0.0
    r = env.client.get("/api/auth/me", cookies=_cookies(env, tok))
    assert r.status_code == 401, r.status_code


def mobile_sign_in_and_redeem(env):
    from backend.routers import auth as R
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    nonce = secrets.token_urlsafe(16)
    r = env.client.post("/api/auth/mobile/login/start", json={"code_challenge": challenge, "login_nonce": nonce})
    assert r.status_code == 200, (r.status_code, r.text[:200])
    login_nonce = r.json().get("login_nonce") or nonce
    state = _new_state(env, "mobile")
    uid, email = env.person("mobile")
    _google(env, email, "M")
    r = env.client.get(f"/api/auth/callback?state={state}&code=abc")
    loc = r.headers.get("location", "")
    assert loc.startswith("fulldna://auth?code="), loc
    code = loc.split("code=", 1)[1].split("&")[0]
    assert env.one("SELECT user_id FROM oauth_states WHERE state = %s", (code,))[0] == uid, "code not the person's"
    r = env.client.post("/api/auth/mobile/redeem", json={"code": code, "code_verifier": verifier, "login_nonce": login_nonce})
    assert r.status_code == 200, (r.status_code, r.text[:300])
    bearer = r.json()["access_token"]
    assert env.one("SELECT count(*) FROM mcp_tokens WHERE user_id = %s", (uid,))[0] == 1, "no mcp_tokens row"
    r = env.client.get("/api/auth/me", headers={"Authorization": f"Bearer {bearer}"})
    assert r.status_code == 200 and r.json()["email"] == email, (r.status_code, r.text[:200])
    assert env.one("SELECT last_used_at FROM mcp_tokens WHERE user_id = %s", (uid,))[0], "last_used_at"


def _waitlist_token(env, email):
    from backend.auth.token_manager import token_manager as T
    from backend.routers import waitlist as W
    W.oauth_binding.waitlist_refusal = lambda request, tag: None
    return T.create_waitlist_token(email, "W", binding="tag")


WL_BODY = {"tracks": ["oura"], "ai": "claude", "has_blood_test": True, "entry": "direct"}


def waitlist_join_and_confirmation(env):
    email = env.addr("waiter")
    r = env.client.post("/api/waitlist", json={**WL_BODY, "token": _waitlist_token(env, email)}, headers=env.origin)
    assert r.status_code < 300, (r.status_code, r.text[:300])
    row = env.one("SELECT id, tracks, analytics_id FROM waitlist WHERE lower(email) = %s", (email,))
    assert row and row[2], "no waitlist row"
    assert env.one("SELECT count(*) FROM email_outbox WHERE to_address = %s AND kind = 'waitlist_confirmation'",
                   (email,))[0] == 1, "no confirmation in the outbox"
    r = env.client.post("/api/waitlist", json={**WL_BODY, "ai": "both", "token": _waitlist_token(env, email)},
                        headers=env.origin)
    assert r.status_code < 300, (r.status_code, r.text[:300])
    assert env.one("SELECT ai FROM waitlist WHERE lower(email) = %s", (email,))[0] == "both", "answers not updated"
    assert env.one("SELECT count(*) FROM email_outbox WHERE to_address = %s", (email,))[0] == 1, "a second confirmation"
    token = _waitlist_token(env, email)
    r = env.client.post("/api/waitlist/token", json={"token": token}, headers=env.origin)
    assert r.status_code == 200, (r.status_code, r.text[:200])


def waitlist_second_join_is_not_first_time(env):
    from backend.routers import waitlist as W
    seen = []
    real = W.analytics.capture
    W.analytics.capture = lambda aid, event, props=None, *a, **k: seen.append((event, props))
    try:
        email = env.addr("twice")
        for ai in ("claude", "both"):
            r = env.client.post("/api/waitlist", json={**WL_BODY, "ai": ai, "token": _waitlist_token(env, email)},
                                headers=env.origin)
            assert r.status_code < 300, (r.status_code, r.text[:300])
    finally:
        W.analytics.capture = real
    joins = [p for e, p in seen if e == "waitlist_joined"]
    assert [p["first_time"] for p in joins] == [True, False], [p["first_time"] for p in joins]


def oversized_identifier_is_refused_not_500(env):
    """Raw request input over the binder's limit binds no key: the route answers as it always has."""
    long = "x" * 600
    cid = "hh_dcr_" + long
    post = lambda data: env.client.post("/api/auth/oauth/token", data=data, headers=env.origin)  # noqa: E731
    got = {
        "callback state": env.client.get(f"/api/auth/callback?state={long}&code=abc").status_code,
        "authorize client_id": env.client.get(
            "/api/auth/oauth/authorize",
            params={"client_id": cid, "redirect_uri": "https://c.example/cb", "response_type": "code",
                    "state": "s", "code_challenge": "c" * 43, "code_challenge_method": "S256"}).status_code,
        "token authorization_code": post({"grant_type": "authorization_code", "client_id": cid, "code": long,
                                          "redirect_uri": "https://c.example/cb", "code_verifier": "v" * 43}).status_code,
        "token refresh_token": post({"grant_type": "refresh_token", "client_id": cid, "refresh_token": long}).status_code,
        "token client_credentials": post({"grant_type": "client_credentials", "client_id": cid,
                                          "client_secret": "s"}).status_code,
        "token agent client": post({"grant_type": "client_credentials", "client_id": "hh_agent_" + long,
                                    "client_secret": "s"}).status_code,
    }
    want = {"callback state": 307, "authorize client_id": 400, "token authorization_code": 400,
            "token refresh_token": 400, "token client_credentials": 401, "token agent client": 401}
    assert got == want, {k: (got[k], want[k]) for k in want if got[k] != want[k]}


def _code(env):
    from backend.services import invites as I
    code = I.new_code()
    inviter, _ = env.person(f"inviter{secrets.token_hex(3)}")
    env.q("INSERT INTO invite_codes (code, inviter_user_id, minted_by, reason, expires_at) "
          "VALUES (%s, %s, 'test', 'operator', now() + interval '1 day')",
          (code, inviter))
    return code


def invite_landing_and_redeem(env):
    from backend.services import invites as I
    code = _code(env)
    assert I.is_live(code), "is_live"
    name = env.one("SELECT u.name FROM invite_codes i JOIN users u ON u.id = i.inviter_user_id WHERE i.code = %s", (code,))[0]
    assert I.inviter_first_name(code) == name, ("inviter_first_name", I.inviter_first_name(code), name)
    email = env.addr("guest")
    env.q("INSERT INTO waitlist (email, tracks) VALUES (%s, '[]')", (email,))
    r = env.client.post("/api/invites/redeem", json={"code": code, "token": _waitlist_token(env, email)}, headers=env.origin)
    assert r.status_code == 200, (r.status_code, r.text[:300])
    grant = env.one("SELECT source, invite_code FROM access_grants WHERE email = %s AND revoked_at IS NULL", (email,))
    assert grant == ("invite", I.normalize(code)), grant
    assert env.one("SELECT redeemed_email FROM invite_codes WHERE code = %s", (I.normalize(code),))[0] == email
    assert env.one("SELECT status FROM waitlist WHERE lower(email) = %s", (email,))[0] == "approved"


def invite_redeemed_at_sign_in(env):
    from backend.routers import auth as R
    from backend.services import invites as I
    code = _code(env)
    email = env.addr("signin-guest")
    R.google_oauth.store_state("st-" + code, json.dumps({"invite": code}))
    _google(env, email, "G")
    r = env.client.get(f"/api/auth/callback?state=st-{code}&code=abc")
    assert r.status_code == 302 and "error" not in r.headers["location"] and "waitlist" not in r.headers["location"], \
        r.headers.get("location")
    assert env.one("SELECT source FROM access_grants WHERE email = %s", (email,))[0] == "invite"
    assert env.one("SELECT id FROM users WHERE email = %s", (email,)), "no account"
    assert env.one("SELECT 1 FROM invite_codes WHERE code = %s AND redeemed_at IS NOT NULL", (I.normalize(code),))


def refused_sign_in_keeps_the_authorization(env):
    """Not on the list, from the MCP front door: the authorization is kept under a nonce."""
    from backend.routers import auth as R
    reg = env.client.post("/api/auth/oauth/register", json={"client_name": "C", "redirect_uris": ["https://c.example/cb"]})
    assert reg.status_code == 201, reg.text[:200]
    cid = reg.json()["client_id"]
    email = env.addr("frontdoor")
    params = {"client_id": cid, "redirect_uri": "https://c.example/cb", "response_type": "code", "state": "s",
              "code_challenge": "c" * 43, "code_challenge_method": "S256"}
    nonce = R._store_pending_authorization(params, email)
    assert R._pending_authorization(nonce)["client_id"] == cid, "the nonce doesn't read back"
    env.grant(email)
    r = env.client.get(f"/api/auth/oauth/resume?nonce={nonce}")
    assert r.status_code == 303 and "/oauth/authorize" in r.headers["location"], r.headers.get("location")
    assert env.one("SELECT count(*) FROM oauth_states WHERE state = %s", (nonce,))[0] == 0, "nonce not spent"


def app_resume_handle(env):
    from backend.routers import auth as R
    challenge = "c" * 43
    handle = R._store_app_resume(challenge, "binding")

    class Req:
        cookies = {R.oauth_binding.app_resume_cookie(): handle}
    binding, why = R._app_resume_binding(Req(), challenge)
    assert (binding, why) == ("binding", None), (binding, why)
    R._spend_app_resume(Req())
    assert R._app_resume_binding(Req(), challenge)[1] == "unknown_resume"


def _pkce():
    verifier = secrets.token_urlsafe(48)
    return verifier, base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def oauth_register_approve_exchange_refresh(env):
    from backend.auth.token_manager import token_manager as T
    from backend.services import db_context as C
    uid, email = env.person("oauthuser")
    redirect = "https://c.example/cb"
    reg = env.client.post("/api/auth/oauth/register", json={"client_name": "C", "redirect_uris": [redirect]})
    assert reg.status_code == 201, reg.text[:200]
    cid = reg.json()["client_id"]
    assert T.get_oauth_client_by_id(cid)["client_id"] == cid
    # No person bound here: each of these binds its own, as the token endpoint needs.
    T.approve_oauth_client(cid, uid)
    verifier, challenge = _pkce()
    code = T.create_authorization_code(cid, uid, redirect, "mcp:read", challenge, "S256")
    with C.as_user(uid):
        assert T.has_consent(uid, cid), "consent"
    row = env.one("SELECT user_id, approved_at FROM oauth_clients WHERE client_id = %s", (cid,))
    assert row[0] == uid and row[1], f"client not bound to its approver: {row}"
    r = env.client.post("/api/auth/oauth/token", data={
        "grant_type": "authorization_code", "client_id": cid, "code": code, "redirect_uri": redirect,
        "code_verifier": verifier}, headers=env.origin)
    assert r.status_code == 200, (r.status_code, r.text[:300])
    refresh, access = r.json()["refresh_token"], r.json()["access_token"]
    assert T.decode_token(access).email == email, "the access token carries the person's address"
    assert env.one("SELECT used_at FROM oauth_authorization_codes WHERE code = %s", (code,))[0], "code not spent"
    # Default non-rotating mode keeps the refresh token reusable across delayed refreshes
    r_reuse = env.client.post("/api/auth/oauth/token", data={"grant_type": "refresh_token", "client_id": cid,
                                                             "refresh_token": refresh}, headers=env.origin)
    assert r_reuse.status_code == 200 and r_reuse.json()["refresh_token"] == refresh, (r_reuse.status_code, r_reuse.text[:200])
    # Rotating mode exercises grace window + post-grace chain revocation
    from unittest.mock import patch as _patch
    from backend.auth import config as _auth_cfg
    with _patch.object(_auth_cfg.auth_config, "oauth_rotate_refresh_tokens", True):
        env.q("UPDATE oauth_refresh_tokens SET used_at = NULL WHERE client_id = %s", (cid,))
        r = env.client.post("/api/auth/oauth/token", data={"grant_type": "refresh_token", "client_id": cid,
                                                           "refresh_token": refresh}, headers=env.origin)
        assert r.status_code == 200, (r.status_code, r.text[:300])
        rotated = r.json()["refresh_token"]
        # Within the concurrency grace window, presenting the just-rotated token
        # returns the same successor without revoking the chain.
        r_grace = env.client.post("/api/auth/oauth/token", data={"grant_type": "refresh_token", "client_id": cid,
                                                                 "refresh_token": refresh}, headers=env.origin)
        assert r_grace.status_code == 200, (r_grace.status_code, r_grace.text[:300])
        assert r_grace.json()["refresh_token"] == rotated, "grace retry should return the same successor"
        # Once past the grace window, re-presenting the old token revokes the chain.
        env.q("UPDATE oauth_refresh_tokens SET used_at = '2020-01-01T00:00:00+00:00' WHERE client_id = %s AND used_at IS NOT NULL", (cid,))
        r = env.client.post("/api/auth/oauth/token", data={"grant_type": "refresh_token", "client_id": cid,
                                                           "refresh_token": refresh}, headers=env.origin)
        assert r.status_code == 400, r.status_code
        live = env.one("SELECT count(*) FROM oauth_refresh_tokens WHERE client_id = %s AND revoked_at IS NULL", (cid,))[0]
        assert live == 0, f"reuse didn't revoke the chain ({live} live, rotated token {rotated[:4]})"


def static_client_credentials(env):
    uid, email = env.person("static")
    cid, secret = f"hh_static_{secrets.token_hex(6)}", "s3cret"
    env.q("INSERT INTO oauth_clients (client_id, client_secret_hash, user_id, name, scope, created_at) "
          "VALUES (%s, %s, %s, 'S', 'mcp:read', 'now')", (cid, hashlib.sha256(secret.encode()).hexdigest(), uid))
    r = env.client.post("/api/auth/oauth/token", data={"grant_type": "client_credentials", "client_id": cid,
                                                       "client_secret": secret}, headers=env.origin)
    assert r.status_code == 200, (r.status_code, r.text[:300])
    from backend.auth.token_manager import token_manager as T
    assert T.decode_token(r.json()["access_token"]).email == email
    assert env.one("SELECT last_used_at FROM oauth_clients WHERE client_id = %s", (cid,))[0], "last_used_at"


def _session(env, who, *, grant=True):
    from backend.auth.token_manager import token_manager as T
    uid, email = env.person(who, grant=grant)
    return uid, email, _cookies(env, T.create_session_token(email=email, name=who, picture=""))


def my_invites_listed_and_revoked(env):
    from backend.services import invites as I
    uid, email, cookies = _session(env, "inviter-list")
    used, unused = I.new_code(), I.new_code()
    joiner, jemail = env.person("joiner", grant=False)
    env.q("UPDATE users SET name = 'Zed Quill' WHERE id = %s", (joiner,))
    for code, redeemed in ((used, jemail), (unused, None)):
        env.q("INSERT INTO invite_codes (code, inviter_user_id, minted_by, reason, expires_at, redeemed_at, redeemed_email) "
              "VALUES (%s, %s, 't', 'operator', now() + interval '1 day', CASE WHEN %s::text IS NULL THEN NULL ELSE now() END, %s)",
              (code, uid, redeemed, redeemed))
    r = env.client.get("/api/invites", cookies=cookies)
    assert r.status_code == 200, (r.status_code, r.text[:300])
    body = r.json()
    by = {c["code"]: c for c in body["codes"]}
    assert set(by) == {used, unused} and body["remaining"] == 1, body
    assert "Zed" in json.dumps(by[used]) and jemail not in json.dumps(by[used]), by[used]
    r = env.client.post(f"/api/invites/{unused}/revoke", cookies=cookies, headers=env.origin)
    assert r.status_code == 200, (r.status_code, r.text[:300])
    assert env.one("SELECT revoked_at FROM invite_codes WHERE code = %s", (unused,))[0], "not revoked"
    _other, _e, other_cookies = _session(env, "someone-else")
    r = env.client.post(f"/api/invites/{used}/revoke", cookies=other_cookies, headers=env.origin)
    assert r.status_code == 404, r.status_code


def hh_app_sees_only_its_own_codes_and_answers(env):
    """A query with no owner filter finds only the person's rows."""
    from backend.services import db_context as C, invites as I
    from backend import database as DB
    if os.environ.get("HH_PASS") != "routed":
        return
    uid, email = env.person("own-only")
    other, oemail = env.person("own-other")
    for inviter in (uid, other):
        env.q("INSERT INTO invite_codes (code, inviter_user_id, minted_by, reason, expires_at) "
              "VALUES (%s, %s, 't', 'operator', now() + interval '1 day')", (I.new_code(), inviter))
    for addr in (email, oemail):
        env.q("INSERT INTO waitlist (email, tracks) VALUES (%s, '[]')", (addr,))
    with C.as_user(uid), DB.get_db_context() as conn:
        codes = conn.execute("SELECT count(code) AS n FROM invite_codes").fetchone()["n"]
        answers = conn.execute("SELECT count(email) AS n FROM waitlist").fetchone()["n"]
        grants = conn.execute("SELECT count(email) AS n FROM access_grants").fetchone()["n"]
        changed = conn.execute("UPDATE invite_codes SET revoked_at = now() WHERE inviter_user_id = %s RETURNING code",
                               (other,)).fetchall()
        conn.rollback()
    assert (codes, answers, grants, len(changed)) == (1, 1, 1, 0), (codes, answers, grants, len(changed))


def _bind_both(C, email, key):
    from contextlib import ExitStack
    stack = ExitStack()
    stack.enter_context(C.auth_bound(email=email, source="waitlist_token"))
    stack.enter_context(C.auth_bound(key=("invite_codes", key), source="presented"))
    return stack


def _routed(env):
    return os.environ.get("HH_PASS") == "routed"


def _denied(fn):
    """True if Postgres refused it. An expected refusal is not a flow's query error."""
    mark = len(query_errors)
    try:
        fn()
    except psycopg2.Error as e:
        del query_errors[mark:]
        return "permission denied" in str(e) or "row-level security" in str(e)
    return False


def _as(uid, kind="person"):
    from backend.services import db_context as C
    from backend import database as DB
    from contextlib import ExitStack
    stack = ExitStack()
    stack.enter_context(C.as_user(uid, kind))
    return stack, stack.enter_context(DB.get_db_context())


def readonly_reason_cannot_delete(env):
    from backend.services import db_context as C
    from backend import database as DB
    if not _routed(env):
        return
    tag = secrets.token_hex(4)
    env.q("INSERT INTO revoked_sessions (jti, expires_at) VALUES (%s, '2020-01-01'), (%s, '2099-01-01')",
          (f"old-{tag}", f"live-{tag}"))
    with C.cross_user("auth.revoked_sessions"), DB.get_db_context() as conn:
        cur = conn.execute("DELETE FROM revoked_sessions")
        assert cur._cursor.rowcount == 0, "a read-only reason deleted"
        conn.commit()
    assert env.one("SELECT count(*) FROM revoked_sessions WHERE jti IN (%s, %s)", (f"old-{tag}", f"live-{tag}"))[0] == 2
    with C.cross_user("auth.purge"), DB.get_db_context() as conn:
        conn.execute("DELETE FROM revoked_sessions")
        conn.commit()
    left = {r[0] for r in env.q("SELECT jti FROM revoked_sessions WHERE jti IN (%s, %s)", (f"old-{tag}", f"live-{tag}"))}
    assert left == {f"live-{tag}"}, f"a bare DELETE under auth.purge took a live revocation: {left}"


def ops_scoped_policy_refuses_another_reason(env):
    from backend.services import db_context as C
    from backend import database as DB
    if not _routed(env):
        return
    email = env.addr("reason-scope")
    env.grant(email)
    def count(reason):
        with C.cross_user(reason), DB.get_db_context() as conn:
            n = conn.execute("SELECT count(email) AS n FROM access_grants WHERE email = %s", (email,)).fetchone()["n"]
            conn.rollback()
        return n
    assert count("auth.allowlist") == 1, "its own reason should see it"
    assert count("auth.purge") == 0 and count("op.costs") == 0, "another reason read it"


def share_card_hides_spent_invite_routed(env):
    from backend.services import bio_age_card as card, invites as I
    uid, _ = env.person("spent-card")
    env.q("UPDATE users SET name = 'Grace H' WHERE id = %s", (uid,))
    code = I.new_code()
    env.q("INSERT INTO invite_codes (code, inviter_user_id, minted_by, reason, expires_at, redeemed_at) "
          "VALUES (%s, %s, 't', 'operator', now() + interval '1 day', now())", (code, uid))
    token = card.new_token()
    env.q("INSERT INTO bio_age_cards (token, user_id, invite_code, points) VALUES (%s, %s, %s, %s::jsonb)",
          (token, uid, code, json.dumps([{"date": "2026-01-02", "phenoage": 40, "chronological_age": 45}])))
    r = env.client.get(f"/api/share/bio-age/{token}")
    assert r.status_code == 200 and r.json()["invite_code"] is None and r.json()["inviter_first_name"] == "Grace", r.text[:300]


def bio_age_cards_no_filter_returns_one_row(env):
    from backend.services import bio_age_card as card, db_context as C
    from backend import database as DB
    if not _routed(env):
        return
    uid, _ = env.person("card-a")
    other, _ = env.person("card-b")
    points = json.dumps([{"date": "2026-01-02", "phenoage": 40, "chronological_age": 45}])
    live, gone, third = card.new_token(), card.new_token(), card.new_token()
    env.q("INSERT INTO bio_age_cards (token, user_id, points) VALUES (%s, %s, %s::jsonb), (%s, %s, %s::jsonb)",
          (live, uid, points, third, other, points))
    env.q("INSERT INTO bio_age_cards (token, user_id, points, revoked_at) VALUES (%s, %s, %s::jsonb, now())",
          (gone, uid, points))
    with C.auth_bound(key=("bio_age_cards", live), source="presented"), DB.get_db_context() as conn:
        n = conn.execute("SELECT count(token) AS n FROM bio_age_cards").fetchone()["n"]
        users = conn.execute("SELECT count(id) AS n FROM users").fetchone()["n"]
        conn.rollback()
    assert (n, users) == (1, 1), (n, users)
    with C.auth_bound(key=("bio_age_cards", gone), source="presented"), DB.get_db_context() as conn:
        n = conn.execute("SELECT count(token) AS n FROM bio_age_cards").fetchone()["n"]
        users = conn.execute("SELECT count(id) AS n FROM users").fetchone()["n"]
        conn.rollback()
    assert (n, users) == (0, 0), f"a revoked card still reaches its owner: {(n, users)}"


def waitlist_prefill_by_linked_address_routed(env):
    from backend.routers import onboarding as O
    from backend.services import db_context as C
    from backend import database as DB
    uid, _ = env.person("linked")
    good, bad = env.addr("linked-verified"), env.addr("linked-unverified")
    env.q("INSERT INTO user_identities (user_id, provider, email, is_primary, email_verified) VALUES "
          "(%s, 'google', %s, FALSE, TRUE)", (uid, good))
    env.q("INSERT INTO waitlist (email, tracks, ai) VALUES (%s, %s, 'claude')", (good, json.dumps(["oura"])))
    with C.as_user(uid), DB.get_db_context() as conn:
        got = O._waitlist_answers(conn, uid)
    assert got and got["ai"] == "claude", got
    env.q("DELETE FROM waitlist WHERE email = %s", (good,))
    env.q("INSERT INTO user_identities (user_id, provider, email, is_primary, email_verified) VALUES "
          "(%s, 'google', %s, FALSE, FALSE)", (uid, bad))
    env.q("INSERT INTO waitlist (email, tracks, ai) VALUES (%s, %s, 'both')", (bad, json.dumps(["oura"])))
    with C.as_user(uid), DB.get_db_context() as conn:
        got = O._waitlist_answers(conn, uid)
    if _routed(env):
        assert got is None, f"an unverified address read another's answers: {got}"
    else:
        assert got and got["ai"] == "both", got    # the owner's answer is unchanged


def hh_app_cannot_mint_for_another_inviter(env):
    from backend.services import invites as I
    if not _routed(env):
        return
    uid, _ = env.person("mint-a")
    other, _ = env.person("mint-b")
    stack, conn = _as(uid)
    with stack:
        assert _denied(lambda: conn.execute(
            "INSERT INTO invite_codes (code, inviter_user_id, minted_by, reason, expires_at) "
            "VALUES (%s, %s, 'x', 'activation', now() + interval '1 day')", (I.new_code(), other))), "minted for another"


def hh_app_cannot_update_invite_owner(env):
    from backend.services import invites as I
    if not _routed(env):
        return
    uid, _ = env.person("own-a")
    other, _ = env.person("own-b")
    code = I.new_code()
    env.q("INSERT INTO invite_codes (code, inviter_user_id, minted_by, reason, expires_at) "
          "VALUES (%s, %s, 't', 'operator', now() + interval '1 day')", (code, uid))
    stack, conn = _as(uid)
    with stack:
        assert _denied(lambda: conn.execute("UPDATE invite_codes SET inviter_user_id = %s WHERE code = %s", (other, code))), "moved a code"


def redeemed_names_reaches_only_redeemers(env):
    from backend.services import db_context as C, invites as I
    from backend import database as DB
    mine, _ = env.person("rn-inviter")
    other, _ = env.person("rn-other")
    joined, jemail = env.person("rn-joined", grant=False)
    stranger, semail = env.person("rn-stranger", grant=False)
    env.q("UPDATE users SET name = 'Jo Doe' WHERE id = %s", (joined,))
    env.q("UPDATE users SET name = 'Sam Roe' WHERE id = %s", (stranger,))
    for inviter, addr in ((mine, jemail), (other, semail)):
        env.q("INSERT INTO invite_codes (code, inviter_user_id, minted_by, reason, expires_at, redeemed_at, redeemed_email) "
              "VALUES (%s, %s, 't', 'operator', now() + interval '1 day', now(), %s)", (I.new_code(), inviter, addr))
    got = I.first_names([jemail, semail], mine)
    assert got.get(jemail) == "Jo", got
    if _routed(env):
        assert semail not in got, f"another inviter's joiner: {got}"
        with C.cross_user("invite.redeemed_names", subject=mine), DB.get_db_context() as conn:
            n = conn.execute("SELECT count(email) AS n FROM users").fetchone()["n"]
            conn.rollback()
        assert n == 1, n
        with C.cross_user("invite.redeemed_names", subject=mine), DB.get_db_context() as conn:
            codes = [r["redeemed_email"] for r in conn.execute("SELECT redeemed_email FROM invite_codes").fetchall()]
            conn.rollback()
        assert codes == [jemail], f"another inviter's codes were read: {codes}"
        with C.cross_user("invite.redeemed_names"), DB.get_db_context() as conn:
            n = conn.execute("SELECT count(email) AS n FROM users").fetchone()["n"]
            conn.rollback()
        assert n == 0, f"no inviter bound should reach nobody: {n}"
    else:
        assert got.get(semail) == "Sam", got     # the owner's answer is unchanged


def first_names_matches_address_case(env):
    from backend.services import invites as I
    mine, _ = env.person("case-inviter")
    joined, jemail = env.person("case-joined", grant=False)
    env.q("UPDATE users SET name = 'Lee Poe' WHERE id = %s", (joined,))
    upper = jemail.upper()
    env.q("INSERT INTO invite_codes (code, inviter_user_id, minted_by, reason, expires_at, redeemed_at, redeemed_email) "
          "VALUES (%s, %s, 't', 'operator', now() + interval '1 day', now(), %s)", (I.new_code(), mine, upper))
    got = I.first_names([upper], mine)
    assert got.get(jemail) == "Lee", got
    env.q("UPDATE users SET name = '<b>x' WHERE id = %s", (joined,))
    got = I.first_names([upper], mine)
    assert got.get(jemail) == "", f"an unsafe name was shown: {got}"


def invite_grant_requires_invite_source_and_presented_code(env):
    from backend.services import db_context as C, invites as I
    from backend import database as DB
    if not _routed(env):
        return
    inviter, _ = env.person("g-inviter")
    other, _ = env.person("g-other")
    live, used = I.new_code(), I.new_code()
    env.q("INSERT INTO invite_codes (code, inviter_user_id, minted_by, reason, expires_at) VALUES "
          "(%s, %s, 't', 'operator', now() + interval '1 day')", (live, inviter))
    env.q("INSERT INTO invite_codes (code, inviter_user_id, minted_by, reason, expires_at, redeemed_at) VALUES "
          "(%s, %s, 't', 'operator', now() + interval '1 day', now())", (used, inviter))
    email = env.addr("g-guest")

    def attempt(source, invite, who, key=live, addr=email):
        with _bind_both(C, email, key):
            with DB.get_db_context() as conn:
                def run():
                    conn.execute("INSERT INTO access_grants (email, granted_by, source, inviter_user_id, invite_code, analytics_id) "
                                 "VALUES (%s, 'x', %s, %s, %s, 'a')", (addr, source, who, invite))
                refused = _denied(run)
                conn.rollback()
        return refused

    assert attempt("admin", live, inviter), "a non-invite source was accepted"
    assert attempt("invite", used, inviter, key=used), "a spent code was accepted"
    revoked, expired = I.new_code(), I.new_code()
    env.q("INSERT INTO invite_codes (code, inviter_user_id, minted_by, reason, expires_at, revoked_at) VALUES "
          "(%s, %s, 't', 'operator', now() + interval '1 day', now())", (revoked, inviter))
    env.q("INSERT INTO invite_codes (code, inviter_user_id, minted_by, reason, expires_at) VALUES "
          "(%s, %s, 't', 'operator', now() - interval '1 minute')", (expired, inviter))
    assert attempt("invite", revoked, inviter, key=revoked), "a revoked code was accepted"
    assert attempt("invite", expired, inviter, key=expired), "an expired code was accepted"
    assert attempt("invite", used, inviter), "a code other than the presented one"
    assert attempt("invite", live, other), "the wrong inviter"
    assert attempt("invite", live, inviter, addr=env.addr("somebody-else")), "another address"
    assert not attempt("invite", live, inviter), "the real redemption was refused"


def consent_is_the_persons_and_an_owned_client_stays_owned(env):
    from backend.auth.token_manager import token_manager as T
    from backend.services import db_context as C
    from backend import database as DB
    a, _ = env.person("consent-a")
    b, _ = env.person("consent-b")
    cid = f"hh_dcr_{secrets.token_hex(6)}"
    env.q("INSERT INTO oauth_clients (client_id, client_secret_hash, name, created_at) VALUES (%s, '', 'c', 'now')", (cid,))
    with C.as_user(a):
        T.approve_oauth_client(cid, a)
    with C.as_user(b):
        T.approve_oauth_client(cid, b)
    assert env.one("SELECT user_id FROM oauth_clients WHERE client_id = %s", (cid,))[0] == a, "re-bound to the second approver"
    assert env.one("SELECT count(*) FROM oauth_client_consents WHERE client_id = %s", (cid,))[0] == 2
    if _routed(env):
        stack, conn = _as(b)
        with stack:
            assert _denied(lambda: conn.execute(
                "INSERT INTO oauth_client_consents (user_id, client_id, approved_at) VALUES (%s, %s, now())", (a, f"{cid}x"))), "consent for another"
        with C.cross_user("oauth.approve_client"), DB.get_db_context() as conn:
            n = conn.execute("UPDATE oauth_clients SET user_id = %s WHERE client_id = %s RETURNING client_id", (b, cid)).fetchall()
            conn.rollback()
        assert not n, "the reason re-bound an owned client"


def hh_app_identity_and_scope_writes_are_held(env):
    if not _routed(env):
        return
    uid, email = env.person("identity")
    stranger = env.addr("unclaimed")
    stack, conn = _as(uid)
    with stack:
        assert _denied(lambda: conn.execute(
            "INSERT INTO user_identities (user_id, provider, email, is_primary) VALUES (%s, 'google', %s, FALSE)", (uid, stranger))), "claimed another address"
    stack, conn = _as(uid)
    with stack:
        conn.execute("INSERT INTO user_identities (user_id, provider, email, is_primary) VALUES (%s, 'google', %s, TRUE)", (uid, email))
        assert _denied(lambda: conn.execute("UPDATE user_identities SET email = %s WHERE user_id = %s", (stranger, uid))), "rewrote its address"
        conn.rollback()


def outbox_insert_refuses_a_user_id(env):
    from backend.services import db_context as C
    from backend import database as DB
    if not _routed(env):
        return
    uid, _ = env.person("outbox")
    email = env.addr("outbox-to")
    columns = "kind, to_address, from_address, subject, html, text, headers, dedupe_key, status"
    with C.auth_bound(email=email, source="waitlist_token"), DB.get_db_context() as conn:
        def insert(user_id):
            conn.execute(f"INSERT INTO email_outbox (user_id, {columns}) VALUES (%s, 'waitlist_confirmation', %s, 'a@b', 's', 'h', 't', '{{}}', %s, 'pending')",
                         (user_id, email, secrets.token_hex(6)))
        assert _denied(lambda: insert(uid)), "a keyed insert named a person"
        conn.rollback()


def oura_webhook_route_binds_after_signature(env):
    from backend.routers import oura as O
    from backend.services import db_context as C, oura_webhooks as W
    uid, _ = env.person("webhook")
    oid = f"oura-{secrets.token_hex(6)}"
    env.q("INSERT INTO oura_accounts (user_id, oura_user_id) VALUES (%s, %s)", (uid, oid))
    seen = []
    real_owner, real_verify = O._webhook_owner, W.verify_signature

    def spy(account):
        seen.append((C.current(), account))
        return real_owner(account)

    O._webhook_owner = spy
    try:
        W.verify_signature = lambda *a, **k: "bad signature"
        r = env.client.post("/api/oura/webhook", json={"user_id": oid, "data_type": "x"})
        assert r.status_code == 401 and not seen, (r.status_code, seen)
        W.verify_signature = lambda *a, **k: None
        r = env.client.post("/api/oura/webhook", json={"user_id": oid, "data_type": "x"})
        assert r.status_code == 200 and r.json()["status"] == "ignored", (r.status_code, r.text[:200])
    finally:
        O._webhook_owner, W.verify_signature = real_owner, real_verify
    assert [p.key for p, _ in seen] == [f"oura_accounts:{oid}"], seen


def cold_cache_bearer_resolves(env):
    from backend.auth.token_manager import token_manager as T
    from backend.auth.dependencies import _forget_person
    from backend.auth.config import auth_config
    from backend.services import db_context as C
    uid, email = env.person("bearer-cold")
    with C.as_user(uid):
        token, _ = T.create_mcp_token(uid, email, "x")
    _forget_person()
    auth_config.forget_grants()
    env.client.cookies.clear()      # a session cookie an earlier flow left would win over the bearer
    r = env.client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200 and r.json()["email"] == email, (r.status_code, r.text[:200])


class _FailOnce:
    """The next query containing `needle` raises, once: a crash between two transactions."""

    def __init__(self, needle):
        from backend import database as DB
        self.DB, self.needle, self.fired = DB, needle, False

    def __enter__(self):
        self.real = self.DB.ConnectionWrapper.execute
        outer = self

        def execute(wrapper, query, params=None):
            if not outer.fired and outer.needle in str(query):
                outer.fired = True
                raise RuntimeError("injected")
            return outer.real(wrapper, query, params)
        self.DB.ConnectionWrapper.execute = execute
        return self

    def __exit__(self, *exc):
        self.DB.ConnectionWrapper.execute = self.real


def split_record_identity_retries_cleanly(env):
    from backend.auth.dependencies import record_identity
    from backend.services import db_context as C
    uid, email = env.person("split-identity")
    with C.auth_bound(email=email, source="google_callback"):
        with _FailOnce("INSERT INTO user_identities") as f:
            record_identity(email, subject=f"s-{email}", email_verified=True)
        assert f.fired and not env.q("SELECT 1 FROM user_identities WHERE lower(email) = %s", (email,)), "half-written"
        record_identity(email, subject=f"s-{email}", email_verified=True)
    assert env.one("SELECT user_id FROM user_identities WHERE lower(email) = %s", (email,))[0] == uid


def split_refresh_chain_revoke_can_retry(env):
    from unittest.mock import patch as _patch
    from backend.auth import config as _auth_cfg
    from backend.auth.token_manager import token_manager as T
    uid, _ = env.person("split-chain")
    cid = f"hh_dcr_{secrets.token_hex(6)}"
    env.q("INSERT INTO oauth_clients (client_id, client_secret_hash, name, created_at, token_endpoint_auth_method) "
          "VALUES (%s, '', 'c', 'now', 'none')", (cid,))
    first = T.create_oauth_refresh_token(cid, uid, "mcp:read")
    with _patch.object(_auth_cfg.auth_config, "oauth_rotate_refresh_tokens", True):
        assert T.exchange_refresh_token(first, cid, None), "the first exchange"
        # Age past the concurrency grace window so reuse detection triggers revocation.
        env.q("UPDATE oauth_refresh_tokens SET used_at = '2020-01-01T00:00:00+00:00' WHERE client_id = %s AND used_at IS NOT NULL", (cid,))
        with _FailOnce("SET revoked_at") as f:
            try:
                T.exchange_refresh_token(first, cid, None)
                raise AssertionError("the failure was swallowed")
            except RuntimeError:
                pass
        assert f.fired, "the revoke wasn't reached"
        assert env.one("SELECT count(*) FROM oauth_refresh_tokens WHERE client_id = %s AND revoked_at IS NULL", (cid,))[0] == 2
        assert T.exchange_refresh_token(first, cid, None) is None
        assert env.one("SELECT count(*) FROM oauth_refresh_tokens WHERE client_id = %s AND revoked_at IS NULL", (cid,))[0] == 0, "not revoked on retry"


def split_consent_then_binding_recovers(env):
    """Through the real routes: a crash after the binding leaves a bound client
    with no consent, so the screen comes back and approving finishes it."""
    import re
    uid, _, cookies = _session(env, "split-consent")
    env.client.cookies.clear()
    redirect = "https://c.example/cb"
    reg = env.client.post("/api/auth/oauth/register", json={"client_name": "C", "redirect_uris": [redirect]})
    assert reg.status_code == 201, reg.text[:200]
    cid = reg.json()["client_id"]
    _verifier, challenge = _pkce()
    params = {"response_type": "code", "client_id": cid, "redirect_uri": redirect, "state": "s",
              "code_challenge": challenge, "code_challenge_method": "S256"}

    def screen():
        r = env.client.get("/api/auth/oauth/authorize", params=params, cookies=cookies)
        assert r.status_code == 200 and "Authorize access" in r.text, (r.status_code, r.text[:200])
        return re.search(r'name="consent" value="([^"]+)"', r.text).group(1)

    consent = screen()
    with _FailOnce("INSERT INTO oauth_client_consents") as f:
        try:
            env.client.post("/api/auth/oauth/authorize/approve", data={"consent": consent}, cookies=cookies, headers=env.origin)
            raise AssertionError("the failure was swallowed")
        except RuntimeError:
            pass
    assert f.fired, "the consent insert wasn't reached"
    assert env.one("SELECT user_id FROM oauth_clients WHERE client_id = %s", (cid,))[0] == uid, "not bound first"
    assert env.one("SELECT count(*) FROM oauth_client_consents WHERE client_id = %s", (cid,))[0] == 0
    consent = screen()      # the screen comes back rather than being skipped
    r = env.client.post("/api/auth/oauth/authorize/approve", data={"consent": consent}, cookies=cookies, headers=env.origin)
    assert r.status_code == 303 and "code=" in r.headers["location"], (r.status_code, r.text[:200])
    assert env.one("SELECT count(*) FROM oauth_client_consents WHERE client_id = %s AND user_id = %s", (cid, uid))[0] == 1
    env.client.cookies.clear()


def bare_delete_under_purge_keeps_live_rows(env):
    """P13b-P16b: the policy, not the sweep's WHERE, holds auth.purge to what has expired."""
    from backend.services import db_context as C
    from backend import database as DB
    if not _routed(env):
        return
    uid, _ = env.person("bare-purge")
    t = secrets.token_hex(4)
    oc = f"c-{t}"
    env.q("INSERT INTO oauth_clients (client_id, client_secret_hash, name, created_at) VALUES (%s, '', 'c', 'now')", (oc,))
    past, future = "2020-01-01T00:00:00+00:00", "2099-01-01T00:00:00+00:00"
    env.q("INSERT INTO oauth_states (state, expires_at, flow, params) VALUES (%s, %s, 'f', '{}'), (%s, %s, 'f', '{}')",
          (f"old-{t}", past, f"live-{t}", future))
    def refresh(name, expires, revoked=None):
        env.q("INSERT INTO oauth_refresh_tokens (id, token_hash, client_id, user_id, created_at, expires_at, revoked_at) "
              "VALUES (%s, %s, %s, %s, 'now', %s, %s)", (f"{name}-{t}", f"h{name}-{t}", oc, uid, expires, revoked))
    env_old, env_recent = "2020-01-01T00:00:00+00:00", env.one("SELECT (now() - interval '1 day')::text")[0]
    refresh("expired", past)
    refresh("live", future)
    refresh("longrevoked", future, env_old)
    refresh("recentrevoked", future, env_recent)
    env.q("INSERT INTO oauth_authorization_codes (code, client_id, user_id, redirect_uri, created_at, expires_at) VALUES "
          "(%s, %s, %s, 'r', 'now', %s), (%s, %s, %s, 'r', 'now', %s)", (f"old-{t}", oc, uid, past, f"live-{t}", oc, uid, future))
    for table in ("oauth_states", "oauth_refresh_tokens", "oauth_authorization_codes"):
        with C.cross_user("auth.purge"), DB.get_db_context() as conn:
            conn.execute(f"DELETE FROM {table}")
            conn.commit()
    def left(table, col):
        return {r[0] for r in env.q(f"SELECT {col} FROM {table} WHERE {col} LIKE %s", (f"%-{t}",))}
    assert left("oauth_states", "state") == {f"live-{t}"}, left("oauth_states", "state")
    assert left("oauth_refresh_tokens", "id") == {f"live-{t}", f"recentrevoked-{t}"}, left("oauth_refresh_tokens", "id")
    assert left("oauth_authorization_codes", "code") == {f"live-{t}"}, left("oauth_authorization_codes", "code")


def invite_key_reaches_inviter_only_while_live(env):
    from backend.services import db_context as C, invites as I
    from backend import database as DB
    if not _routed(env):
        return
    inviter, _ = env.person("live-inviter")
    codes = {}
    for name, extra in (("live", ""), ("redeemed", ", redeemed_at"), ("revoked", ", revoked_at")):
        code = codes[name] = I.new_code()
        env.q(f"INSERT INTO invite_codes (code, inviter_user_id, minted_by, reason, expires_at{extra}) "
              f"VALUES (%s, %s, 't', 'operator', now() + interval '1 day'{', now()' if extra else ''})", (code, inviter))
    code = codes["expired"] = I.new_code()
    env.q("INSERT INTO invite_codes (code, inviter_user_id, minted_by, reason, expires_at) "
          "VALUES (%s, %s, 't', 'operator', now() - interval '1 minute')", (code, inviter))

    def users_seen(code):
        with C.auth_bound(key=("invite_codes", code), source="presented"), DB.get_db_context() as conn:
            n = conn.execute("SELECT count(id) AS n FROM users").fetchone()["n"]
            conn.rollback()
        return n

    got = {k: users_seen(v) for k, v in codes.items()}
    assert got == {"live": 1, "redeemed": 0, "revoked": 0, "expired": 0}, got


def approve_client_binds_only_the_named_person(env):
    """P07: WITH CHECK on the binding. The reason can set the owner only to its subject."""
    from backend.services import db_context as C
    from backend import database as DB
    if not _routed(env):
        return
    a, _ = env.person("bind-a")
    b, _ = env.person("bind-b")
    cid = f"hh_dcr_{secrets.token_hex(6)}"
    env.q("INSERT INTO oauth_clients (client_id, client_secret_hash, name, created_at) VALUES (%s, '', 'c', 'now')", (cid,))

    def bind(to, subject):
        with C.cross_user("oauth.approve_client", subject=subject), DB.get_db_context() as conn:
            refused = _denied(lambda: conn.execute("UPDATE oauth_clients SET user_id = %s WHERE client_id = %s", (to, cid)))
            conn.rollback()
        return refused

    assert bind(b, a), "bound a client to someone other than the reason's subject"
    assert bind(a, None), "bound a client with no subject"
    assert not bind(a, a), "the real binding was refused"


class _Operator:
    """Enter a route as the operator: the real dependencies check a cookie and a flag this test
    doesn't set up, but the principal they bind is what matters here."""

    def __init__(self, env, who="op-actor"):
        self.env, self.uid, self.email = env, *env.person(f"{who}-{secrets.token_hex(3)}")

    def __enter__(self):
        from backend.auth import dependencies as dep
        from backend.services import db_context as C
        app = self.env.client.app
        uid, email = self.uid, self.email

        async def op():
            C._bind_principal(uid, "operator")
            return dep.User(email=email, name="Op", picture="", user_id=uid)

        self.deps = (dep.require_operator, dep.require_operator_hidden, dep.require_operator_personal_modules)
        for d in self.deps:
            app.dependency_overrides[d] = op
        return self

    def __exit__(self, *exc):
        for d in self.deps:
            self.env.client.app.dependency_overrides.pop(d, None)


def operator_waitlist_approve_decline_revoke(env):
    with _Operator(env):
        ids = {}
        for who, verified in (("wl-approve", True), ("wl-decline", False)):
            ids[who] = env.one("INSERT INTO waitlist (email, tracks, email_verified) VALUES (%s, '[]', %s) RETURNING id",
                               (env.addr(who), verified))[0]
        r = env.client.get("/api/admin/waitlist")
        assert r.status_code == 200 and {x["id"] for x in r.json()["rows"]} >= set(ids.values()), (r.status_code, r.text[:200])
        r = env.client.post("/api/admin/waitlist/approve", json={"ids": [ids["wl-approve"]]}, headers=env.origin)
        assert r.status_code == 200 and r.json()["approved"] == [ids["wl-approve"]] and r.json()["emailed"] == [ids["wl-approve"]], r.text[:300]
        email = env.addr("wl-approve")
        assert env.one("SELECT source FROM access_grants WHERE email = %s AND revoked_at IS NULL", (email,))[0] == "waitlist"
        assert env.one("SELECT count(*) FROM email_outbox WHERE to_address = %s AND kind = 'waitlist_approved'", (email,))[0] == 1
        r = env.client.post("/api/admin/waitlist/decline", json={"ids": [ids["wl-decline"]]}, headers=env.origin)
        assert r.json()["declined"] == [ids["wl-decline"]], r.text[:200]
        r = env.client.post("/api/admin/waitlist/revoke", json={"ids": [ids["wl-approve"]]}, headers=env.origin)
        assert r.json()["revoked"] == [ids["wl-approve"]], r.text[:200]
        assert env.one("SELECT revoked_at FROM access_grants WHERE email = %s", (email,))[0], "grant not revoked"


def operator_access_list_and_revoke(env):
    with _Operator(env):
        email = env.addr("access-row")
        env.grant(email)
        gid = env.one("SELECT id FROM access_grants WHERE email = %s", (email,))[0]
        r = env.client.get("/api/admin/access")
        assert r.status_code == 200 and gid in {x["id"] for x in r.json()["rows"]}, r.text[:200]
        r = env.client.post("/api/admin/access/revoke", json={"ids": [gid]}, headers=env.origin)
        assert r.json()["revoked"] == [gid], r.text[:200]
        assert env.one("SELECT revoked_at FROM access_grants WHERE id = %s", (gid,))[0], "not revoked"


def operator_invites_mint_list_revoke(env):
    with _Operator(env):
        r = env.client.post("/api/admin/invites", json={"count": 2, "label": "op"}, headers=env.origin)
        assert r.status_code == 200 and len(r.json()["codes"]) == 2, (r.status_code, r.text[:300])
        codes = r.json()["codes"]
        r = env.client.get("/api/admin/invites", params={"label": "op"})
        assert r.status_code == 200 and set(codes) <= {x["code"] for x in r.json()["rows"]}, r.text[:200]
        r = env.client.post("/api/admin/invites/revoke", json={"codes": [codes[0]]}, headers=env.origin)
        assert r.json()["revoked"] == [codes[0]], r.text[:200]
        assert env.one("SELECT revoked_at FROM invite_codes WHERE code = %s", (codes[0],))[0], "not revoked"
        assert env.one("SELECT revoked_at FROM invite_codes WHERE code = %s", (codes[1],))[0] is None


def operator_support_reply_status_and_granted_read(env):
    from backend.services import support as S, db_context as C
    from backend import database as DB
    owner, _ = env.person("support-owner")
    rid = env.one("INSERT INTO support_requests (user_id, kind, entry, status) VALUES (%s, 'question', 'menu', 'open') RETURNING id", (owner,))[0]
    env.q("INSERT INTO support_messages (user_id, request_id, author, body) VALUES (%s, %s, 'person', 'help')", (owner, rid))
    with _Operator(env):
        r = env.client.get("/api/operator/support")
        assert r.status_code == 200 and rid in {x["id"] for x in r.json()["requests"]}, (r.status_code, r.text[:200])
        r = env.client.get(f"/api/operator/support/{rid}")
        assert r.status_code == 200 and len(r.json()["messages"]) == 1, (r.status_code, r.text[:200])
        r = env.client.post(f"/api/operator/support/{rid}/messages", json={"message": "on it"}, headers=env.origin)
        assert r.status_code < 300, (r.status_code, r.text[:200])
        assert env.one("SELECT count(*) FROM support_messages WHERE request_id = %s", (rid,))[0] == 2, "reply not stored"
        r = env.client.patch(f"/api/operator/support/{rid}", json={"status": "waiting"}, headers=env.origin)
        assert r.status_code == 200, (r.status_code, r.text[:200])
    # A second person with their own request, live grant and log row, so a
    # limit that fails has something to show. The record each grant points at.
    other, _ = env.person("support-other")
    def request(who):
        food = env.one("INSERT INTO food_log (user_id, log_date, meal, food_name) VALUES (%s, '2026-01-01', 'lunch', 'x') RETURNING id", (who,))[0]
        req = env.one("INSERT INTO support_requests (user_id, kind, entry, status, ref_table, ref_id) VALUES (%s, 'question', 'menu', 'open', 'food_log', %s) RETURNING id", (who, food))[0]
        gr = env.one("INSERT INTO support_grants (user_id, request_id, scope, ref_table, ref_id, expires_at) VALUES (%s, %s, 'record', 'food_log', %s, now() + interval '1 day') RETURNING id", (who, req, food))[0]
        env.q("INSERT INTO support_access_log (user_id, request_id, grant_id, author_operator_id, table_name, record_id, row_count) VALUES (%s, %s, %s, 1, 'food_log', %s, 1)", (who, req, gr, str(food)))
        return req, gr, food
    req, grant, food = request(owner)
    req2, grant2, _ = request(other)
    logs = lambda: env.one("SELECT count(*) FROM support_access_log WHERE request_id = %s", (req,))[0]
    before = logs()
    with _Operator(env):
        r = env.client.get(f"/api/operator/support/{req}/granted")
        assert r.status_code == 200 and r.json()["outcome"] == "read" and r.json()["record_id"] == str(food), (r.status_code, r.text[:200])
    assert logs() == before + 1, "the read wasn't logged"
    if _routed(env):
        def under(subject, sql, params=()):
            with C.cross_user("op.support_granted", subject=subject), DB.get_db_context() as conn:
                rows = conn.execute(sql, params).fetchall()
                conn.rollback()
            return rows
        for table in ("support_requests", "support_grants", "support_access_log", "food_log"):
            seen = {x["user_id"] for x in under(owner, f"SELECT DISTINCT user_id FROM {table}")}
            assert seen == {owner}, f"the granted read saw {table} rows for {seen}, wanted only the grantor"
        assert not under(owner, "SELECT id FROM support_requests WHERE id = %s", (req2,)), "another's request was readable"
        assert not under(owner, "SELECT id FROM support_grants WHERE id = %s", (grant2,)), "another's grant was readable"
        # The log row is written for the grantor only.
        with C.cross_user("op.support_granted", subject=owner), DB.get_db_context() as conn:
            assert _denied(lambda: conn.execute(
                "INSERT INTO support_access_log (user_id, request_id, grant_id, author_operator_id, table_name, record_id, row_count) "
                "VALUES (%s, %s, %s, 1, 'food_log', '1', 1)", (other, req2, grant2))), "another person's log row was written"
            conn.rollback()
        # The FOR SHARE takes the row lock under its own policy, and writes nothing.
        with C.cross_user("op.support_granted", subject=owner), DB.get_db_context() as conn:
            assert _denied(lambda: conn.execute("UPDATE support_grants SET revoked_reason = 'person' WHERE id = %s", (grant,))), \
                "the granted read could write a grant"
            conn.rollback()
    env.q("UPDATE support_grants SET revoked_at = now(), revoked_reason = 'person' WHERE user_id = %s", (owner,))
    with _Operator(env):
        r = env.client.get(f"/api/operator/support/{req}/granted")
        assert r.status_code >= 400 and "no_grant" in r.text, (r.status_code, r.text[:200])
    assert logs() == before + 1, "a refused read was logged"
    if _routed(env):
        assert not under(owner, "SELECT DISTINCT user_id FROM food_log"), "the read outlived the grant"
        assert {x["user_id"] for x in under(owner, "SELECT DISTINCT user_id FROM support_requests")} == {owner}, "the request list went with it"


def person_blood_upload_stores_results_and_tallies_names(env):
    """The upload's write path as the person: their rows under hh_app, the
    registry and the name tally under their own reason, after the commit."""
    from backend.routers import upload as UP
    from backend.auth.dependencies import User
    from backend.services import biomarker_registry as breg, db_context as C
    uid, _ = env.person("blood-person")
    other, _ = env.person("blood-other")
    known = next(iter(breg.SEED_ALIASES))
    odd = f"oddmarker-{secrets.token_hex(3)}"
    rows = [{"name": known, "value": 1.5, "unit": None, "category": "x"},
            {"name": odd, "value": 2.5, "unit": "U/L", "category": "x"}]
    result = {"test_date": "2026-02-03", "lab_name": "Lab"}
    before = (env.one("SELECT seen_count FROM biomarker_review_queue WHERE raw_name = %s", (odd,)) or [0])[0]
    with C.as_user(uid):
        out = UP._store_blood_test(User(email=f"{uid}@test.example", name="b", picture="", user_id=uid), result, rows,
                                   "f.pdf", "rules", 0, time.monotonic(), False)
    report = env.one("SELECT id FROM blood_test_reports WHERE user_id = %s", (uid,))[0]
    names = {r[0]: r[1] for r in env.q("SELECT biomarker_name, canonical_id FROM blood_test_results WHERE report_id = %s", (report,))}
    assert len(names) == 2, names
    assert names.get(odd) is None and any(v for v in names.values()), names
    assert env.one("SELECT seen_count FROM biomarker_review_queue WHERE raw_name = %s", (odd,))[0] == before + 1, "name not tallied"
    assert not env.q("SELECT 1 FROM blood_test_reports WHERE user_id = %s", (other,)), "filed under someone else"
    # Under the roles, the person's own connection can't write the shared tables.
    if _routed(env):
        st, conn = _as(uid)
        with st:
            assert _denied(lambda: conn.execute("INSERT INTO biomarker_aliases (raw_name, canonical_id, match_type) VALUES ('x', 'y', 'manual')")), \
                "hh_app wrote an alias"
            conn.rollback()
            assert _denied(lambda: conn.execute("INSERT INTO biomarker_review_queue (raw_name, seen_count, status) VALUES ('x', 1, 'pending')")), \
                "hh_app wrote the queue"
            conn.rollback()


def person_genome_copy_goes_through_the_policy(env):
    """A person's COPY: straight in as the owner, through copy_via_temp bound
    to a role, where the policy's WITH CHECK holds it to their own rows."""
    from backend.services import genome_store as GS, db_context as C
    from backend import database as DB
    uid, _ = env.person("copy-person")
    other, _ = env.person("copy-other")
    cols = ("user_id", "rsid", "chrom", "pos", "ref", "alt", "genotype", "zygosity")
    with C.as_user(uid):
        raw = DB.get_raw_connection()
        try:
            cur = raw.cursor()
            GS._copy_into(cur, "variants", cols, [f"{uid}\trs9\t1\t{(uid % 1000) + 1}\tA\tG\tA/G\theterozygous"])
            raw.commit()
            assert env.one("SELECT count(*) FROM variants WHERE user_id = %s", (uid,))[0] == 1, "the copy didn't land"
            if _routed(env):
                assert _denied(lambda: GS._copy_into(cur, "variants", cols, [f"{other}\trs9\t1\t7\tA\tG\tA/G\theterozygous"])), \
                    "a row for someone else went in"
                raw.rollback()
        finally:
            DB.return_raw_connection(raw)


def person_gnomad_lookup_caches_insert_only(env):
    from backend.services import gnomad
    uid, _ = env.person("gnomad-person")
    real = gnomad.fetch_from_api
    gnomad.fetch_from_api = lambda *a, **k: {"af": 0.1, "ac": 1, "an": 10, "nhomalt": 0, "popmax_af": 0.2, "popmax_pop": "nfe"}
    pos = secrets.randbelow(10**8) + 1
    try:
        st, conn = _as(uid)
        with st:
            got = gnomad.get_frequency(conn, "1", pos, "A", "G")
            assert got["found"], got
            again = gnomad.get_frequency(conn, "1", pos, "A", "G")
            assert again["found"], again
            if _routed(env):
                assert _denied(lambda: conn.execute("UPDATE gnomad_frequencies SET af = 0 WHERE pos = %s", (pos,))), "hh_app updated the cache"
                conn.rollback()
    finally:
        gnomad.fetch_from_api = real
    assert env.one("SELECT count(*) FROM gnomad_frequencies WHERE pos = %s", (pos,))[0] == 1


def operator_biomarker_approve_is_held_to_their_own_results(env):
    op = _Operator(env, "bio-op")
    canonical = env.one("SELECT canonical_id FROM biomarker_registry LIMIT 1")[0]
    raw = f"marker-{secrets.token_hex(3)}"
    env.q("INSERT INTO biomarker_review_queue (raw_name, status) VALUES (%s, 'pending')", (raw,))
    other, _ = env.person("bio-other")
    def result(user):
        rep = env.one("INSERT INTO blood_test_reports (user_id, test_date) VALUES (%s, '2026-01-02') RETURNING id", (user,))[0]
        return env.one("INSERT INTO blood_test_results (report_id, biomarker_name, value) VALUES (%s, %s, 1) RETURNING id", (rep, raw))[0]
    mine, theirs = result(op.uid), result(other)
    with op:
        r = env.client.get("/api/biomarkers/review-queue")
        assert r.status_code == 200 and raw in {x["raw_name"] for x in r.json()["pending"]}, r.text[:200]
        r = env.client.post("/api/biomarkers/review-queue/approve", json={"raw_name": raw, "canonical_id": canonical}, headers=env.origin)
        assert r.status_code == 200 and r.json()["success"], r.text[:200]
    assert env.one("SELECT canonical_id FROM biomarker_aliases WHERE raw_name = %s", (raw,))[0] == canonical
    assert env.one("SELECT canonical_id FROM blood_test_results WHERE id = %s", (mine,))[0] == canonical, "own result not mapped"
    assert env.one("SELECT canonical_id FROM blood_test_results WHERE id = %s", (theirs,))[0] is None, "another's result changed"


def operator_biomarker_approve_survives_a_crash_between_its_steps(env):
    """Two transactions, two principals. A crash between them must leave the
    name in the queue, or nothing prompts the retry that finishes the job."""
    op = _Operator(env, "bio-crash")
    canonical = env.one("SELECT canonical_id FROM biomarker_registry LIMIT 1")[0]
    raw = f"marker-{secrets.token_hex(3)}"
    env.q("INSERT INTO biomarker_review_queue (raw_name, status) VALUES (%s, 'pending')", (raw,))
    rep = env.one("INSERT INTO blood_test_reports (user_id, test_date) VALUES (%s, '2026-01-02') RETURNING id", (op.uid,))[0]
    mine = env.one("INSERT INTO blood_test_results (report_id, biomarker_name, value) VALUES (%s, %s, 1) RETURNING id", (rep, raw))[0]
    body = {"raw_name": raw, "canonical_id": canonical}
    queued = lambda: raw in {x["raw_name"] for x in env.client.get("/api/biomarkers/review-queue").json()["pending"]}
    with op:
        for step in ("INSERT INTO biomarker_aliases", "UPDATE blood_test_results SET canonical_id"):
            with _FailOnce(step) as f:
                try:
                    env.client.post("/api/biomarkers/review-queue/approve", json=body, headers=env.origin)
                    raise AssertionError("the failure was swallowed")
                except RuntimeError:
                    pass
            assert f.fired and queued(), f"after a crash at {step!r} the name left the queue"
        r = env.client.post("/api/biomarkers/review-queue/approve", json=body, headers=env.origin)
        assert r.status_code == 200 and r.json()["success"], r.text[:200]
        assert not queued(), "the retry did not clear the queue"
    assert env.one("SELECT canonical_id FROM blood_test_results WHERE id = %s", (mine,))[0] == canonical, "own result not mapped"
    assert env.one("SELECT canonical_id FROM biomarker_aliases WHERE raw_name = %s", (raw,))[0] == canonical


def operator_costs_read_across_accounts(env):
    uid, _ = env.person("cost-row")
    env.q("INSERT INTO usage_events (user_id, category, units, unit, occurred_at) VALUES (%s, 'ai', 1, 'call', now())", (uid,))
    with _Operator(env):
        r = env.client.get("/api/admin/costs")
    assert r.status_code == 200, (r.status_code, r.text[:300])
    assert str(uid) in r.text or r.json().get("people"), r.text[:300]


def sweeps_change_what_they_should(env):
    """The owner's answer and the roles': each pass does its one job, on real rows."""
    from backend import main
    from backend.routers import food_import as F
    from backend.services import usage_retention, weekly_digest, gratitude_prompts
    from backend.services.mail import dispatcher
    from backend.services.account_data import resume_open_deletions  # noqa: F401 (held out: account.delete)
    from backend.services import account_data as AD
    uid, email = env.person("sweeper")
    job = f"job-{secrets.token_hex(4)}"
    env.q("INSERT INTO nutrition_imports (job_id, user_id, status, updated_at) "
          "VALUES (%s, %s, 'preview', now() - interval '2 hours')", (job, uid))
    F.sweep_abandoned()
    assert env.one("SELECT status FROM nutrition_imports WHERE job_id = %s", (job,))[0] == "cancelled", "preview not cancelled"
    env.q("INSERT INTO account_exports (id, user_id, status, expires_at) VALUES (%s, %s, 'ready', now() - interval '1 day')", (secrets.token_hex(8), uid))
    env.q("INSERT INTO usage_events (user_id, category, units, unit, occurred_at) VALUES (%s, 'ai', 1, 'call', now() - interval '14 months')", (uid,))
    real = AD.resume_open_deletions
    AD.resume_open_deletions = lambda *a, **k: []
    try:
        main._account_jobs_once(False)
    finally:
        AD.resume_open_deletions = real
    assert env.one("SELECT status FROM account_exports WHERE user_id = %s", (uid,))[0] == "expired", "export not expired"
    usage_retention.run_sweep()
    assert env.one("SELECT count(*) FROM usage_events WHERE user_id = %s", (uid,))[0] == 0, "old usage row kept"
    env.q("UPDATE users SET name = 'Sweeper' WHERE id = %s", (uid,))
    out = weekly_digest.run()
    assert out["errors"] == 0 and out["people"] >= 1, out
    assert env.one("SELECT count(*) FROM notification_sends WHERE user_id = %s AND kind = 'weekly_digest'", (uid,))[0] == 1, "not claimed as the person"
    out = gratitude_prompts.run()
    assert out["errors"] == 0, out
    env.q("INSERT INTO email_outbox (kind, to_address, from_address, subject, html, text, headers, dedupe_key, status, next_attempt_at) "
          "VALUES ('waitlist_confirmation', %s, 'a@b', 's', 'h', 't', '{}', %s, 'pending', now())", (email, secrets.token_hex(6)))
    counts = dispatcher.dispatch()
    assert counts.get("sent", 0) + counts.get("suppressed", 0) >= 1, counts


def activation_marks_the_user(env):
    from backend.services import activation as A, db_context as C
    uid, _ = env.person("activate-real")
    with C.as_user(uid):
        for tool, args in (("get_biometrics", {"metric": "sleep"}), ("get_labs", {})):
            A.record_call(uid, tool, args, {"rows": [{"x": 1}]}, session_id="s1")
    row = env.one("SELECT activated_at, activation_sources FROM users WHERE id = %s", (uid,))
    assert row and row[0] and len(row[1]) == 2, row
    assert env.one("SELECT count(*) FROM invite_codes WHERE inviter_user_id = %s AND reason = 'activation'", (uid,))[0] == 3


def activation_issues_codes_once(env):
    from backend.services import invites as I
    uid, _ = env.person("activator")
    codes = I.issue_for_activation(uid)
    assert len(codes) == I.PER_ACTIVATION, codes
    assert I.issue_for_activation(uid) == [], "issued twice"
    assert env.one("SELECT count(*) FROM invite_codes WHERE inviter_user_id = %s AND reason = 'activation'", (uid,))[0] == len(codes)


def onboarding_reads_its_waitlist_answers(env):
    from backend.routers import onboarding as O
    from backend.services import db_context as C
    from backend import database as DB
    uid, email, cookies = _session(env, "onboarder")
    env.q("INSERT INTO waitlist (email, tracks, ai, has_blood_test) VALUES (%s, %s, 'claude', TRUE)",
          (email, json.dumps(["oura"])))
    other = env.addr("not-mine")
    env.q("INSERT INTO waitlist (email, tracks, ai) VALUES (%s, '[]', 'both')", (other,))
    with C.as_user(uid), DB.get_db_context() as conn:
        got = O._waitlist_answers(conn, uid)
    assert got and got["ai"] == "claude" and got["tracks"] == ["oura"], got
    r = env.client.get("/api/onboarding", cookies=cookies)
    assert r.status_code == 200, (r.status_code, r.text[:300])


def onboarding_complete_times_from_the_first_sign_in(env):
    from backend.routers import onboarding as O
    uid, email, cookies = _session(env, "finisher")
    env.q("UPDATE access_grants SET first_sign_in_at = now() - interval '1 hour' WHERE email = %s", (email,))
    seen = []
    real = O.funnel.track
    O.funnel.track = lambda *a, **k: seen.append((a, k))
    try:
        r = env.client.post("/api/onboarding/complete", cookies=cookies, headers=env.origin)
    finally:
        O.funnel.track = real
    assert r.status_code == 200, (r.status_code, r.text[:300])
    secs = [k.get("seconds_since_signup") for a, k in seen if a[1:2] == ("onboarding_completed",)]
    assert secs and 3500 <= secs[0] <= 3700, (secs, seen[:2])


def share_card_create_and_public_view(env):
    from backend.services import invites as I
    uid, email, cookies = _session(env, "sharer")
    env.q("UPDATE users SET name = 'Taylor Lovelace' WHERE id = %s", (uid,))
    env.q("INSERT INTO phenoage_results (user_id, as_of_date, phenoage, chronological_age, delta) VALUES (%s, '2026-01-02', 40, 45, -5)", (uid,))
    code = I.new_code()
    env.q("INSERT INTO invite_codes (code, inviter_user_id, minted_by, reason, expires_at) "
          "VALUES (%s, %s, 't', 'operator', now() + interval '1 day')", (code, uid))
    r = env.client.post("/api/share/bio-age", json={"include_invite": True}, cookies=cookies, headers=env.origin)
    assert r.status_code in (200, 201), (r.status_code, r.text[:300])
    token = r.json()["token"]
    assert env.one("SELECT invite_code FROM bio_age_cards WHERE token = %s", (token,))[0] == code, "no invite on the card"
    pub = env.client.get(f"/api/share/bio-age/{token}")
    assert pub.status_code == 200, (pub.status_code, pub.text[:300])
    view = pub.json()
    assert view["invite_code"] == code and view["inviter_first_name"] == "Taylor", view
    assert env.client.get(f"/s/{token}").status_code == 200
    r = env.client.get("/api/share/bio-age/" + "A" * len(token))
    assert r.status_code == 404, r.status_code


def expired_credentials_are_swept(env):
    from backend.services import credential_purge as P
    uid, _ = env.person("sweep")
    tag = secrets.token_hex(4)
    env.q("INSERT INTO oauth_clients (client_id, client_secret_hash, name, created_at) VALUES (%s, '', 'c', 'now')", (f"c-{tag}",))
    past = "2020-01-01T00:00:00+00:00"
    future = "2099-01-01T00:00:00+00:00"
    env.q("INSERT INTO oauth_states (state, expires_at, flow, params) VALUES (%s, %s, 'f', '{}'), (%s, %s, 'f', '{}')",
          (f"old-{tag}", past, f"new-{tag}", future))
    env.q("INSERT INTO revoked_sessions (jti, expires_at) VALUES (%s, %s), (%s, %s)",
          (f"old-{tag}", past, f"new-{tag}", future))
    env.q("INSERT INTO oauth_refresh_tokens (id, token_hash, client_id, user_id, created_at, expires_at) VALUES "
          "(%s, %s, %s, %s, 'now', %s), (%s, %s, %s, %s, 'now', %s)",
          (f"old-{tag}", f"oh-{tag}", f"c-{tag}", uid, past, f"new-{tag}", f"nh-{tag}", f"c-{tag}", uid, future))
    env.q("INSERT INTO oauth_authorization_codes (code, client_id, user_id, redirect_uri, created_at, expires_at) VALUES "
          "(%s, %s, %s, 'r', 'now', %s), (%s, %s, %s, 'r', 'now', %s)",
          (f"old-{tag}", f"c-{tag}", uid, past, f"new-{tag}", f"c-{tag}", uid, future))
    P.sweep()
    for table, col in (("oauth_states", "state"), ("revoked_sessions", "jti"), ("oauth_refresh_tokens", "id"),
                       ("oauth_authorization_codes", "code")):
        left = {r[0] for r in env.q(f"SELECT {col} FROM {table} WHERE {col} IN (%s, %s)", (f"old-{tag}", f"new-{tag}"))}
        assert left == {f"new-{tag}"}, (table, left)


def logout_leaves_no_keyed_delete(env):
    """The DELETE left the logout path; a revoked session whose time is up is the sweep's."""
    from backend.auth.token_manager import token_manager as T
    tok = T.create_session_token(email=env.email, name="x", picture="")
    jti = T.decode_token(tok).jti
    env.q("INSERT INTO revoked_sessions (jti, expires_at) VALUES ('expired-' || %s, '2020-01-01')", (jti,))
    r = env.client.post("/api/auth/logout", cookies=_cookies(env, tok), headers=env.origin)
    assert r.status_code == 200, r.status_code
    assert env.one("SELECT count(*) FROM revoked_sessions WHERE jti = 'expired-' || %s", (jti,))[0] == 1, "logout purged"
    env.q("DELETE FROM revoked_sessions WHERE jti = 'expired-' || %s", (jti,))


def device_connect_state(env):
    from backend.routers import oura as O, withings as W
    from backend.services import device_connect as dc
    uid, _ = env.person("device")
    for flow, mod in (("oura", O), ("withings", W)):
        state = f"{flow}-{secrets.token_hex(6)}"
        env.q("INSERT INTO oauth_states (state, expires_at, flow, user_id, native) "
              "VALUES (%s, now() + interval '5 minutes', %s, %s, TRUE)", (state, flow, uid))
        assert mod._peek_native_state(state) is True, f"{flow} peek"
        info = dc.consume_state(state, flow)
        assert info and info["user_id"] == uid, f"{flow} consume"
        assert env.one("SELECT count(*) FROM oauth_states WHERE state = %s", (state,))[0] == 0, "state not spent"


def oura_webhook_owner(env):
    from backend.routers import oura as O
    from backend.services import db_context as C
    uid, _ = env.person("ourawh")
    oid = f"oura-{secrets.token_hex(6)}"
    env.q("INSERT INTO oura_accounts (user_id, oura_user_id) VALUES (%s, %s)", (uid, oid))
    with C.auth_bound(key=("oura_accounts", oid), source="oura_signature"):
        assert O._webhook_owner(oid) == uid, "owner"
    with C.auth_bound(key=("oura_accounts", "someone-else"), source="oura_signature"):
        got = O._webhook_owner(oid)
    if os.environ.get("HH_PASS") == "routed":
        assert got is None, "a key for another account must not find this one"


def single_user_first_start(env):
    from backend.services import single_user as S
    email = env.addr("solo")
    real_enabled, real_owner = S.enabled, S.owner_email
    S.enabled, S.owner_email = (lambda: True), (lambda: email)
    try:
        S.ensure_account()
    finally:
        S.enabled, S.owner_email = real_enabled, real_owner
    uid = env.one("SELECT id FROM users WHERE email = %s", (email,))
    assert uid and env.one("SELECT user_id FROM user_identities WHERE lower(email) = %s", (email,))[0] == uid[0]


FLOWS = [web_sign_in_new_person, session_cookie_reads_me, second_sign_in_updates_the_identity,
         linked_alias_resolves_to_its_person, logout_revokes_the_session, mobile_sign_in_and_redeem,
         waitlist_join_and_confirmation, waitlist_second_join_is_not_first_time,
         oversized_identifier_is_refused_not_500, invite_landing_and_redeem, invite_redeemed_at_sign_in,
         refused_sign_in_keeps_the_authorization, app_resume_handle, oauth_register_approve_exchange_refresh,
         static_client_credentials, device_connect_state,
         oura_webhook_owner, single_user_first_start, my_invites_listed_and_revoked, activation_issues_codes_once,
         readonly_reason_cannot_delete, ops_scoped_policy_refuses_another_reason, share_card_hides_spent_invite_routed,
         bio_age_cards_no_filter_returns_one_row, waitlist_prefill_by_linked_address_routed,
         hh_app_cannot_mint_for_another_inviter, hh_app_cannot_update_invite_owner, redeemed_names_reaches_only_redeemers,
         first_names_matches_address_case, invite_grant_requires_invite_source_and_presented_code,
         consent_is_the_persons_and_an_owned_client_stays_owned, hh_app_identity_and_scope_writes_are_held,
         operator_waitlist_approve_decline_revoke, operator_access_list_and_revoke, operator_invites_mint_list_revoke,
         operator_support_reply_status_and_granted_read,
         person_blood_upload_stores_results_and_tallies_names, person_gnomad_lookup_caches_insert_only,
         person_genome_copy_goes_through_the_policy,
         operator_biomarker_approve_is_held_to_their_own_results, operator_biomarker_approve_survives_a_crash_between_its_steps, operator_costs_read_across_accounts,
         sweeps_change_what_they_should,
         activation_marks_the_user, outbox_insert_refuses_a_user_id, oura_webhook_route_binds_after_signature,
         cold_cache_bearer_resolves, split_record_identity_retries_cleanly,
         split_refresh_chain_revoke_can_retry, split_consent_then_binding_recovers, bare_delete_under_purge_keeps_live_rows,
         approve_client_binds_only_the_named_person, invite_key_reaches_inviter_only_while_live, hh_app_sees_only_its_own_codes_and_answers, onboarding_reads_its_waitlist_answers, onboarding_complete_times_from_the_first_sign_in,
         share_card_create_and_public_view, expired_credentials_are_swept, logout_leaves_no_keyed_delete]


def run_pass(label, only=None):
    from backend.services import db_context as C
    print(f"\n{label}")
    env = Env(f"{label[:1]}{secrets.token_hex(3)}")
    C.configure(mode="bound", strict=True) if label == "routed" else C.configure(mode="shadow", strict=False)
    os.environ["HH_PASS"] = label
    if label == "routed":
        os.environ["HH_DB_ROLE"] = "app"     # the pool is already open; only seed_if_owner reads this
    else:
        os.environ.pop("HH_DB_ROLE", None)
    from backend.auth.token_manager import TokenManager
    from backend.auth.dependencies import _forget_person
    from backend.middleware import rate_limit as RL
    TokenManager._revoked, TokenManager._revoked_until = set(), 0.0
    _forget_person()
    for flow in FLOWS:
        if only and flow.__name__ not in only:
            continue
        query_errors.clear()
        err = None
        RL._counter._hits.clear()     # a flow's calls shouldn't spend the next one's rate limit
        env.client.cookies.clear()    # httpx 0.28 sends per-request cookies before jar cookies; a prior flow's Set-Cookie must not override the next flow's cookies=
        try:
            flow(env)
        except Exception as e:  # noqa: BLE001
            err = f"{type(e).__name__}: {e}"
            if os.environ.get("AUTH_Q_VERBOSE"):
                traceback.print_exc()
        check(f"{label}: {flow.__name__}", err is None and not query_errors, (err, query_errors[:3]))
    env.o.close()


def test_the_bindings_change_nothing_as_owner():
    """An owner in bound mode sees the same rows whatever a transaction binds."""
    from backend.services import db_context as C
    print("\nas the owner, a binding changes no result")
    C.configure(mode="bound", strict=False)
    c = psycopg2.connect(OWNER_URL, connection_factory=C.HHConnection)
    try:
        counts = {}
        for name, bind in (("no principal", None), ("AuthKey", C.AuthKey("x@y.example", "mcp_tokens:zzz")),
                           ("Person", C.Person(1))):
            token = C._principal.set(bind)
            try:
                cur = c.cursor()
                cur.execute("SELECT (SELECT count(*) FROM users), (SELECT count(*) FROM access_grants), "
                            "(SELECT count(*) FROM mcp_tokens)")
                counts[name] = cur.fetchone()
                c.rollback()
            finally:
                C._principal.reset(token)
        check("the owner's counts are the same with every binding", len(set(counts.values())) == 1 and counts["AuthKey"][0] > 0, counts)
    finally:
        c.close()
        C.configure(mode="shadow", strict=False)


def test_no_reason_opens_every_persons_rows():
    """hh_ops_all is an allowlist, empty today, and each reason reaches only its own."""
    from backend.services import db_context as C
    print("\nhh_ops: a reason reaches only what it lists")
    C.configure(mode="bound", strict=False)
    o = psycopg2.connect(OWNER_URL)
    o.autocommit = True
    cur = o.cursor()
    cur.execute("INSERT INTO users (email, name, analytics_id) VALUES ('ops-probe@auth-test.example', 'Probe', 'x') RETURNING id")
    uid = cur.fetchone()[0]
    cur.execute("INSERT INTO food_log (user_id, log_date, meal, food_name) VALUES (%s, '2026-01-01', 'lunch', 'probe')", (uid,))
    cur.execute("SELECT count(*) FROM users WHERE kind = 'person'")
    people = cur.fetchone()[0]
    c = psycopg2.connect(f"postgresql://hh_ops:{RUNTIME_PW}@{HOST}:{PORT}/{TEST_DB}", connection_factory=C.HHConnection)
    try:
        for reason in sorted(C.CROSS_USER_REASONS):
            with C.cross_user(reason):
                k = c.cursor()
                k.execute("SELECT count(*) FROM food_log")
                n = k.fetchone()[0]
                c.rollback()
            check(f"{reason}: no person's food_log", n == 0, n)
    finally:
        c.close()
        o.close()
        C.configure(mode="shadow", strict=False)


def test_settings_cleared_after_a_keyed_transaction():
    from backend.services import db_context as C
    print("\nthe credential settings don't outlive their transaction")
    C.configure(mode="bound", strict=False)
    c = psycopg2.connect(f"postgresql://hh_auth:{RUNTIME_PW}@{HOST}:{PORT}/{TEST_DB}", connection_factory=C.HHConnection)
    read = ("SELECT current_setting('hh.auth_email', true), current_setting('hh.auth_key', true)")
    try:
        with C.auth_bound(key=("oauth_states", "a'%b"), source="presented"):
            cur = c.cursor()
            cur.execute(read + " WHERE %s = 'p'", ("p",))
            got = cur.fetchone()
            check("a value with quotes and % reaches Postgres intact, beside a caller's parameter",
                  got[1] == "oauth_states:a'%b", got)
            c.rollback()
        cur = c.cursor()
        cur.execute(read)
        check("the next transaction has them explicitly empty", cur.fetchone() == ("", ""))
        c.rollback()
        cur = c.cursor()
        cur.execute("SELECT set_config('hh.auth_key', 'mcp_tokens:leak', false)")
        c.commit()
        with C.as_user(1):
            cur = c.cursor()
            cur.execute(read)
            check("a stray session-level value doesn't reach a person's transaction", cur.fetchone() == ("", ""))
            c.rollback()
    finally:
        c.close()
        C.configure(mode="shadow", strict=False)


def _run() -> int:
    _refuse_unless_throwaway()
    try:
        _bootstrap()
        _record_query_errors()
        from backend import database as DB
        owner_pool = DB._pool
        routing = RoutingPool()
        only = set(filter(None, os.environ.get("AUTH_Q_ONLY", "").split(","))) or None
        DB._pool = routing
        run_pass("routed", only)
        DB._pool = owner_pool
        run_pass("owner", only)
        test_the_bindings_change_nothing_as_owner()
        test_settings_cleared_after_a_keyed_transaction()
        test_no_reason_opens_every_persons_rows()
        routing.closeall()
        owner_pool.closeall()
        DB._pool = None
    finally:
        _drop_all()
    print(f"\n{len(failures)} failed: {failures}" if failures else "\nall passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
