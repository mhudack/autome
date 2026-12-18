#!/usr/bin/env python3
"""A sign-in completes only in the browser or app that started it (HUD-103).

Login CSRF: A starts a Google sign-in for A's own account, stops before the
callback, and hands B the link. B's browser (or B's app, through the
fulldna:// deep link) came back signed in as A, and B's uploads, logs and
HealthKit sync went into A's account.

Pins:
  web    every start (POST /login/start, GET /login, /oauth/authorize) sets an
         HttpOnly, SameSite=Lax binding cookie; `state` is an HMAC of it; the
         callback refuses a missing, foreign, reused or expired binding, before
         Google's code is ever exchanged;
  mobile a start without a PKCE challenge is refused (no grace window); the
         deep link carries a one-time code, never a token; the code buys a
         token only with the verifier, once; and (HUD-106) only with the
         login nonce the app's own /start was given, so knowing a person's
         pending challenge isn't enough to sign their app into another
         account;
  logs   refusals are logged by reason, never by state, nonce or code.

`python backend/routers/test_login_csrf.py`. No database (an in-memory
oauth_states), no Google.
"""

import asyncio
import contextlib
import json
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from fastapi import HTTPException, Response  # noqa: E402

from backend.routers import auth as A  # noqa: E402
from backend.routers import waitlist as W  # noqa: E402
from backend.auth import google_oauth as G  # noqa: E402
from backend.utils import oauth_binding as B  # noqa: E402
import backend.database as DB  # noqa: E402

failures: list[str] = []

# RFC 7636 appendix B.
VERIFIER = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
CHALLENGE = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
FRONT = "https://health.example"


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


# ─── an in-memory oauth_states ────────────────────────────────────────

class Store:
    def __init__(self):
        self.rows: dict[str, dict] = {}

    def conn(self):
        store = self

        class Conn:
            def execute(self, sql, params=()):
                q = " ".join(sql.split())
                out = None
                if q.startswith("INSERT INTO oauth_states"):
                    flow = q.split("VALUES (?, ?, '")[1].split("'")[0]
                    state, expires, p = params[:3]
                    store.rows[state] = {"flow": flow, "expires_at": expires, "params": p,
                                         "user_id": params[3] if len(params) > 3 else None}
                elif q.startswith("DELETE FROM oauth_states WHERE expires_at <"):
                    for k in [k for k, r in store.rows.items() if r["expires_at"] < params[0]]:
                        del store.rows[k]
                elif q.startswith("SELECT flow, params, expires_at FROM oauth_states"):
                    r = store.rows.get(params[0])
                    out = r if r and r["flow"] in ("google", "authorize", "mobile") else None
                elif q.startswith("DELETE FROM oauth_states WHERE state = ? AND flow = ? RETURNING"):
                    r = store.rows.get(params[0])
                    if r and r["flow"] == params[1]:
                        out = store.rows.pop(params[0])
                elif q.startswith("SELECT params, expires_at FROM oauth_states WHERE state = ? AND flow = 'mobile_resume'"):
                    r = store.rows.get(params[0])
                    out = r if r and r["flow"] == "mobile_resume" else None
                elif q.startswith("DELETE FROM oauth_states WHERE state = ? AND flow = 'mobile_resume'"):
                    r = store.rows.get(params[0])
                    if r and r["flow"] == "mobile_resume":
                        del store.rows[params[0]]
                elif q.startswith("DELETE FROM oauth_states WHERE state = ? AND flow = 'mobile_code' RETURNING"):
                    r = store.rows.get(params[0])
                    if r and r["flow"] == "mobile_code":
                        out = store.rows.pop(params[0])
                elif "oauth_states" in q:
                    raise AssertionError(f"unexpected oauth_states statement: {q}")

                class R:
                    def fetchone(_):
                        return out
                return R()

            def commit(self):
                pass
        return Conn()

    def by_flow(self, flow):
        return [(k, r) for k, r in self.rows.items() if r["flow"] == flow]


class Req:
    def __init__(self, cookies=None):
        self.cookies = dict(cookies or {})
        self.headers = {}

        class U:
            scheme = "https"
        self.url = U()


class Logs(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record):
        self.lines.append(record.getMessage())


@contextlib.contextmanager
def world(email_allowed=True):
    """Stub Google, the database and the account side; yield what happened."""
    store = Store()
    seen = {"store": store, "exchanged": [], "tokens": [], "sessions": []}
    cfg = A.auth_config
    tm = A.token_manager

    @contextlib.contextmanager
    def ctx():
        yield store.conn()

    async def exchange(code):
        seen["exchanged"].append(code)
        return {"access_token": "google-at"}

    async def userinfo(_at):
        return G.GoogleUser(email="attacker@example.com", name="A", picture="", google_id="sub-1")

    class Person:
        user_id = 42
        email = "attacker@example.com"

    def mcp_token(**kw):
        seen["tokens"].append(kw)
        return "BEARER-TOKEN", "tid"

    def session(**kw):
        seen["sessions"].append(kw)
        return "SESSION-TOKEN"

    saved = [
        (DB, "get_db_context", ctx), (DB, "purge_expired_oauth_states", DB.purge_expired_oauth_states),
        (G, "get_db_context", ctx), (sys.modules["backend.auth.token_manager"], "get_db_context", ctx),
        (A.google_oauth, "exchange_code", exchange), (A.google_oauth, "get_user_info", userinfo),
        (A, "record_identity", lambda *a, **k: None), (A, "resolve_person", lambda *a, **k: Person()),
        (W, "note_sign_in", lambda *a, **k: None),
        (tm, "create_mcp_token", mcp_token), (tm, "create_session_token", session),
        (tm, "create_waitlist_token", lambda *a, **k: "WL"),
        (cfg, "google_client_id", "cid"), (cfg, "cookie_secure", True),
        (cfg, "frontend_url", FRONT), (cfg, "is_email_allowed", lambda e: email_allowed),
    ]
    old = [(o, n, getattr(o, n)) for o, n, _ in saved]
    for o, n, v in saved:
        setattr(o, n, v)
    logs = Logs()
    A.logger.addHandler(logs)
    seen["logs"] = logs.lines
    try:
        yield seen
    finally:
        A.logger.removeHandler(logs)
        for o, n, v in old:
            setattr(o, n, v)


