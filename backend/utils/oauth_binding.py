"""Tie a third-party OAuth callback to the browser that started the flow.

The Oura and Withings callbacks take the person from `state` alone, and
`state` travels in a URL. So A could start a connect, copy the provider's
authorize link, and send it to B: B approves, and B's tokens land under A's
account, which then syncs B's sleep, heart rate and weight (tenancy audit,
Oct 2026). The callback can't require the session — it is a redirect from the
provider — but it can require a cookie set by our own /connect in the same
browser. A link opened anywhere else arrives without it.
"""

import hmac

from fastapi import Request
from fastapi.responses import Response

MAX_AGE = 600  # the state itself expires in 10 minutes


def _secure() -> bool:
    from ..auth.config import auth_config
    return bool(auth_config.cookie_secure)


def _name(base: str) -> str:
    """`__Host-` in production: the browser then refuses the cookie from any
    other host, so a sibling subdomain can't plant a binding of its own
    choosing with a parent Domain attribute (HUD-103 security review). The prefix
    requires Secure and Path=/, so plain HTTP development keeps the bare name."""
    return f"__Host-{base}" if _secure() else base


def _path(narrow: str) -> str:
    return "/" if _secure() else narrow


def _cookie(service: str) -> str:
    return _name(f"hh_{service}_oauth_state")


def bind(response: Response, service: str, state: str) -> Response:
    response.set_cookie(
        _cookie(service), state, max_age=MAX_AGE, httponly=True,
        secure=_secure(), samesite="lax",
        path=_path(f"/api/{service}/auth/callback"),
    )
    return response


def matches(request: Request, service: str, state: str) -> bool:
    held = request.cookies.get(_cookie(service)) or ""
    return bool(state) and hmac.compare_digest(held, state)


def clear(response: Response, service: str) -> Response:
    response.delete_cookie(_cookie(service), path=_path(f"/api/{service}/auth/callback"),
                           secure=_secure(), httponly=True, samesite="lax")
    return response


# ─── Google sign-in (HUD-103) ─────────────────────────────────────────
#
# The same hole on our own sign-in: the Google callback took the person from
# `state` alone, so A could start a sign-in for A's account, stop before the
# callback, and hand that link to B. B's browser came back signed in as A,
# and whatever B then uploaded or logged landed in A's account (login CSRF).
#
# Here the cookie holds a random nonce and `state` is an HMAC of it, so the
# state in the URL says nothing about the cookie that pairs with it. Every
# web start sets the cookie (POST /login/start, GET /login, and
# /oauth/authorize on its way to Google); the callback needs the cookie, the
# state row, and the match, and the row is spent on first use.

import base64
import hashlib
import secrets

LOGIN_PATH = "/api/auth/callback"


def login_cookie() -> str:
    return _name("hh_login_binding")


def _login_key() -> bytes:
    from ..auth.config import auth_config
    return hashlib.sha256(b"hh-login-binding\x00" + auth_config.jwt_secret_key.encode()).digest()


def login_state(nonce: str) -> str:
    """The `state` that pairs with this nonce."""
    mac = hmac.new(_login_key(), nonce.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).rstrip(b"=").decode()


def new_login() -> tuple[str, str]:
    """(nonce for the cookie, state for Google)."""
    nonce = secrets.token_urlsafe(32)
    return nonce, login_state(nonce)


def bind_login(response: Response, nonce: str) -> Response:
    response.set_cookie(
        login_cookie(), nonce, max_age=MAX_AGE, httponly=True,
        secure=_secure(), samesite="lax", path=_path(LOGIN_PATH),
    )
    return response


def login_refusal(request: Request, state: str) -> str | None:
    """None if this browser started the sign-in `state` names, else why not:
    'missing_binding' (no cookie) or 'foreign_binding' (a cookie for a
    different sign-in)."""
    nonce = request.cookies.get(login_cookie()) or ""
    if not nonce:
        return "missing_binding"
    if not state or not hmac.compare_digest(login_state(nonce), state):
        return "foreign_binding"
    return None


def clear_login(response: Response) -> Response:
    response.delete_cookie(login_cookie(), path=_path(LOGIN_PATH),
                           secure=_secure(), httponly=True, samesite="lax")
    return response


# ─── The iOS app's sign-in (HUD-103) ──────────────────────────────────
#
# The system browser and the app share no cookies, so the app proves it
# started the sign-in the way PKCE does (RFC 7636): it keeps a random
# verifier, sends only its SHA-256 at /mobile/login/start, and the callback
# hands back a one-time code instead of a token. The code buys a token only
# with the verifier, which never left the app.

def challenge_ok(challenge: object) -> bool:
    """An S256 challenge: 43 base64url characters (32 bytes, unpadded)."""
    if not isinstance(challenge, str) or len(challenge) != 43 or not challenge.isascii():
        return False
    return all(c.isalnum() or c in "-_" for c in challenge)