def cookie_of(resp) -> SimpleCookie:
    c = SimpleCookie()
    for k, v in resp.raw_headers:
        if k.decode().lower() == "set-cookie":
            c.load(v.decode())
    return c


def state_of(url: str) -> str:
    return parse_qs(urlparse(url).query)["state"][0]


def callback(state, cookies=None, code="g-code", error=None):
    return asyncio.run(A.callback(request=Req(cookies), code=code, state=state, error=error))


def location(r) -> str:
    return r.headers["location"]


def web_start_post(invite=None):
    resp = Response()
    out = A.login_start(A.LoginStart(invite=invite), resp)
    nonce = cookie_of(resp)[B.login_cookie()].value
    return state_of(out["url"]), nonce, resp


def web_start_get():
    r = asyncio.run(A.login(request=Req(), invite=None, intent=None))
    return state_of(location(r)), cookie_of(r)[B.login_cookie()].value, r


def refused(r, seen, reason, page="invalid_state"):
    return (location(r) == f"{FRONT}/login?error={page}"
            and any(f"reason={reason}" in line for line in seen["logs"])
            and not seen["exchanged"])


# ─── web ──────────────────────────────────────────────────────────────

def test_the_binding_cookie():
    with world():
        state, nonce, resp = web_start_post()
        name = B.login_cookie()
        c = cookie_of(resp)[name]
        dev = cookie_of(B.bind(Response(), "oura", "S"))
        check("the Oura/Withings binding gets the same prefix",
              "__Host-hh_oura_oauth_state" in dev and dev["__Host-hh_oura_oauth_state"]["path"] == "/"
              and B.matches(Req({"__Host-hh_oura_oauth_state": "S"}), "oura", "S"))
    check("HttpOnly", bool(c["httponly"]))
    check("Secure", bool(c["secure"]))
    check("SameSite=Lax (sent on Google's top-level redirect back)", c["samesite"].lower() == "lax", c["samesite"])
    check("__Host- prefixed, so no sibling subdomain can plant one",
          name == "__Host-hh_login_binding" and c["path"] == "/" and not c["domain"], (c["path"], c["domain"]))
    check("ten minutes", c["max-age"] == "600", c["max-age"])
    check("state is the HMAC of the nonce, not the nonce", state == B.login_state(nonce) and state != nonce)
    check("the nonce isn't in Google's URL", nonce not in state)


def test_web_happy_path_post_start():
    with world() as seen:
        state, nonce, _ = web_start_post(invite="ABCD2345")
        check("the state row is stored as a web sign-in", seen["store"].rows[state]["flow"] == "google")
        r = callback(state, {B.login_cookie(): nonce})
        check("signed in and sent home", location(r) == FRONT and seen["exchanged"] == ["g-code"], location(r))
        c = cookie_of(r)
        check("with a session", A.auth_config.cookie_name in c and seen["sessions"])
        check("and the binding cookie cleared", B.login_cookie() in c and c[B.login_cookie()]["max-age"] == "0")
        check("the state is spent", state not in seen["store"].rows)


def test_web_happy_path_get_start():
    with world() as seen:
        state, nonce, r0 = web_start_get()
        check("GET /login binds too", r0.status_code in (302, 307) and nonce)
        r = callback(state, {B.login_cookie(): nonce})
        check("signed in", location(r) == FRONT and seen["sessions"], location(r))


def test_missing_binding_is_refused():
    with world() as seen:
        state, _nonce, _ = web_start_post()
        r = callback(state, {})
        check("no cookie: refused before Google's code is exchanged", refused(r, seen, "missing_binding"),
              (location(r), seen["logs"]))
        check("no session", not seen["sessions"])


def test_foreign_binding_is_refused():
    """The attack: A's state arrives in B's browser, which holds a cookie
    from B's own sign-in, or none."""
    with world() as seen:
        attacker_state, _attacker_nonce, _ = web_start_post()
        _victim_state, victim_nonce, _ = web_start_post()
        r = callback(attacker_state, {B.login_cookie(): victim_nonce})
        check("someone else's sign-in: refused", refused(r, seen, "foreign_binding"), (location(r), seen["logs"]))
        r = callback(attacker_state, {B.login_cookie(): "made-up"})
        check("a made-up cookie: refused", location(r).endswith("error=invalid_state"))
        check("no session either time", not seen["sessions"])


def test_reused_binding_is_refused():
    with world() as seen:
        state, nonce, _ = web_start_post()
        callback(state, {B.login_cookie(): nonce})
        seen["exchanged"].clear()
        r = callback(state, {B.login_cookie(): nonce})
        check("the same callback twice: refused the second time", refused(r, seen, "unknown_state"),
              (location(r), seen["logs"]))


def test_expired_binding_is_refused():
    with world() as seen:
        state, nonce, _ = web_start_post()
        seen["store"].rows[state]["expires_at"] = datetime.now(timezone.utc) - timedelta(seconds=1)
        r = callback(state, {B.login_cookie(): nonce})
        check("an expired state: refused", refused(r, seen, "expired"), (location(r), seen["logs"]))


def test_unknown_and_missing_state_are_refused():
    with world() as seen:
        r = callback("never-issued", {B.login_cookie(): "x"})
        check("a state never issued", refused(r, seen, "unknown_state"))
        r = callback(None, {})
        check("no state at all", refused(r, seen, "missing_state"))


def test_google_error_still_needs_the_binding():
    with world() as seen:
        state, nonce, _ = web_start_post()
        r = callback(state, {}, code=None, error="access_denied")
        check("an unbound error is refused, not echoed", refused(r, seen, "missing_binding"))
        state, nonce, _ = web_start_post()
        r = callback(state, {B.login_cookie(): nonce}, code=None, error="access_denied")
        check("a bound one says what Google said", location(r) == f"{FRONT}/login?error=access_denied")


def test_the_oauth_front_door_still_works():
    """/oauth/authorize → Google → callback → back to /oauth/authorize."""
    client = {"client_id": "c1", "name": "Claude", "redirect_uris": json.dumps(["https://claude.ai/cb"])}
    saved = A.token_manager.get_oauth_client_by_id
    A.token_manager.get_oauth_client_by_id = lambda cid: client if cid == "c1" else None
    try:
        with world() as seen:
            r = A.oauth_authorize(request=Req(), response_type="code", client_id="c1",
                                  redirect_uri="https://claude.ai/cb", state="client-state",
                                  scope=None, code_challenge=None, code_challenge_method=None,
                                  resumed=None, onboarded=None, expect=None, user=None)
            nonce = cookie_of(r)[B.login_cookie()].value
            state = state_of(location(r))
            check("the authorize hop binds the browser", seen["store"].rows[state]["flow"] == "authorize"
                  and state == B.login_state(nonce))
            r2 = callback(state, {B.login_cookie(): nonce})
            q = parse_qs(urlparse(location(r2)).query)
            check("and resumes into /oauth/authorize with a session",
                  location(r2).startswith("/api/auth/oauth/authorize?") and q.get("resumed") == ["1"]
                  and q.get("client_id") == ["c1"] and q.get("state") == ["client-state"]
                  and A.auth_config.cookie_name in cookie_of(r2), location(r2))
            seen["exchanged"].clear()
            r = A.oauth_authorize(request=Req(), response_type="code", client_id="c1",
                                  redirect_uri="https://claude.ai/cb", state="client-state",
                                  scope=None, code_challenge=None, code_challenge_method=None,
                                  resumed=None, onboarded=None, expect=None, user=None)
            r3 = callback(state_of(location(r)), {})
            check("an authorize link opened in another browser is refused, not sent to the client",
                  refused(r3, seen, "missing_binding"), location(r3))
    finally:
        A.token_manager.get_oauth_client_by_id = saved


# ─── mobile ───────────────────────────────────────────────────────────

def mobile_start(challenge=CHALLENGE):
    """(state, the login nonce the app is given)."""
    out = A.mobile_login_start(A.LoginStart(code_challenge=challenge), Req())
    return state_of(out["url"]), out.get("login_nonce")


def code_of(r) -> str:
    return parse_qs(urlparse(location(r)).query)["code"][0]


def redeem(code, verifier=VERIFIER, nonce=None):
    return A.mobile_redeem(A.MobileRedeemRequest(code=code, code_verifier=verifier, login_nonce=nonce))


def test_mobile_start_without_a_challenge_is_refused():
    with world() as seen:
        try:
            A.mobile_login_start(A.LoginStart(), Req())
            check("POST without a challenge: refused", False)
        except HTTPException as e:
            check("POST without a challenge: 400 app_update_required",
                  e.status_code == 400 and e.detail == {"error": "app_update_required"}, e.detail)
        r = A.mobile_login(request=Req(), invite=None, intent=None, code_challenge=None)
        check("GET without one (a pre-HUD-103 build): the update page",
              location(r) == f"{FRONT}/login?error=app_update_required", location(r))
        try:
            A.mobile_login_start(A.LoginStart(code_challenge="short"), Req())
            check("a malformed challenge: refused", False)
        except HTTPException:
            check("a malformed challenge: refused", True)
        check("no state written for any of them", not seen["store"].by_flow("mobile"))
        check("logged by reason", sum("reason=no_code_challenge" in x for x in seen["logs"]) == 3, seen["logs"])


def test_mobile_happy_path():
    with world() as seen:
        state, nonce = mobile_start()
        r = callback(state)  # no cookie: the system browser shares none with the app
        loc = location(r)
        check("the deep link carries a code", loc.startswith("fulldna://auth?code="), loc)
        check("and the challenge, so the app can ignore a link from another sign-in (HUD-105)",
              parse_qs(urlparse(loc).query).get("cc") == [CHALLENGE], loc)
        check("and no token", "token" not in loc and "BEARER" not in loc and not seen["tokens"])
        code = parse_qs(urlparse(loc).query)["code"][0]
        out = redeem(code, nonce=nonce)
        check("the code, the verifier and the nonce buy a token", out["access_token"] == "BEARER-TOKEN"
              and seen["tokens"][0]["user_id"] == 42 and seen["tokens"][0]["client_name"] == "iOS App"
              and seen["tokens"][0].get("native_app") is True)
        check("the code is spent", not seen["store"].by_flow("mobile_code"))
        state, _ = mobile_start()
        code = parse_qs(urlparse(location(callback(state))).query)["code"][0]
        check("a pending code carries user_id in its column, so account deletion removes it",
              seen["store"].rows[code]["user_id"] == 42)


def _code(seen, with_nonce=False):
    state, nonce = mobile_start()
    code = code_of(callback(state))
    return (code, nonce) if with_nonce else code


def _redeem_refused(seen, code, verifier, reason, nonce=None, error="invalid_grant"):
    try:
        redeem(code, verifier, nonce)
        return False
    except HTTPException as e:
        return (e.status_code == 400 and e.detail == {"error": error}
                and any(f"reason={reason}" in x for x in seen["logs"]))


def test_mobile_redeem_without_a_verifier_is_refused():
    with world() as seen:
        code = _code(seen)
        check("no verifier (a shipped build, or a link handed over): refused",
              _redeem_refused(seen, code, None, "missing_verifier"), seen["logs"])
        check("and the code is spent by the attempt",
              _redeem_refused(seen, code, VERIFIER, "unknown_code"))
        check("no token minted", not seen["tokens"])