def challenge_for(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii", "strict")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def verifier_matches(verifier: object, challenge: object) -> bool:
    """RFC 7636: a verifier is 43–128 unreserved characters."""
    if not isinstance(verifier, str) or not 43 <= len(verifier) <= 128 or not verifier.isascii():
        return False
    if not all(c.isalnum() or c in "-._~" for c in verifier):
        return False
    if not challenge_ok(challenge):
        return False
    return hmac.compare_digest(challenge_for(verifier), challenge)


# ─── The app's login nonce (HUD-106) ──────────────────────────────────
#
# PKCE alone binds a code to a challenge, and the server takes any challenge
# it is sent. So whoever learns a person's *pending* challenge can start a
# sign-in of their own under it, finish it with their own Google account and
# send the person the fulldna://auth link: it carries the right challenge,
# the person's app redeems it with the right verifier, and the app is signed
# into the other account.
#
# So /mobile/login/start also issues a nonce, returned only in its response
# to the app that called it. The state keeps an HMAC of it, the code inherits
# that, and /mobile/redeem needs the nonce beside the verifier. Someone else's
# start under the same challenge gets a different nonce, which never reaches
# this app: the app takes its nonce only from its own /start response, never
# from a link. Under its own key, so no other binding's value can stand in.

# /api/auth, not the start route alone: the callback must see it too, to
# spend the row on a successful sign-in. Production uses Path=/ anyway.
APP_LOGIN_RESUME_PATH = "/api/auth"


def _app_login_key() -> bytes:
    from ..auth.config import auth_config
    return hashlib.sha256(b"hh-app-login-nonce\x00" + auth_config.jwt_secret_key.encode()).digest()


def app_login_tag(nonce: str) -> str:
    """What the server keeps for this nonce."""
    mac = hmac.new(_app_login_key(), nonce.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).rstrip(b"=").decode()


def new_app_login() -> tuple[str, str]:
    """(nonce for the app, tag for the state)."""
    nonce = secrets.token_urlsafe(32)
    return nonce, app_login_tag(nonce)


def app_login_matches(nonce: object, tag: object) -> bool:
    if not isinstance(nonce, str) or not nonce or len(nonce) > 128 or not nonce.isascii():
        return False
    if not isinstance(tag, str) or not tag:
        return False
    return hmac.compare_digest(app_login_tag(nonce), tag)


# A sign-in from the app that Google's account isn't let in for lands on the
# waitlist page in the system browser, which can start the sign-in again
# (an invite code, another Google account). That page is not the app and
# never sees the app's nonce, so the callback leaves the browser a handle on
# the original sign-in's binding in an HttpOnly cookie, and the page's
# restart carries that binding forward instead of being issued a new nonce.
# Only the browser that came back from Google holds the cookie, and the
# binding it carries is the one that sign-in already had: an attacker's
# handle carries the attacker's nonce, nobody else's.

def app_resume_key(handle: str) -> str:
    """The row key for a resume handle. The cookie holds the handle and the
    table only its HMAC, so reading the table doesn't give anyone a handle
    to restart someone else's sign-in with."""
    mac = hmac.new(_app_login_key(), b"resume\x00" + handle.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).rstrip(b"=").decode()


def app_resume_cookie() -> str:
    return _name("hh_app_signin")


def bind_app_resume(response: Response, handle: str, max_age: int) -> Response:
    response.set_cookie(
        app_resume_cookie(), handle, max_age=max_age, httponly=True,
        secure=_secure(), samesite="lax", path=_path(APP_LOGIN_RESUME_PATH),
    )
    return response


def clear_app_resume(response: Response) -> Response:
    response.delete_cookie(app_resume_cookie(), path=_path(APP_LOGIN_RESUME_PATH),
                           secure=_secure(), httponly=True, samesite="lax")
    return response


# ─── The waitlist token (HUD-105) ─────────────────────────────────────
#
# A sign-in Google turns away lands on /waitlist#token=…, and that token
# names the Google-verified address: it reads the address back, joins the
# waitlist as it, and redeems an invite for it. In a link it could be handed
# to anyone, who could then join or spend an invite as that address. So the
# callback that mints it also sets a cookie holding a nonce, the token
# carries an HMAC of the nonce (never the nonce), and every route that reads
# the token needs the pair. Only the browser that came back from Google has
# the cookie. Under a different key from the login binding, so neither pair
# can stand in for the other.

WAITLIST_PATH = "/api"


def waitlist_cookie() -> str:
    return _name("hh_waitlist_binding")


def _waitlist_key() -> bytes:
    from ..auth.config import auth_config
    return hashlib.sha256(b"hh-waitlist-binding\x00" + auth_config.jwt_secret_key.encode()).digest()


def waitlist_tag(nonce: str) -> str:
    """The value the token carries for this nonce."""
    mac = hmac.new(_waitlist_key(), nonce.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).rstrip(b"=").decode()


def new_waitlist() -> tuple[str, str]:
    """(nonce for the cookie, tag for the token)."""
    nonce = secrets.token_urlsafe(32)
    return nonce, waitlist_tag(nonce)


def bind_waitlist(response: Response, nonce: str, max_age: int) -> Response:
    response.set_cookie(
        waitlist_cookie(), nonce, max_age=max_age, httponly=True,
        secure=_secure(), samesite="lax", path=_path(WAITLIST_PATH),
    )
    return response


def waitlist_refusal(request: Request, tag: object) -> str | None:
    """None if this browser is the one the waitlist token was minted for,
    else 'unbound_token' (a token from before HUD-105), 'missing_binding' (no
    cookie: opened anywhere else) or 'foreign_binding'."""
    if not isinstance(tag, str) or not tag:
        return "unbound_token"
    nonce = request.cookies.get(waitlist_cookie()) or ""
    if not nonce:
        return "missing_binding"
    if not hmac.compare_digest(waitlist_tag(nonce), tag):
        return "foreign_binding"
    return None


def clear_waitlist(response: Response) -> Response:
    response.delete_cookie(waitlist_cookie(), path=_path(WAITLIST_PATH),
                           secure=_secure(), httponly=True, samesite="lax")
    return response