def test_mobile_redeem_with_a_wrong_verifier_is_refused():
    """The attack: A's deep link opened on B's phone, whose app holds B's
    verifier (or none)."""
    with world() as seen:
        code = _code(seen)
        other = "x" * 43
        check("someone else's verifier: refused", _redeem_refused(seen, code, other, "wrong_verifier"))
        check("no second try with the right one", _redeem_refused(seen, code, VERIFIER, "unknown_code"))
        check("no token minted", not seen["tokens"])


def test_mobile_redeem_reused_or_expired_is_refused():
    with world() as seen:
        code, nonce = _code(seen, with_nonce=True)
        redeem(code, nonce=nonce)
        check("a code redeemed twice: refused", _redeem_refused(seen, code, VERIFIER, "unknown_code", nonce))
        code = _code(seen)
        seen["store"].rows[code]["expires_at"] = datetime.now(timezone.utc) - timedelta(seconds=1)
        check("an expired code: refused", _redeem_refused(seen, code, VERIFIER, "expired"))
        check("a made-up code: refused", _redeem_refused(seen, "nope", VERIFIER, "unknown_code"))
        check("one token, for the one good redemption", len(seen["tokens"]) == 1)


def test_mobile_state_from_before_the_deploy_is_refused():
    with world() as seen:
        seen["store"].rows["old"] = {"flow": "mobile", "params": json.dumps({"platform": "mobile"}),
                                     "expires_at": datetime.now(timezone.utc) + timedelta(minutes=5)}
        r = callback("old")
        check("a mobile state with no challenge: the update page",
              refused(r, seen, "no_code_challenge", page="app_update_required"), (location(r), seen["logs"]))


def test_mobile_callback_is_single_use():
    with world() as seen:
        state, _ = mobile_start()
        callback(state)
        seen["exchanged"].clear()
        r = callback(state)
        check("the same mobile callback twice: refused", refused(r, seen, "unknown_state"))


def test_a_refused_app_sign_in_keeps_the_challenge():
    with world(email_allowed=False) as seen:
        r = callback(mobile_start()[0])
        frag = location(r).split("#", 1)[1]
        check("the waitlist page gets the app's challenge, so its sign-in ends in the app",
              "&app=1" in frag and f"&cc={CHALLENGE}" in frag, frag)
        check("not the verifier", VERIFIER not in location(r))
        check("no code minted", not seen["store"].by_flow("mobile_code"))


# ─── a known pending challenge (HUD-106) ──────────────────────────────
#
# The attack: B's app has a sign-in pending under challenge C, and A has
# learned C. A starts a sign-in of A's own under C, finishes it with A's
# Google account, and sends B the fulldna://auth?code=…&cc=C link. It carries
# B's challenge, so B's app takes it, and B's verifier matches it.

def _legacy_window(open_):
    """Move the no-nonce window's end to either side of now."""
    A.LEGACY_NONCELESS_REDEEM_UNTIL = datetime.now(timezone.utc) + timedelta(days=1 if open_ else -1)


def test_a_known_challenge_is_not_enough():
    with world() as seen:
        _, victim_nonce = mobile_start()               # B's app, pending
        attacker_state, attacker_nonce = mobile_start()  # A, under B's challenge
        check("every start is given a nonce", bool(victim_nonce) and bool(attacker_nonce))
        check("A's start is given a different one", victim_nonce != attacker_nonce)
        link = location(callback(attacker_state))      # A signs in as A
        check("A's link carries B's challenge (what made HUD-105's check pass)",
              parse_qs(urlparse(link).query).get("cc") == [CHALLENGE], link)
        check("and not A's nonce", attacker_nonce not in link)
        code = parse_qs(urlparse(link).query)["code"][0]
        check("B's app, with B's verifier and B's nonce: refused",
              _redeem_refused(seen, code, VERIFIER, "wrong_login_nonce", victim_nonce), seen["logs"])
        check("no token minted", not seen["tokens"])
        check("and the code is spent by the attempt",
              _redeem_refused(seen, code, VERIFIER, "unknown_code", attacker_nonce))


def test_a_code_with_no_binding_is_refused_to_a_build_that_sends_a_nonce():
    """A can't downgrade B's current build by starting the sign-in the old
    way, through GET /mobile/login, which issues no nonce."""
    with world() as seen:
        _, victim_nonce = mobile_start()
        r = A.mobile_login(request=Req(), invite=None, intent=None, code_challenge=CHALLENGE)
        code = code_of(callback(state_of(location(r))))
        check("an unbound code with B's nonce: refused",
              _redeem_refused(seen, code, VERIFIER, "wrong_login_nonce", victim_nonce), seen["logs"])
        check("no token minted", not seen["tokens"])


def test_the_nonce_goes_only_to_the_app():
    with world() as seen:
        out = A.mobile_login_start(A.LoginStart(code_challenge=CHALLENGE), Req())
        nonce, url = out["login_nonce"], out["url"]
        state = state_of(url)
        row = seen["store"].rows[state]
        check("not in Google's URL", nonce not in url)
        check("the state keeps its HMAC, not the nonce",
              nonce not in row["params"] and json.loads(row["params"])["login_binding"] == B.app_login_tag(nonce))
        link = location(callback(state))
        code = parse_qs(urlparse(link).query)["code"][0]
        check("not in the deep link", nonce not in link)
        check("the code inherits the HMAC",
              json.loads(seen["store"].rows[code]["params"])["login_binding"] == B.app_login_tag(nonce)
              and nonce not in seen["store"].rows[code]["params"])
        _redeem_refused(seen, code, VERIFIER, "wrong_login_nonce", "z" * 43)
        check("not in a log line", not any(nonce in x for x in seen["logs"]), seen["logs"])


def test_a_nonce_without_its_verifier_or_a_verifier_without_its_nonce():
    with world() as seen:
        code, nonce = _code(seen, with_nonce=True)
        check("the right nonce, a wrong verifier: refused",
              _redeem_refused(seen, code, "x" * 43, "wrong_verifier", nonce))
        code, nonce = _code(seen, with_nonce=True)
        check("the right verifier, a made-up nonce: refused",
              _redeem_refused(seen, code, VERIFIER, "wrong_login_nonce", "n" * 43))
        code, nonce = _code(seen, with_nonce=True)
        check("a non-ASCII nonce: refused", _redeem_refused(seen, code, VERIFIER, "wrong_login_nonce", "é" * 10))
        code, nonce = _code(seen, with_nonce=True)
        check("the waitlist binding's nonce can't stand in",
              _redeem_refused(seen, code, VERIFIER, "wrong_login_nonce", B.new_waitlist()[0]))
        check("no token minted", not seen["tokens"])
        code, nonce = _code(seen, with_nonce=True)
        check("both right: a token", redeem(code, nonce=nonce)["access_token"] == "BEARER-TOKEN")


def test_an_empty_nonce_is_held_to_it():
    saved = A.LEGACY_NONCELESS_REDEEM_UNTIL
    try:
        with world() as seen:
            _legacy_window(True)
            code = _code(seen)
            check("\"\" is a nonce, and a wrong one, not a legacy build",
                  _redeem_refused(seen, code, VERIFIER, "wrong_login_nonce", ""), seen["logs"])
            check("no token minted", not seen["tokens"])
    finally:
        A.LEGACY_NONCELESS_REDEEM_UNTIL = saved


def test_the_window_can_be_closed_early_but_not_extended():
    saved = os.environ.pop("MOBILE_NONCELESS_REDEEM_UNTIL", None)
    try:
        check("unset: the coded date", A._legacy_nonceless_until() == A.LEGACY_NONCELESS_REDEEM_UNTIL)
        os.environ["MOBILE_NONCELESS_REDEEM_UNTIL"] = "2026-10-12"
        check("an earlier date closes it then",
              A._legacy_nonceless_until() == datetime(2026, 10, 12, tzinfo=timezone.utc))
        os.environ["MOBILE_NONCELESS_REDEEM_UNTIL"] = "2027-01-01"
        check("a later one doesn't extend it", A._legacy_nonceless_until() == A.LEGACY_NONCELESS_REDEEM_UNTIL)
        os.environ["MOBILE_NONCELESS_REDEEM_UNTIL"] = "soon"
        check("an unreadable one closes it", A._legacy_nonceless_until() < datetime.now(timezone.utc))
        with world() as seen:
            code = _code(seen)
            check("and a nonceless redeem is then told to update",
                  _redeem_refused(seen, code, VERIFIER, "missing_login_nonce", None, error="app_update_required"))
    finally:
        os.environ.pop("MOBILE_NONCELESS_REDEEM_UNTIL", None)
        if saved is not None:
            os.environ["MOBILE_NONCELESS_REDEEM_UNTIL"] = saved


def test_a_build_without_a_nonce_has_a_window_then_is_told_to_update():
    saved = A.LEGACY_NONCELESS_REDEEM_UNTIL
    try:
        with world() as seen:
            check("the window is closed", saved <= datetime(2026, 10, 14, tzinfo=timezone.utc) < datetime.now(timezone.utc))
            _legacy_window(True)
            code = _code(seen)
            out = redeem(code, nonce=None)
            check("inside the window: build 202610102146 still signs in", out["access_token"] == "BEARER-TOKEN")
            check("and is logged as a legacy redemption",
                  any("without a login nonce (legacy build)" in x for x in seen["logs"]), seen["logs"])
            check("it still needs the verifier", _redeem_refused(seen, _code(seen), None, "missing_verifier"))
            _legacy_window(False)
            code = _code(seen)
            check("after it: refused, and told to update",
                  _redeem_refused(seen, code, VERIFIER, "missing_login_nonce", None, error="app_update_required"),
                  seen["logs"])
            check("one token, from inside the window", len(seen["tokens"]) == 1)
    finally:
        A.LEGACY_NONCELESS_REDEEM_UNTIL = saved


# ─── the waitlist page restarts the app's sign-in (HUD-106) ───────────

def resume_start(cookies, challenge=CHALLENGE):
    return A.mobile_login_start(A.LoginStart(code_challenge=challenge, app_resume=True), Req(cookies))


def _refused_app_sign_in(seen, challenge=CHALLENGE):
    """An app sign-in Google's account isn't let in for: (nonce, the
    waitlist redirect, the resume cookie)."""
    A.auth_config.is_email_allowed = lambda e: False
    state, nonce = mobile_start(challenge)
    r = callback(state)
    A.auth_config.is_email_allowed = lambda e: True
    c = cookie_of(r)
    return nonce, r, ({B.app_resume_cookie(): c[B.app_resume_cookie()].value}
                      if B.app_resume_cookie() in c else {})


def _resume_refused(seen, cookies, reason, challenge=CHALLENGE):
    try:
        resume_start(cookies, challenge)
        return False
    except HTTPException as e:
        return (e.status_code == 400 and e.detail == {"error": "sign_in_expired"}
                and any(f"reason={reason}" in x for x in seen["logs"]))


def test_the_waitlist_page_restart_stays_bound_to_the_app():
    with world() as seen:
        nonce, r, jar = _refused_app_sign_in(seen)
        c = cookie_of(r)
        name = B.app_resume_cookie()
        check("a refused app sign-in leaves a resume cookie", name in c, list(c.keys()))
        if name not in c:
            return
        w = c[name]
        check("HttpOnly, Secure, SameSite=Lax", bool(w["httponly"]) and bool(w["secure"])
              and w["samesite"].lower() == "lax", dict(w))
        check("__Host- prefixed, Path=/", name == "__Host-hh_app_signin" and w["path"] == "/")
        check("as long as the waitlist token", w["max-age"] == str(A.token_manager.WAITLIST_TOKEN_MINUTES * 60))
        check("the handle is not in the page's address", w.value not in location(r))
        check("nor the nonce", nonce not in location(r) and nonce not in w.value)
        handle = jar[name]
        check("the table keeps the handle's HMAC, not the handle",
              handle not in seen["store"].rows and B.app_resume_key(handle) in seen["store"].rows)
        out = resume_start(jar)
        check("the restart is given no nonce of its own", "login_nonce" not in out, out)
        check("the page can restart again while the handle lives (another account, then a code)",
              bool(resume_start(jar).get("url")))
        state = state_of(out["url"])
        check("it carries the first sign-in's binding forward",
              json.loads(seen["store"].rows[state]["params"]).get("login_binding") == B.app_login_tag(nonce))
        link = callback(state, jar)
        check("the success link clears the resume cookie",
              cookie_of(link).get(name) is not None and cookie_of(link)[name]["max-age"] == "0")
        code = code_of(link)
        check("the app redeems it with the nonce it already held",
              redeem(code, nonce=nonce)["access_token"] == "BEARER-TOKEN")
        check("and the handle is spent with it", B.app_resume_key(handle) not in seen["store"].rows
              and _resume_refused(seen, jar, "unknown_resume"))


def test_a_resume_is_refused_without_its_cookie_or_for_another_challenge():
    with world() as seen:
        _, _, jar = _refused_app_sign_in(seen)
        check("no cookie: refused", _resume_refused(seen, {}, "missing_resume"))
        check("a made-up handle: refused", _resume_refused(seen, {B.app_resume_cookie(): "nope"}, "unknown_resume"))
        other = B.challenge_for("v" * 43)
        check("the handle for another challenge: refused", _resume_refused(seen, jar, "foreign_challenge", other))
        handle = jar[B.app_resume_cookie()]
        seen["store"].rows[B.app_resume_key(handle)]["expires_at"] = datetime.now(timezone.utc) - timedelta(seconds=1)
        check("an expired handle: refused", _resume_refused(seen, jar, "expired"))
        check("no state written for any of them", len(seen["store"].by_flow("mobile")) == 0)
        seen["exchanged"].clear()
        for k in (handle, B.app_resume_key(handle)):
            seen["exchanged"].clear()
            check("a handle (or its key) isn't a sign-in state", refused(callback(k), seen, "unknown_state"))
            check("nor a code", _redeem_refused(seen, k, VERIFIER, "unknown_code"))
        check("logged by reason, never by handle", not any(handle in x for x in seen["logs"]))


def test_an_old_builds_fallback_chain_still_signs_in_inside_the_window():
    """Build 202610102146 may start through GET /mobile/login (no nonce), be
    refused, restart from the (new, web-served) waitlist page and redeem
    without a nonce. A build that sends a nonce gets nothing from that chain."""
    saved = A.LEGACY_NONCELESS_REDEEM_UNTIL
    try:
        with world() as seen:
            _legacy_window(True)
            A.auth_config.is_email_allowed = lambda e: False
            r = callback(state_of(location(
                A.mobile_login(request=Req(), invite=None, intent=None, code_challenge=CHALLENGE))))
            A.auth_config.is_email_allowed = lambda e: True
            jar = {B.app_resume_cookie(): cookie_of(r)[B.app_resume_cookie()].value}
            code = code_of(callback(state_of(resume_start(jar)["url"]), jar))
            check("the old build redeems it without a nonce", redeem(code, nonce=None)["access_token"] == "BEARER-TOKEN")
            _, current_nonce = mobile_start()
            A.auth_config.is_email_allowed = lambda e: False
            r = callback(state_of(location(
                A.mobile_login(request=Req(), invite=None, intent=None, code_challenge=CHALLENGE))))
            A.auth_config.is_email_allowed = lambda e: True
            jar = {B.app_resume_cookie(): cookie_of(r)[B.app_resume_cookie()].value}
            code = code_of(callback(state_of(resume_start(jar)["url"]), jar))
            check("a build that sends a nonce: refused",
                  _redeem_refused(seen, code, VERIFIER, "wrong_login_nonce", current_nonce))
            check("one token, the old build's", len(seen["tokens"]) == 1)
    finally:
        A.LEGACY_NONCELESS_REDEEM_UNTIL = saved


def test_an_attackers_resume_carries_only_the_attackers_nonce():
    """A, knowing B's challenge, gets a refused sign-in of A's own under it
    and restarts from A's waitlist page: the code is bound to A's nonce."""
    with world() as seen:
        _, victim_nonce = mobile_start()
        _, _, attacker_jar = _refused_app_sign_in(seen)
        code = code_of(callback(state_of(resume_start(attacker_jar)["url"])))
        check("B's app, with B's nonce: refused",
              _redeem_refused(seen, code, VERIFIER, "wrong_login_nonce", victim_nonce), seen["logs"])
        check("no token minted", not seen["tokens"])


# ─── the waitlist token's browser (HUD-105) ───────────────────────────

def test_a_refused_web_sign_in_binds_the_waitlist_token_to_the_browser():
    with world(email_allowed=False) as seen:
        minted = []
        A.token_manager.create_waitlist_token = lambda email, name="", binding="": (
            minted.append(binding) or "WL")
        state, nonce, _ = web_start_post()
        r = callback(state, {B.login_cookie(): nonce})
        check("to the waitlist", location(r).startswith(f"{FRONT}/waitlist#token=WL"), location(r))
        c = cookie_of(r)
        name = B.waitlist_cookie()
        check("a binding cookie is set on the way", name in c, list(c.keys()))
        if name in c:
            w = c[name]
            check("HttpOnly, Secure, SameSite=Lax", bool(w["httponly"]) and bool(w["secure"])
                  and w["samesite"].lower() == "lax", dict(w))
            check("__Host- prefixed, Path=/", name == "__Host-hh_waitlist_binding" and w["path"] == "/")
            check("lives as long as the token", w["max-age"] == str(A.token_manager.WAITLIST_TOKEN_MINUTES * 60))
            check("the token carries the HMAC of the cookie's nonce, not the nonce",
                  minted == [B.waitlist_tag(w.value)] and w.value not in location(r))
        check("the login binding is cleared", c.get(B.login_cookie()) is not None
              and c[B.login_cookie()]["max-age"] == "0")


def test_the_waitlist_binding_helpers():
    nonce, tag = B.new_waitlist()
    ok = Req({B.waitlist_cookie(): nonce})
    check("the right cookie: no refusal", B.waitlist_refusal(ok, tag) is None)
    check("no cookie", B.waitlist_refusal(Req(), tag) == "missing_binding")
    check("another browser's cookie", B.waitlist_refusal(Req({B.waitlist_cookie(): B.new_waitlist()[0]}), tag)
          == "foreign_binding")
    check("no tag in the token", B.waitlist_refusal(ok, None) == "unbound_token"
          and B.waitlist_refusal(ok, "") == "unbound_token")
    check("the login binding's state can't stand in for it", B.login_state(nonce) != tag)


# ─── the retired token route (HUD-105) ────────────────────────────────

def test_the_legacy_mobile_token_route_mints_nothing():
    with world() as seen:
        try:
            A.mobile_token()
            check("refused", False)
        except HTTPException as e:
            check("410 app_update_required", e.status_code == 410
                  and e.detail == {"error": "app_update_required"}, (e.status_code, e.detail))
        check("no token", not seen["tokens"])
        check("logged by reason", any("reason=legacy_token_route" in x for x in seen["logs"]), seen["logs"])


# ─── logs ─────────────────────────────────────────────────────────────

def test_refusals_log_the_reason_and_nothing_else():
    with world() as seen:
        state, nonce, _ = web_start_post()
        callback(state, {B.login_cookie(): "x" + nonce})
        code = _code(seen)
        _redeem_refused(seen, code, "y" * 43, "wrong_verifier")
        refusals = [x for x in seen["logs"] if "refused" in x]
        check("two refusals logged", len(refusals) == 2, refusals)
        check("no state, nonce, code or verifier in them",
              not any(s in x for x in refusals for s in (state, nonce, code, "y" * 43)), refusals)


SIGN_IN_FILES = ("backend/routers/auth.py", "backend/routers/waitlist.py", "backend/routers/invites.py",
                 "backend/auth/dependencies.py", "backend/auth/token_manager.py", "backend/auth/config.py",
                 "backend/auth/google_oauth.py", "backend/utils/oauth_binding.py")


def address_log_calls(src: str, name: str = "<src>") -> list[str]:
    """Every logger.<level>(...) call with an argument, f-string part
    included, that names an address: `email`, `x.email`, `login_email`. A
    raw exception (`e`) is flagged too: its message can carry one."""
    import ast
    bad = []
    for node in ast.walk(ast.parse(src)):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id in ("logger", "log", "logging", "_log", "_logger")):
            continue
        if node.func.attr == "exception" or any(k.arg == "exc_info" for k in node.keywords):
            # A traceback prints the exception's text, which can carry one.
            bad.append(f"{name}:{node.lineno}")
            continue
        for arg in list(node.args[1:]) + [k.value for k in node.keywords if k.arg != "exc_info"] + \
                ([node.args[0]] if node.args and isinstance(node.args[0], ast.JoinedStr) else []):
            for sub in ast.walk(arg):
                ident = (sub.id if isinstance(sub, ast.Name) else
                         sub.attr if isinstance(sub, ast.Attribute) else "")
                if "email" in ident.lower() or (isinstance(arg, ast.Name) and arg.id == "e"):
                    bad.append(f"{name}:{node.lineno}")
                    break
    return sorted(set(bad))


def test_no_address_in_a_sign_in_log_line():
    """HUD-105: oauth_authorize logged the address of the account that opened
    someone else's resume link, and the sign-in path logged addresses in
    five more places. Log lines here name a user id or a reason, never an
    address."""
    check("the scan sees a positional address",
          address_log_calls('logger.info("x %s", user.email)') == ["<src>:1"])
    check("and an f-string one", address_log_calls('logger.info(f"x {email}")') == ["<src>:1"])
    check("and a raw exception", address_log_calls('logger.error("x %s", e)') == ["<src>:1"])
    check("not a user id", not address_log_calls('logger.info("x | user_id=%s", user.user_id)'))
    check("any logger name", address_log_calls('logging.info("x %s", email)') == ["<src>:1"]
          and address_log_calls('log.warning("x %s", u.email)') == ["<src>:1"])
    check("a traceback", address_log_calls('logger.exception("x")') == ["<src>:1"]
          and address_log_calls('logger.error("x", exc_info=True)') == ["<src>:1"])
    bad = []
    for rel in SIGN_IN_FILES:
        bad += address_log_calls(open(os.path.join(ROOT, rel), encoding="utf-8").read(), rel)
    check("no sign-in log line passes an address", not bad, bad)
    src = open(os.path.join(ROOT, "backend", "routers", "auth.py"), encoding="utf-8").read()
    check("the resume refusal names the user id",
          "resume opened by a different account | user_id=%s" in src)


def test_the_helpers():
    check("RFC 7636 appendix B", B.challenge_for(VERIFIER) == CHALLENGE)
    check("verifier matches", B.verifier_matches(VERIFIER, CHALLENGE))
    check("a short verifier doesn't", not B.verifier_matches("abc", B.challenge_for("abc")))
    check("a non-ASCII one doesn't", not B.verifier_matches("é" * 43, CHALLENGE))
    check("a challenge of the wrong length isn't one", not B.challenge_ok(CHALLENGE + "A"))
    check("nor of the wrong alphabet", not B.challenge_ok("+" * 43))
    check("nor a non-string", not B.challenge_ok(None) and not B.challenge_ok(["x"]))


def test_the_app_side():
    # No frontend test runner here; the invariants are pinned on the source.
    fe = os.path.join(ROOT, "frontend", "src")

    def read(*p):
        return open(os.path.join(fe, *p), encoding="utf-8").read()
    mobile, auth, wl, pkce = (read("lib", "mobileAuth.ts"), read("contexts", "AuthContext.tsx"),
                              read("pages", "Waitlist.tsx"), read("lib", "pkce.ts"))
    check("a fresh verifier per sign-in, kept in the closure",
          "const verifier = newVerifier()" in mobile and "challengeFor(verifier)" in mobile)
    check("the code is redeemed with it", "/api/auth/mobile/redeem" in mobile
          and "code_verifier: verifier" in mobile)
    check("a token in the link is not accepted", "params.get('token')" not in mobile)
    check("the verifier is never stored", "Preferences.set({ key: TOKEN_KEY" in mobile
          and mobile.count("Preferences.set") == 1)
    check("random bytes from the platform", "crypto.getRandomValues" in pkce)
    check("a refused sign-in says so", "error instanceof SignInRefused" in auth
          and "/login?error=invalid_state" in auth)
    check("the waitlist sheet passes the app's challenge on",
          "hash.get('cc')" in wl and "arrival.codeChallenge" in wl and "code_challenge: codeChallenge" in auth)
    # HUD-105: a stray fulldna://auth link doesn't end the sign-in under way.
    check("a link is matched to the sign-in by its challenge before anything else",
          "linkForSignIn(url, challenge)" in mobile and "params.get('cc') === challenge" in mobile
          and mobile.index("linkForSignIn(url, challenge)") < mobile.index("settle()\n      try"))
    check("a link for another sign-in is ignored, not refused", "if (!params) return" in mobile)
    check("a new sign-in retires the one before it", "pendingSignIn?.cancel()" in mobile)
    check("a refused token on the invite screen sends them back through Google, not 'invalid code'",
          "err.detail === 'token_expired'" in wl
          and "if (resume) { setCodeError(RESUME_EXPIRED); return }" in wl)
    check("the waitlist sheet's way back carries the challenge",
          "fulldna://auth?waitlisted=1${arrival.codeChallenge ? `&cc=${arrival.codeChallenge}`" in wl)
    # HUD-106: the login nonce comes from the app's own /start, and only there.
    check("the nonce is taken from the /start response",
          "login_nonce: nonce } = await res.json()" in mobile and "if (!url || !nonce) throw" in mobile)
    check("and shown at redeem beside the verifier",
          "code_verifier: verifier, login_nonce: nonce" in mobile and "redeem(code, verifier, nonce)" in mobile)
    check("never read from a link", "params.get('login_nonce')" not in mobile
          and "params.get('nonce')" not in mobile and "searchParams.get('n" not in mobile)
    check("never stored", "Preferences.set" not in mobile.split("startNativeLogin", 1)[1].split("logoutNative")[0])
    check("no fallback to the redirect that issues no nonce", "/api/auth/mobile/login?" not in mobile)
    check("the waitlist sheet restarts with app_resume, cookies included",
          "app_resume: true" in auth and "credentials: 'include'" in auth)
    check("and doesn't fall back to the unbound redirect", "q.set('code_challenge'" not in auth
          and auth.index("if (app) return false") < auth.index("const q = new URLSearchParams()"))
    check("a failed restart offers a link back to the app, tapped, not scripted",
          "if (!ok) setAppRestartFailed(true)" in wl and "fulldna://auth?error=sign_in_expired" in wl
          and "window.location.href = `fulldna://" not in auth)


def _unverified_at_google():
    """The real get_user_info, over a Google that says the address is unverified."""
    class Reply:
        def raise_for_status(self):
            pass

        def json(self):
            return {"email": "attacker@example.com", "name": "A", "picture": "", "id": "sub-1", "verified_email": False}

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, headers=None):
            return Reply()
    return Client


def _authorize_start():
    r = A.oauth_authorize(request=Req(), response_type="code", client_id="c1", redirect_uri="https://claude.ai/cb",
                          state="client-state", scope=None, code_challenge=None, code_challenge_method=None,
                          resumed=None, onboarded=None, expect=None, user=None)
    return state_of(location(r)), {B.login_cookie(): cookie_of(r)[B.login_cookie()].value}


def _web_start():
    state, nonce, _ = web_start_post()
    return state, {B.login_cookie(): nonce}


def test_address_google_says_is_unverified_is_refused():
    """HUD-468, through the real callback and the real get_user_info."""
    client = {"client_id": "c1", "name": "Claude", "redirect_uris": json.dumps(["https://claude.ai/cb"])}
    flows = [("web", _web_start, f"{FRONT}/login?error=auth_failed"),
             ("authorize", _authorize_start, "https://claude.ai/cb?error=auth_failed&state=client-state")]
    old_client, old_lookup = G.httpx.AsyncClient, A.token_manager.get_oauth_client_by_id
    real_userinfo = G.GoogleOAuth.get_user_info.__get__(A.google_oauth)
    G.httpx.AsyncClient = _unverified_at_google()
    A.token_manager.get_oauth_client_by_id = lambda cid: client if cid == "c1" else None
    try:
        for name, start, want in flows:
            with world() as seen:
                A.google_oauth.get_user_info = real_userinfo
                reached = []
                resolve = A.resolve_person
                A.record_identity = lambda *a, **k: reached.append("record_identity")
                A.resolve_person = lambda *a, **k: (reached.append("resolve_person"), resolve(*a, **k))[1]
                A.auth_config.is_email_allowed = lambda e: reached.append("is_email_allowed") or True
                state, cookies = start()
                r = callback(state, cookies)
                check(f"{name}: lands on the failure page", location(r) == want, location(r))
                check(f"{name}: sets no cookie", not list(cookie_of(r).keys()), list(cookie_of(r).keys()))
                check(f"{name}: mints nothing", not seen["sessions"] and not seen["tokens"]
                      and not seen["store"].by_flow("mobile_code"), seen)
                check(f"{name}: stops before any account step", not reached, reached)
                check(f"{name}: logs the type, not the address",
                      any("type=ValueError" in line for line in seen["logs"])
                      and not any("attacker@" in line for line in seen["logs"]), seen["logs"])
    finally:
        G.httpx.AsyncClient, A.token_manager.get_oauth_client_by_id = old_client, old_lookup


def _run():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            try:
                fn()
            except Exception as e:  # noqa: BLE001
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
