"""Authentication router for Google OAuth."""

import base64
import binascii
import hmac
import re
import logging
from html import escape as html_escape
from urllib.parse import quote, unquote_plus
from typing import Optional
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Response, Request, Depends, Form
from fastapi.responses import RedirectResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from ..auth.config import auth_config
from ..auth.google_oauth import google_oauth, GoogleUser
from ..auth.token_manager import token_manager
from fastapi.security import HTTPAuthorizationCredentials
from ..auth.dependencies import bearer_scheme
from ..services import db_context
from ..auth.dependencies import (get_current_user, record_identity,
                                resolve_person, require_auth, User)
from ..utils import oauth_binding

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["authentication"])


# OAuth 2.0 Token Endpoint (for Claude Custom Connector)

class OAuthTokenResponse(BaseModel):
    """OAuth 2.0 token response."""
    access_token: str
    token_type: str = "Bearer"
    expires_in: int
    scope: str
    refresh_token: Optional[str] = None


class OAuthErrorResponse(BaseModel):
    """OAuth 2.0 error response."""
    error: str
    error_description: Optional[str] = None


def redirect_uri_ok(uri: Optional[str]) -> bool:
    """HTTPS anywhere, or plain HTTP to this machine (RFC 8252 loopback, how
    CLI clients like Codex receive the code). Parsed, not prefix-matched:
    `http://localhost.example.com` starts with `http://localhost`."""
    from urllib.parse import urlsplit
    try:
        u = urlsplit(uri or "")
    except ValueError:
        return False
    if not u.hostname:
        return False
    # The URI is pasted into the consent page's CSP: nothing that could end
    # a source expression, and a port that parses.
    if re.search(r"[\s;,'\"<>\\\x00-\x1f]", uri or ""):
        return False
    try:
        u.port
    except ValueError:
        return False
    if u.scheme == "https":
        return True
    return u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1", "::1")


def _is_loopback(uri: str) -> bool:
    from urllib.parse import urlsplit
    try:
        u = urlsplit(uri or "")
    except ValueError:
        return False
    return u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1", "::1")


def redirect_uri_registered(uri: str, registered: list) -> bool:
    """Exact match against the registered URIs; a loopback URI also matches
    one registered on a different port (RFC 8252 §7.3: a native app takes
    whatever port is free that day)."""
    from urllib.parse import urlsplit
    if uri in registered:
        return True
    if not _is_loopback(uri):
        return False
    u = urlsplit(uri)
    for r in registered:
        if _is_loopback(r):
            ru = urlsplit(r)
            if (ru.hostname, ru.path, ru.query) == (u.hostname, u.path, u.query):
                return True
    return False


def _form_action_source(redirect_uri: str) -> str:
    """CSP source for where the consent form's redirect lands. Browsers apply
    form-action to the redirect after a POST, so a bare 'self' blocks the
    hop back to the client without any error (HUD-298)."""
    from urllib.parse import urlsplit
    if not redirect_uri_ok(redirect_uri):
        return ""   # nothing extra: the form can only go to this site
    u = urlsplit(redirect_uri)
    host = f"[{u.hostname}]" if ":" in (u.hostname or "") else u.hostname
    if _is_loopback(redirect_uri):
        return f"http://{host}:*"
    return f"{u.scheme}://{host}" + (f":{u.port}" if u.port else "")


CONSENT_MINUTES = 10


def _consent_token(user_id, params: dict) -> str:
    """Binds the consent form to this person and this authorization request,
    so a POST can't be forged from another site or replayed for another
    request. Carried in the form, not a cookie."""
    from datetime import datetime, timedelta, timezone
    from jose import jwt as _jwt
    return _jwt.encode({"t": "oauth_consent", "uid": str(user_id), "p": params,
                        "exp": datetime.now(timezone.utc) + timedelta(minutes=CONSENT_MINUTES)},
                       token_manager.secret_key, algorithm=token_manager.algorithm)


def _consent_params(consent: Optional[str], user) -> Optional[dict]:
    from jose import jwt as _jwt, JWTError
    try:
        claim = _jwt.decode(consent or "", token_manager.secret_key, algorithms=[token_manager.algorithm])
    except JWTError:
        return None
    if claim.get("t") != "oauth_consent" or str(claim.get("uid")) != str(user.user_id):
        return None
    return claim.get("p") or None


def _consent_error(message: str, status: int = 400) -> HTMLResponse:
    """A page, never a silent no-op or raw JSON, when Approve can't finish."""
    return HTMLResponse(status_code=status, content=f"""<!doctype html><html><head><title>Authorization failed</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>body{{font-family:ui-monospace,Menlo,monospace;background:#0a0a0a;color:#fff;display:flex;
align-items:center;justify-content:center;min-height:100vh;margin:0}}
.card{{background:#000;border:1px solid #262626;border-radius:16px;padding:32px;max-width:420px}}
h1{{font-size:12px;text-transform:uppercase;letter-spacing:.18em;margin:0 0 16px}}
p{{font-size:14px;line-height:1.75;color:#a3a3a3}}</style></head><body>
<div class="card"><h1>Authorization failed</h1><p>{html_escape(message)}</p>
<p>Go back to the app you were connecting and start again.</p></div></body></html>""",
                        headers={"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
                                                            "form-action 'none'; base-uri 'none'; frame-ancestors 'none'",
                                 "Cache-Control": "no-store"})


def _client_error_redirect_ok(oauth_params: Optional[dict]) -> bool:
    """Whether a sign-in error may go back to the stored redirect URI: only
    one the client registered (see oauth_authorize)."""
    if not (oauth_params and oauth_params.get("redirect_uri")):
        return False
    try:
        client = token_manager.get_oauth_client_by_id(oauth_params.get("client_id") or "") or {}
    except Exception:
        return False
    return bool(client.get("redirect_uris"))


def _destination_line(redirect_uri: str) -> str:
    """The consent screen's line naming where the code goes, for a client
    whose link chooses its own destination. In punycode, so a lookalike
    (a Cyrillic "а" in a familiar name) shows as the different host it is."""
    from urllib.parse import urlsplit
    host = urlsplit(redirect_uri).hostname or redirect_uri
    try:
        host = host.encode("idna").decode("ascii")
    except (UnicodeError, ValueError):
        pass
    if host in ("localhost", "127.0.0.1", "::1"):
        return (f"<p>Approving sends you to an app on this computer (<strong>{html_escape(host)}</strong>). "
                f"If you didn't just start this, choose Deny.</p>")
    return (f"<p>Approving sends you to <strong>{html_escape(host)}</strong>. "
            f"If that isn't the app you're connecting, choose Deny.</p>")


@router.get("/oauth/authorize")
def oauth_authorize(
    request: Request,
    response_type: str,
    client_id: str,
    redirect_uri: str,
    state: Optional[str] = None,
    scope: Optional[str] = None,
    code_challenge: Optional[str] = None,
    code_challenge_method: Optional[str] = None,
    resumed: Optional[str] = None,
    onboarded: Optional[str] = None,  # ignored: links from before HUD-294 still carry it
    expect: Optional[str] = None,
    user: Optional[User] = Depends(get_current_user),
):
    """
    OAuth 2.0 Authorization Endpoint.

    If user is logged in, generates authorization code and redirects back to client.
    If not logged in, redirects to Google OAuth with return info stored.
    """
    # The client and its redirect URI are checked before anything is sent
    # to that URI: an unknown client or a bad response_type used to bounce the
    # browser to whatever redirect_uri the link named (an open redirect).
    client_info = token_manager.get_oauth_client_by_id(client_id)
    if not client_info:
        raise HTTPException(
            status_code=400,
            detail={"error": "invalid_client", "error_description": "Unknown client"},
        )

    # Clients registered with redirect URIs are held to them exactly.
    # Mandatory once strangers can self-register: an attacker's client must
    # not be able to point the code at an arbitrary URI, and an approved
    # client must not have its code redirected elsewhere. (Hand-registered
    # clients predate the column and have none stored.)
    if client_info.get("redirect_uris"):
        import json as _json
        allowed = _json.loads(client_info["redirect_uris"])
        if not redirect_uri_registered(redirect_uri, allowed):
            raise HTTPException(
                status_code=400,
                detail={"error": "invalid_request",
                        "error_description": "redirect_uri not registered for this client"},
            )
    elif not redirect_uri_ok(redirect_uri):
        # A hand-registered client names its redirect per request, so the
        # same rule registration applies: HTTPS, or loopback for a CLI.
        raise HTTPException(
            status_code=400,
            detail={"error": "invalid_request",
                    "error_description": "redirect_uri must be https or loopback"},
        )

    # Errors go back to the client only at a URI it registered. A Settings
    # client's link names its own, so an error there is a page of ours, not
    # a redirect to wherever the link said (RFC 6749 §4.1.2.1; HUD-56).
    if not client_info.get("redirect_uris") and (
            response_type != "code"
            or (code_challenge_method and code_challenge_method not in ("S256", "plain"))):
        raise HTTPException(status_code=400, detail={"error": "invalid_request",
                                                     "error_description": "unsupported request"})
    if response_type != "code":
        return RedirectResponse(
            url=f"{redirect_uri}?error=unsupported_response_type&state={quote(state or '')}"
        )
    # PKCE: only methods the exchange actually verifies. A challenge with no
    # method is "plain" (RFC 7636 §4.3).
    if code_challenge and not code_challenge_method:
        code_challenge_method = "plain"
    if code_challenge_method and code_challenge_method not in ("S256", "plain"):
        return RedirectResponse(
            url=f"{redirect_uri}?error=invalid_request&state={quote(state or '')}"
        )

    # If user is already logged in, generate auth code and redirect
    if user:
        # Dynamically-registered clients need one explicit consent before
        # they ever receive a code — without this, any page that can
        # navigate a logged-in browser could register a client and silently
        # collect an authorization for it.
        # Consent is per person: someone else having approved this client
        # says nothing about whether THIS person did.
        # A resumed front-door authorization names who it's for (_expect_token).
        #
        # A hand-registered client (Settings → MCP) has no registered
        # redirect URIs, so the link names where the code goes. It used to
        # skip this screen for its owner, which meant anyone who learned the
        # client id could send the owner a link that silently delivered a
        # code to a host of their choosing. The code is useless without the
        # client secret, but the hop is an open redirect carrying a grant,
        # and "the secret is the only thing between them" is one leak from
        # nothing (HUD-56). So such a client always asks, every time, and the
        # screen names the host the code will go to: a stored consent can't
        # cover a destination the next link is free to change.
        if not _expect_ok(expect, user):
            # By user id: an address in a log line is personal data kept
            # wherever the logs go (HUD-105).
            logger.warning("oauth/authorize: resume opened by a different account | user_id=%s",
                           user.user_id)
            return _expect_refused()
        unbound_redirect = not client_info.get("redirect_uris")
        if unbound_redirect or not token_manager.has_consent(user.user_id, client_id):
            consent = _consent_token(user.user_id, {k: v for k, v in {
                "response_type": response_type, "client_id": client_id,
                "redirect_uri": redirect_uri, "state": state or "",
                "scope": scope or "", "code_challenge": code_challenge or "",
                "code_challenge_method": code_challenge_method or "",
                "expect": expect or "",
            }.items() if v})
            html = f"""<!doctype html><html><head><title>Authorize access</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>body{{font-family:ui-monospace,Menlo,monospace;background:#0a0a0a;color:#fff;
display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0}}
.card{{background:#000;border:1px solid #262626;border-radius:16px;padding:32px;max-width:420px}}
h1{{font-size:12px;text-transform:uppercase;letter-spacing:.18em;margin:0 0 16px}}
p{{font-size:14px;line-height:1.75;color:#a3a3a3}}strong{{color:#fff}}
.row{{display:flex;gap:12px;margin-top:24px}}
button{{flex:1;padding:10px 16px;border-radius:9999px;font-size:11px;text-transform:uppercase;
letter-spacing:.14em;cursor:pointer;font-family:inherit}}
.approve{{background:#fff;color:#000;border:none}}
.deny{{background:none;color:#a3a3a3;border:1px solid #262626}}</style></head><body>
<div class="card"><h1>Authorize access</h1>
<p><strong>{html_escape(client_info['name'] or 'An application')}</strong> is asking for access to
your Autome health data via MCP. Only approve this if you just initiated it
yourself (for example, <code>codex mcp login</code>).</p>{_destination_line(redirect_uri) if unbound_redirect else ""}
<div class="row">
<form method="post" action="/api/auth/oauth/authorize/deny">
<input type="hidden" name="consent" value="{consent}">
<button class="deny" type="submit">Deny</button></form>
<form method="post" action="/api/auth/oauth/authorize/approve">
<input type="hidden" name="consent" value="{consent}">
<button class="approve" type="submit">Approve</button></form>
</div></div></body></html>"""
            logger.info("oauth/consent: shown | user_id=%s client_id=%s", user.user_id, client_id)
            # No script on this page, and the form may go to this site and to
            # the one place the code is going, nothing else.
            return HTMLResponse(content=html, headers={
                "Content-Security-Policy": ("default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; "
                                            f"frame-ancestors 'none'; form-action 'self' {_form_action_source(redirect_uri)}"),
                "Cache-Control": "no-store"})

        # Generate authorization code
        code = token_manager.create_authorization_code(
            client_id=client_id,
            user_id=user.user_id,
            redirect_uri=redirect_uri,
            scope=scope,
            code_challenge=code_challenge,
            code_challenge_method=code_challenge_method,
        )

        # Redirect back to client with code
        redirect_url = f"{redirect_uri}?code={code}"
        if state:
            redirect_url += f"&state={quote(state)}"
        return RedirectResponse(url=redirect_url)

    # User not logged in - store OAuth params and redirect to Google login
    # We'll store the OAuth request params in a temporary state
    import json
    # Bound to this browser like any web sign-in (HUD-103): the callback
    # resumes into a session, so it is a login CSRF target too.
    login_nonce, oauth_state = oauth_binding.new_login()
    oauth_params = json.dumps({
        "response_type": response_type,
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": scope,
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": code_challenge_method,
        "expect": expect,
    })

    # Store in oauth_states table with the params
    from ..database import get_db_context, purge_expired_oauth_states
    from datetime import datetime, timedelta, timezone
    with db_context.auth_bound(key=("oauth_states", oauth_state), source="minted"), get_db_context() as conn:
        expires = datetime.now(timezone.utc) + timedelta(minutes=10)
        purge_expired_oauth_states(conn)
        conn.execute(
            "INSERT INTO oauth_states (state, expires_at, flow, params) "
            "VALUES (?, ?, 'authorize', ?)",
            (oauth_state, expires, oauth_params)
        )
        conn.commit()

    if resumed:
        # We just came back from Google with a session cookie set, and it did
        # not arrive. Sending the browser round again would loop forever.
        logger.warning("oauth/authorize: resumed request arrived with no session")
        raise HTTPException(
            status_code=400,
            detail={"error": "access_denied",
                    "error_description": "Sign-in did not establish a session. "
                                         "Check third-party cookie settings and retry."},
        )

    # Redirect to Google OAuth with our state
    auth_url = google_oauth.get_authorization_url(oauth_state)
    return oauth_binding.bind_login(RedirectResponse(url=auth_url), login_nonce)


# ─── MCP as a front door (HUD-23) ─────────────────────────────────────
#
# A person who finds Autome in an AI connector directory arrives here,
# through OAuth, before they have an account. Instead of `access_denied`, the
# authorization they started is kept for 15 minutes under a nonce and they go
# to the waitlist page, which offers an invite code. Redeeming one (with the
# waitlist token, so for the address Google verified) hands back a resume link
# that re-enters /oauth/authorize with the original parameters — through
# sign-in and the consent screen, the only path to a code.

# As long as the waitlist token the page redeems it with (HUD-105), so the
# "connect your AI" screen never outlives the token it needs.
RESUME_MINUTES = 15
EXPECT_MINUTES = 15


def _expect_token(email: str) -> str:
    """A short-lived signed claim naming who a resumed authorization is for.
    Carried through /oauth/authorize, Google sign-in and the consent screen,
    so the code can only go to the person the pending request was kept for —
    not to whoever opened the resume link (security review, Oct 10)."""
    from datetime import datetime, timedelta, timezone
    from jose import jwt as _jwt
    return _jwt.encode({"t": "resume_expect", "email": (email or "").strip().lower(),
                        "exp": datetime.now(timezone.utc) + timedelta(minutes=EXPECT_MINUTES)},
                       token_manager.secret_key, algorithm=token_manager.algorithm)


def _expect_ok(expect: Optional[str], user: Optional[User]) -> bool:
    """True when there's no expectation, or the signed-in person meets it."""
    if not expect:
        return True
    if not user:
        return False
    from jose import jwt as _jwt, JWTError
    try:
        claim = _jwt.decode(expect, token_manager.secret_key, algorithms=[token_manager.algorithm])
    except JWTError:
        return False
    if claim.get("t") != "resume_expect":
        return False
    mine = {(user.email or "").lower(), (getattr(user, "login_email", "") or "").lower()}
    return claim.get("email") in mine


def _expect_refused() -> RedirectResponse:
    return RedirectResponse(url=f"{auth_config.frontend_url}/waitlist?resume_expired=1", status_code=303)
_RESUME_KEYS = ("response_type", "client_id", "redirect_uri", "state", "scope",
                "code_challenge", "code_challenge_method")


def _store_pending_authorization(params: dict, email: str) -> str:
    import json as _json
    import secrets as _sec
    from datetime import timedelta
    from ..database import get_db_context as _ctx, purge_expired_oauth_states
    nonce = _sec.token_urlsafe(24)
    body = {k: params.get(k) for k in _RESUME_KEYS if params.get(k)}
    body["email"] = email.strip().lower()
    with db_context.auth_bound(key=("oauth_states", nonce), source="minted"), _ctx() as conn:
        purge_expired_oauth_states(conn)
        conn.execute(
            "INSERT INTO oauth_states (state, expires_at, flow, params) VALUES (?, ?, 'oauth_resume', ?)",
            (nonce, datetime.now(timezone.utc) + timedelta(minutes=RESUME_MINUTES), _json.dumps(body)))
        conn.commit()
    return nonce


def _pending_authorization(nonce: Optional[str]) -> Optional[dict]:
    import json as _json
    from ..database import get_db_context as _ctx
    if not nonce or len(nonce) > 128:
        return None
    with db_context.auth_bound(key=("oauth_states", nonce), source="presented"), _ctx() as conn:
        row = conn.execute(
            "SELECT params FROM oauth_states WHERE state = ? AND flow = 'oauth_resume' AND expires_at > ?",
            (nonce, datetime.now(timezone.utc))).fetchone()
    if not row or not row["params"]:
        return None
    try:
        return _json.loads(row["params"])
    except (ValueError, TypeError):
        return None


def resume_url_for(nonce: Optional[str], email: str) -> Optional[str]:
    """The resume link for `nonce`, only for the address it was kept for."""
    pending = _pending_authorization(nonce)
    if not pending or pending.get("email") != (email or "").strip().lower():
        return None
    return f"/api/auth/oauth/resume?nonce={quote(nonce)}"


@router.get("/oauth/resume")
def oauth_resume(nonce: str):
    """Re-enter the authorization a directory user started before they had
    access. Only once that address can sign in (invite redeemed or approved);
    otherwise back to the waitlist. The nonce is single-use, and what it opens
    is /oauth/authorize — Google sign-in and the consent screen still decide.
    Straight back to the authorization: there is no first-run detour any more
    (HUD-294), so a person's first dashboard visit finds Connect your AI done."""
    pending = _pending_authorization(nonce)
    if not pending:
        return RedirectResponse(url=f"{auth_config.frontend_url}/waitlist?resume_expired=1", status_code=303)
    if not auth_config.is_email_allowed(pending.get("email") or ""):
        return RedirectResponse(url=f"{auth_config.frontend_url}/waitlist", status_code=303)
    from urllib.parse import urlencode
    from ..database import get_db_context as _ctx
    with db_context.auth_bound(key=("oauth_states", nonce), source="presented"), _ctx() as conn:
        conn.execute("DELETE FROM oauth_states WHERE state = ? AND flow = 'oauth_resume'", (nonce,))
        conn.commit()
    params = {k: pending[k] for k in _RESUME_KEYS if pending.get(k)}
    # Bound to the person the request was kept for, whoever opens this link.
    params["expect"] = _expect_token(pending.get("email") or "")
    return RedirectResponse(url=f"/api/auth/oauth/authorize?{urlencode({k: v for k, v in params.items() if v})}",
                            status_code=303)


def _consent_request(consent: Optional[str], user, outcome: str):
    """(params, client_info) for a consent POST, or an error page."""
    import json as _json
    if not user:
        logger.info("oauth/consent: %s error | reason=not_signed_in", outcome)
        return _consent_error("You're not signed in. Sign in and try again.", 401)
    p = _consent_params(consent, user)
    if not p:
        logger.info("oauth/consent: %s error | user_id=%s reason=bad_or_expired_request", outcome, user.user_id)
        return _consent_error("This request expired or didn't match your account.")
    client_info = token_manager.get_oauth_client_by_id(p.get("client_id") or "")
    if not client_info:
        logger.info("oauth/consent: %s error | user_id=%s reason=unknown_client", outcome, user.user_id)
        return _consent_error("Unknown application.")
    uri = p.get("redirect_uri") or ""
    if client_info.get("redirect_uris"):
        ok = redirect_uri_registered(uri, _json.loads(client_info["redirect_uris"]))
    else:
        ok = redirect_uri_ok(uri)
    if not ok:
        logger.info("oauth/consent: %s error | user_id=%s client_id=%s reason=redirect_uri_rejected",
                    outcome, user.user_id, p.get("client_id"))
        return _consent_error("That application's return address isn't allowed.")
    return p, client_info


@router.post("/oauth/authorize/approve")
def oauth_authorize_approve(
    consent: Optional[str] = Form(None),
    user: Optional[User] = Depends(get_current_user),
):
    """Consent screen approval: record consent, then complete the code flow.
    A plain form POST answered with a 303 to the client, or a page saying
    what went wrong (HUD-298)."""
    got = _consent_request(consent, user, "approve")
    if isinstance(got, HTMLResponse):
        return got
    p, _client = got
    if not _expect_ok(p.get("expect"), user):
        logger.info("oauth/consent: approve error | user_id=%s client_id=%s reason=wrong_account",
                    user.user_id, p["client_id"])
        return _expect_refused()
    challenge, method = p.get("code_challenge"), p.get("code_challenge_method")
    if challenge and not method:
        method = "plain"
    if method and method not in ("S256", "plain"):
        logger.info("oauth/consent: approve error | user_id=%s client_id=%s reason=bad_pkce_method",
                    user.user_id, p["client_id"])
        return _consent_error("Unsupported code challenge method.")

    token_manager.approve_oauth_client(p["client_id"], user.user_id)
    code = token_manager.create_authorization_code(
        client_id=p["client_id"],
        user_id=user.user_id,
        redirect_uri=p["redirect_uri"],
        scope=p.get("scope"),
        code_challenge=challenge or None,
        code_challenge_method=method or None,
    )
    redirect_url = f"{p['redirect_uri']}{'&' if '?' in p['redirect_uri'] else '?'}code={code}"
    if p.get("state"):
        redirect_url += f"&state={quote(p['state'])}"
    logger.info("oauth/consent: approved | user_id=%s client_id=%s", user.user_id, p["client_id"])
    # 303: turn the form POST into a GET at the client's callback.
    return RedirectResponse(url=redirect_url, status_code=303)


@router.post("/oauth/authorize/deny")
def oauth_authorize_deny(
    consent: Optional[str] = Form(None),
    user: Optional[User] = Depends(get_current_user),
):
    got = _consent_request(consent, user, "deny")
    if isinstance(got, HTMLResponse):
        return got
    p, _client = got
    url = f"{p['redirect_uri']}{'&' if '?' in p['redirect_uri'] else '?'}error=access_denied"
    if p.get("state"):
        url += f"&state={quote(p['state'])}"
    logger.info("oauth/consent: denied | user_id=%s client_id=%s", user.user_id, p["client_id"])
    return RedirectResponse(url=url, status_code=303)


class ClientRegistrationRequest(BaseModel):
    """RFC 7591 dynamic client registration request (subset)."""
    redirect_uris: list[str]
    client_name: Optional[str] = None
    token_endpoint_auth_method: Optional[str] = "none"
    grant_types: Optional[list[str]] = None
    response_types: Optional[list[str]] = None
    scope: Optional[str] = None
    # RFC 7591 display metadata. Echoed back; the name is what the consent
    # screen and the front door show ("Claude is asking to connect…").
    logo_uri: Optional[str] = None
    client_uri: Optional[str] = None


@router.post("/oauth/register", status_code=201)
def oauth_register(body: ClientRegistrationRequest, request: Request):
    """RFC 7591 Dynamic Client Registration — how Codex (and any other
    spec-following MCP client) creates its OAuth client at connect time.
    Open by design; the consent screen at authorize time is the gate that
    keeps a self-registered client from ever seeing data."""
    if not body.redirect_uris:
        return JSONResponse(status_code=400, content={
            "error": "invalid_client_metadata",
            "error_description": "redirect_uris is required"})
    for uri in body.redirect_uris:
        # Loopback redirects (RFC 8252) are how CLI clients like Codex
        # receive the code; anything else must be HTTPS.
        if not redirect_uri_ok(uri):
            return JSONResponse(status_code=400, content={
                "error": "invalid_redirect_uri",
                "error_description": f"redirect_uri must be https or loopback: {uri}"})

    reg = token_manager.register_dynamic_client(
        name=(body.client_name or "Dynamically registered client")[:100],
        redirect_uris=body.redirect_uris,
        token_endpoint_auth_method=body.token_endpoint_auth_method or "none",
    )
    resp = {
        "client_id": reg["client_id"],
        "client_id_issued_at": reg["client_id_issued_at"],
        "redirect_uris": body.redirect_uris,
        "token_endpoint_auth_method": reg["token_endpoint_auth_method"],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "client_name": body.client_name,
    }
    for k in ("logo_uri", "client_uri"):
        v = getattr(body, k)
        if v and v.startswith("https://") and len(v) <= 500:
            resp[k] = v
    if reg["client_secret"]:
        resp["client_secret"] = reg["client_secret"]
        resp["client_secret_expires_at"] = 0
    return JSONResponse(status_code=201, content=resp)


def _extract_oauth_client_credentials(
    request: Request,
    form_client_id: Optional[str],
    form_client_secret: Optional[str],
) -> tuple[str, Optional[str]]:
    """Extract client_id / client_secret from form body or HTTP Basic Auth
    (RFC 6749 §2.3.1). Refuses duplicate credentials across both channels."""
    auth_headers = request.headers.getlist("authorization")
    if len(auth_headers) > 1:
        raise HTTPException(
            status_code=400,
            detail={"error": "invalid_request", "error_description": "Multiple Authorization headers are not allowed"},
        )
    auth_header = (auth_headers[0] if auth_headers else "").strip()
    auth_lower = auth_header.lower()
    basic_id: Optional[str] = None
    basic_secret: Optional[str] = None
    has_basic = auth_lower == "basic" or auth_lower.startswith("basic ")
    if has_basic:
        raw_b64 = auth_header[5:].strip()
        if not raw_b64:
            raise HTTPException(
                status_code=400,
                detail={"error": "invalid_client", "error_description": "Malformed Basic authorization header"},
            )
        try:
            decoded = base64.b64decode(raw_b64, validate=True).decode("utf-8")
        except (binascii.Error, ValueError, UnicodeDecodeError):
            raise HTTPException(
                status_code=400,
                detail={"error": "invalid_client", "error_description": "Malformed Basic authorization header"},
            )
        if ":" not in decoded:
            raise HTTPException(
                status_code=400,
                detail={"error": "invalid_client", "error_description": "Malformed Basic authorization header"},
            )
        raw_id, raw_secret = decoded.split(":", 1)
        basic_id = unquote_plus(raw_id)
        secret_val = unquote_plus(raw_secret)
        basic_secret = secret_val if secret_val else None

    if has_basic and (form_client_id is not None or form_client_secret is not None):
        raise HTTPException(
            status_code=400,
            detail={
                "error": "invalid_request",
                "error_description": "Client credentials must not be sent in both Authorization header and form body",
            },
        )

    client_id = basic_id if has_basic else form_client_id
    client_secret = basic_secret if has_basic else (form_client_secret or None)
    if not client_id:
        raise HTTPException(
            status_code=400,
            detail={"error": "invalid_request", "error_description": "client_id is required"},
        )
    return client_id, client_secret


@router.post("/oauth/token", response_model=OAuthTokenResponse)
async def oauth_token(
    request: Request,
    grant_type: str = Form(...),
    client_id: Optional[str] = Form(None),
    # Optional: public clients (PKCE, auth method 'none') present no secret.
    client_secret: Optional[str] = Form(None),
    code: Optional[str] = Form(None),
    redirect_uri: Optional[str] = Form(None),
    code_verifier: Optional[str] = Form(None),
    refresh_token: Optional[str] = Form(None),
    scope: Optional[str] = Form(None),
):
    """
    OAuth 2.0 Token Endpoint.

    Supports authorization_code, refresh_token, and client_credentials grants.
    Accepts client credentials via form body or HTTP Basic Auth (RFC 6749 §2.3.1).
    """
    client_id, client_secret = _extract_oauth_client_credentials(
        request, client_id, client_secret
    )
    if grant_type == "authorization_code":
        # Authorization Code flow
        if not code or not redirect_uri:
            raise HTTPException(
                status_code=400,
                detail={"error": "invalid_request", "error_description": "code and redirect_uri are required"}
            )

        # Exchange code for tokens
        result = token_manager.exchange_authorization_code(
            code=code,
            client_id=client_id,
            client_secret=client_secret,
            redirect_uri=redirect_uri,
            code_verifier=code_verifier,
        )

        if not result:
            raise HTTPException(
                status_code=400,
                detail={"error": "invalid_grant", "error_description": "Invalid or expired authorization code"}
            )

        # Create access token + refresh token
        access_token, expires_in = token_manager.create_access_token_for_client(
            client_id=client_id,
            user_email=result["user_email"],
            scope=result["scope"],
        )
        refresh = token_manager.create_oauth_refresh_token(
            client_id=client_id,
            user_id=result["user_id"],
            scope=result["scope"],
        )

        return OAuthTokenResponse(
            access_token=access_token,
            token_type="Bearer",
            expires_in=expires_in,
            scope=result["scope"],
            refresh_token=refresh,
        )

    elif grant_type == "refresh_token":
        if not refresh_token:
            raise HTTPException(
                status_code=400,
                detail={"error": "invalid_request", "error_description": "refresh_token is required"}
            )

        from starlette.concurrency import run_in_threadpool
        result = await run_in_threadpool(
            token_manager.exchange_refresh_token,
            refresh_token=refresh_token,
            client_id=client_id,
            client_secret=client_secret,
        )

        if not result:
            raise HTTPException(
                status_code=400,
                detail={"error": "invalid_grant", "error_description": "Invalid, expired, or reused refresh token"}
            )

        access_token, expires_in = token_manager.create_access_token_for_client(
            client_id=client_id,
            user_email=result["user_email"],
            scope=result["scope"],
        )

        return OAuthTokenResponse(
            access_token=access_token,
            token_type="Bearer",
            expires_in=expires_in,
            scope=result["scope"],
            refresh_token=result["refresh_token"],
        )

    elif grant_type == "client_credentials":
        # Client Credentials flow — confidential clients only.
        if not client_secret:
            raise HTTPException(
                status_code=400,
                detail={"error": "invalid_client",
                        "error_description": "client_credentials requires a client secret"}
            )
        client_info = token_manager.validate_oauth_client(client_id, client_secret)
        if not client_info:
            raise HTTPException(
                status_code=401,
                detail={"error": "invalid_client", "error_description": "Invalid client credentials"}
            )
        # Only a client a person created for themselves. A self-registered
        # client is bound to whoever approved it first, so this grant made
        # one click on Approve into tokens for that person's data forever,
        # with no code or redirect involved (tenancy audit, Oct 2026).
        registered = token_manager.get_oauth_client_by_id(client_id) or {}
        if registered.get("redirect_uris") or client_id.startswith("hh_dcr_") \
                or not registered.get("user_id"):
            raise HTTPException(
                status_code=400,
                detail={"error": "unauthorized_client",
                        "error_description": "client_credentials is not available for this client"}
            )

        # Create access token
        access_token, expires_in = token_manager.create_access_token_for_client(
            client_id=client_id,
            user_email=client_info["user_email"],
            scope=client_info["scope"],
        )

        return OAuthTokenResponse(
            access_token=access_token,
            token_type="Bearer",
            expires_in=expires_in,
            scope=client_info["scope"],
        )

    else:
        raise HTTPException(
            status_code=400,
            detail={"error": "unsupported_grant_type", "error_description": "Supported grant types: authorization_code, refresh_token, client_credentials"}
        )


class AuthStatusResponse(BaseModel):
    """Response for auth status check."""
    authenticated: bool
    user: Optional[dict] = None


class UserResponse(BaseModel):
    """Response with user info."""
    email: str
    name: str
    picture: str


class MCPTokenResponse(BaseModel):
    """Response with MCP token."""
    access_token: str
    token_type: str = "Bearer"
    expires_in: int  # seconds
    token_id: str


class MCPTokenListResponse(BaseModel):
    """Response with list of MCP tokens."""
    tokens: list[dict]


class ErrorResponse(BaseModel):
    """Error response with redirect URL."""
    error: str
    redirect_url: str


def _web_login_url(invite: Optional[str], intent: Optional[str]) -> tuple[str, str]:
    """Store a sign-in state and return (Google's authorization URL, the
    nonce for this browser's binding cookie). The caller sets the cookie
    with `oauth_binding.bind_login`; `state` is an HMAC of the nonce, and
    the callback refuses a state this browser wasn't given (HUD-103).

    intent=waitlist ("Join the waitlist", HUD-54) is the same Google sign-in:
    an admitted account just signs in; anyone else lands on /waitlist with a
    token for the address Google verified, which becomes their waitlist row
    and, once approved, their login. It only changes the account chooser.

    An invite code (HUD-18) rides in the stored state, so the callback can
    redeem it for the address Google verifies — never for a typed one."""
    if not auth_config.google_client_id:
        raise HTTPException(
            status_code=500,
            detail="Google OAuth not configured. Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET."
        )
    import json as _json
    from ..services.invites import normalize as _norm_invite
    code = _norm_invite(invite)
    nonce, state = oauth_binding.new_login()
    google_oauth.store_state(state, _json.dumps({"invite": code}) if code else None)
    # Joining the waitlist always offers the account chooser, so "Use a
    # different Google account" really can.
    return google_oauth.get_authorization_url(state, choose_account=(intent == "waitlist")), nonce


class AppUpdateRequired(Exception):
    """A sign-in from an app build that predates HUD-103: no code challenge."""


def _mobile_login_url(invite: Optional[str], intent: Optional[str],
                      entry: Optional[str] = None,
                      code_challenge: Optional[str] = None,
                      login_binding: Optional[str] = None) -> str:
    """The iOS app's sign-in: the same Google client and redirect URI, with
    the state tagged `mobile` so the callback hands back a one-time code
    through fulldna:// instead of setting a cookie. `intent=waitlist` is
    kept too: a refused sign-in from the app's "Join the waitlist" lands on
    the survey as a choice, not as a turned-away sign-in (HUD-56).

    `code_challenge` is required (HUD-103): the SHA-256 of a verifier only
    the app holds, which it must show to turn the code into a token. Builds
    that don't send one are refused rather than given a grace window — the
    attacker is the one who starts the sign-in, so any path that skips the
    proof is the path they would take.

    `login_binding` is the HMAC of the login nonce the app was given with
    this URL (HUD-106); the code minted at the callback inherits it, and
    /mobile/redeem needs the nonce. `GET /mobile/login` passes none, so its
    codes redeem only for a build that sends no nonce, inside the window."""
    if not oauth_binding.challenge_ok(code_challenge):
        raise AppUpdateRequired()
    if not auth_config.google_client_id:
        raise HTTPException(
            status_code=500,
            detail="Google OAuth not configured. Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET.",
        )
    import json
    from datetime import timedelta
    from ..database import get_db_context, purge_expired_oauth_states
    from ..services.invites import normalize as normalize_invite

    state = google_oauth.generate_state()
    with db_context.auth_bound(key=("oauth_states", state), source="minted"), get_db_context() as conn:
        expires = datetime.now(timezone.utc) + timedelta(minutes=10)
        purge_expired_oauth_states(conn)
        conn.execute(
            "INSERT INTO oauth_states (state, expires_at, flow, params) "
            "VALUES (?, ?, 'mobile', ?)",
            (state, expires, json.dumps({k: v for k, v in {
                "platform": "mobile",
                "invite": normalize_invite(invite),
                "intent": "waitlist" if intent == "waitlist" else None,
                # Which button: the landing page's or the waitlist page's.
                "entry": entry if intent == "waitlist" and entry in ("landing", "waitlist") else None,
                "code_challenge": code_challenge,
                "login_binding": login_binding,
            }.items() if v})),
        )
        conn.commit()
    return google_oauth.get_authorization_url(state, choose_account=(intent == "waitlist"))


class LoginStart(BaseModel):
    """What a sign-in carries, in a body rather than the address (HUD-56):
    a query string lands in the access log, Cloudflare's logs and the
    browser's history, and an invite code is a credential until it's spent."""
    invite: Optional[str] = Field(None, max_length=64)
    intent: Optional[str] = Field(None, max_length=20)
    # The iOS app's "Join the waitlist" button: 'landing' or 'waitlist'.
    entry: Optional[str] = Field(None, max_length=20)
    # The iOS app's PKCE challenge: base64url SHA-256 of its verifier (HUD-103).
    code_challenge: Optional[str] = Field(None, max_length=64)
    # The app's waitlist page in the system browser, starting the app's
    # sign-in again: carry the first sign-in's login binding forward from
    # the cookie its callback left, instead of issuing a nonce (HUD-106).
    app_resume: Optional[bool] = None


@router.post("/login/start")
def login_start(body: LoginStart, response: Response):
    """Begin the web sign-in. Returns Google's URL for the page to navigate
    to, and binds the sign-in to this browser with a cookie (HUD-103). The
    page's own form posts here; `GET /login` stays for links and app builds
    that predate it."""
    url, nonce = _web_login_url(body.invite, body.intent)
    oauth_binding.bind_login(response, nonce)
    return {"url": url}


@router.post("/mobile/login/start")
def mobile_login_start(body: LoginStart, request: Request):
    """Begin the iOS app's sign-in; the app opens the returned URL in the
    system browser. `GET /mobile/login` stays for links that predate it.

    The answer carries `login_nonce` (HUD-106): the app keeps it with its
    PKCE verifier and shows both at /mobile/redeem. It is in this response
    and nowhere else — not in Google's URL, the state, the deep link or a
    log — so a sign-in someone else starts under the same challenge has a
    nonce this app never sees.

    `app_resume` is the app's waitlist page starting the sign-in again from
    the system browser: no new nonce (the page isn't the app, and a nonce it
    was given would never reach the app); the binding comes from the cookie
    the refused sign-in's callback left in this browser."""
    if not oauth_binding.challenge_ok(body.code_challenge):
        logger.warning("Mobile sign-in refused | reason=no_code_challenge")
        raise HTTPException(status_code=400, detail={"error": "app_update_required"})
    if body.app_resume:
        binding, refusal = _app_resume_binding(request, body.code_challenge)
        if refusal:
            logger.warning("Mobile sign-in resume refused | reason=%s", refusal)
            raise HTTPException(status_code=400, detail={"error": "sign_in_expired"})
        url = _mobile_login_url(body.invite, body.intent, body.entry, body.code_challenge,
                                login_binding=binding)
        return {"url": url}
    nonce, tag = oauth_binding.new_app_login()
    url = _mobile_login_url(body.invite, body.intent, body.entry, body.code_challenge,
                            login_binding=tag)
    return {"url": url, "login_nonce": nonce}


def _app_resume_binding(request: Request, challenge: str) -> tuple[Optional[str], Optional[str]]:
    """(the login binding to carry forward, None) or (None, why not). The
    handle may be used again until it expires: the page can restart more
    than once (another account, then an invite code), and each restart
    carries the same binding, so a second use gives nothing the first
    didn't. It is good only for the challenge it was left for."""
    import json
    from ..database import get_db_context
    handle = request.cookies.get(oauth_binding.app_resume_cookie()) or ""
    if not handle:
        return None, "missing_resume"
    with db_context.auth_bound(key=("oauth_states", oauth_binding.app_resume_key(handle)), source="presented"), get_db_context() as conn:
        row = conn.execute(
            "SELECT params, expires_at FROM oauth_states "
            "WHERE state = ? AND flow = 'mobile_resume'",
            (oauth_binding.app_resume_key(handle),)
        ).fetchone()
    if not row:
        return None, "unknown_resume"
    if _expired(row["expires_at"]):
        return None, "expired"
    try:
        params = json.loads(row["params"] or "{}")
    except (json.JSONDecodeError, TypeError):
        params = {}
    if not isinstance(params, dict):
        params = {}
    held = params.get("code_challenge")
    if not isinstance(held, str) or not hmac.compare_digest(held, challenge):
        return None, "foreign_challenge"
    binding = params.get("login_binding")
    return (binding if isinstance(binding, str) and binding else None), None


def _spend_app_resume(request: Request) -> None:
    handle = request.cookies.get(oauth_binding.app_resume_cookie()) or ""
    if not handle:
        return
    from ..database import get_db_context
    with db_context.auth_bound(key=("oauth_states", oauth_binding.app_resume_key(handle)), source="presented"), get_db_context() as conn:
        conn.execute("DELETE FROM oauth_states WHERE state = ? AND flow = 'mobile_resume'",
                     (oauth_binding.app_resume_key(handle),))
        conn.commit()


def _store_app_resume(challenge: str, binding: Optional[str]) -> str:
    """The handle on a refused app sign-in's binding, for its waitlist page."""
    import json
    import secrets
    from datetime import timedelta
    from ..database import get_db_context, purge_expired_oauth_states
    handle = secrets.token_urlsafe(32)
    with db_context.auth_bound(key=("oauth_states", oauth_binding.app_resume_key(handle)), source="minted"), get_db_context() as conn:
        purge_expired_oauth_states(conn)
        conn.execute(
            "INSERT INTO oauth_states (state, expires_at, flow, params) "
            "VALUES (?, ?, 'mobile_resume', ?)",
            (oauth_binding.app_resume_key(handle), datetime.now(timezone.utc) + timedelta(minutes=token_manager.WAITLIST_TOKEN_MINUTES),
             json.dumps({k: v for k, v in {"code_challenge": challenge,
                                            "login_binding": binding}.items() if v})),
        )
        conn.commit()
    return handle


@router.get("/login")
async def login(request: Request, invite: Optional[str] = None,
                intent: Optional[str] = None):
    """Initiate Google OAuth login flow by redirect. Kept for old links and
    cached pages; the app itself uses POST /login/start, so an invite code
    no longer travels in a URL."""
    from starlette.concurrency import run_in_threadpool
    logger.info(
        "Login initiated | host=%s scheme=%s x-forwarded-proto=%s x-forwarded-for=%s",
        request.headers.get("host"),
        request.url.scheme,
        request.headers.get("x-forwarded-proto"),
        request.headers.get("x-forwarded-for"),
    )
    auth_url, nonce = await run_in_threadpool(_web_login_url, invite, intent)
    logger.info("Login redirecting to Google OAuth | redirect_uri=%s", auth_config.google_redirect_uri)
    return oauth_binding.bind_login(RedirectResponse(url=auth_url), nonce)


@router.get("/mobile/login")
def mobile_login(request: Request, invite: Optional[str] = None,
                 intent: Optional[str] = None, code_challenge: Optional[str] = None):
    """Begin Google OAuth for the iOS (Capacitor) app by redirect. Builds
    from before HUD-56 open this directly; newer ones POST to
    /mobile/login/start, and builds up to 202610102146 fall back here if
    that fails (HUD-106 removed the fallback: this issues no login nonce,
    so its codes redeem only for a build that sends none, inside
    LEGACY_NONCELESS_REDEEM_UNTIL). A challenge is a hash, not a secret, so
    it may ride in the URL. Without one this is a build from before
    HUD-103, and it is shown the update page in the browser sheet it
    opened."""
    try:
        auth_url = _mobile_login_url(invite, intent, code_challenge=code_challenge)
    except AppUpdateRequired:
        logger.warning("Mobile sign-in refused | reason=no_code_challenge")
        return RedirectResponse(url=f"{auth_config.frontend_url}/login?error=app_update_required")
    logger.info("Mobile login redirecting to Google OAuth")
    return RedirectResponse(url=auth_url)


def _refuse_open_signup_callback(oauth_params: Optional[dict], *, unavailable: bool = False) -> RedirectResponse:
    """Refuse sign-in when OPEN_SIGNUPS is on (explicit revocation or unreadable
    access_grants) or when a reserved agent address tries Google OAuth."""
    err_code = "auth_failed" if unavailable else "unauthorized_email"
    if _client_error_redirect_ok(oauth_params):
        oauth_err = "temporarily_unavailable" if unavailable else "access_denied"
        return RedirectResponse(
            url=f"{oauth_params['redirect_uri']}?error={oauth_err}&state={quote(oauth_params.get('state') or '')}"
        )
    return oauth_binding.clear_login(RedirectResponse(
        url=f"{auth_config.frontend_url}/login?error={err_code}"
    ))


@router.get("/callback")
async def callback(
    request: Request,
    code: Optional[str] = None,
    state: Optional[str] = None,
    error: Optional[str] = None,
):
    """
    Handle Google OAuth callback.

    Sets session cookie and redirects to frontend, OR
    generates OAuth authorization code for Claude connector.
    """
    import json
    from starlette.concurrency import run_in_threadpool
    from ..database import get_db_context

    # Which sign-in this is, and whether this client started it (HUD-103).
    # Every state is checked and spent here, before Google's answer is read:
    #   * web ('google', 'authorize'): the binding cookie set at the start
    #     must be in this browser, and `state` must be the HMAC of it;
    #   * app ('mobile'): the state must carry a PKCE challenge. The proof
    #     comes at /mobile/redeem, where the code minted below is traded for
    #     a token only with the verifier.
    # Refusals are logged by reason and nothing else.
    def _consume_callback_state():
        row_, params_, refusal_ = None, {}, None
        if state:
            with db_context.auth_bound(key=("oauth_states", state), source="presented"), get_db_context() as conn:
                row_ = conn.execute(
                    "SELECT flow, params, expires_at FROM oauth_states "
                    "WHERE state = ? AND flow IN ('google', 'authorize', 'mobile')",
                    (state,)
                ).fetchone()
        if not state:
            refusal_ = "missing_state"
        elif not row_:
            refusal_ = "unknown_state"   # never issued, or already spent
        else:
            try:
                params_ = json.loads(row_["params"]) if row_["params"] else {}
            except (json.JSONDecodeError, TypeError):
                params_ = {}
            if not isinstance(params_, dict):
                params_ = {}
            if _expired(row_["expires_at"]):
                refusal_ = "expired"
            elif row_["flow"] in ("google", "authorize"):
                refusal_ = oauth_binding.login_refusal(request, state)
            elif not oauth_binding.challenge_ok(params_.get("code_challenge")):
                refusal_ = "no_code_challenge"   # issued before HUD-103
        if refusal_ is None:
            # Single use. Spent before the code exchange, so a replay of this
            # callback finds nothing however the first one ends.
            with db_context.auth_bound(key=("oauth_states", state), source="presented"), get_db_context() as conn:
                spent = conn.execute(
                    "DELETE FROM oauth_states WHERE state = ? AND flow = ? RETURNING state",
                    (state, row_["flow"])
                ).fetchone()
                conn.commit()
            if not spent:
                refusal_ = "unknown_state"
        return row_, params_, refusal_

    row, params, refusal = await run_in_threadpool(_consume_callback_state)
    if refusal:
        logger.warning("Sign-in callback refused | reason=%s", refusal)
        page = "app_update_required" if refusal == "no_code_challenge" else "invalid_state"
        return oauth_binding.clear_login(
            RedirectResponse(url=f"{auth_config.frontend_url}/login?error={page}"))

    # A Claude-connector authorization or an app sign-in carries its params
    # through; a plain web sign-in carries at most an invite code (HUD-18).
    oauth_params = params if row["flow"] in ("authorize", "mobile") else None
    invite_code = params.get("invite")

    logger.info(
        "OAuth callback | host=%s scheme=%s code=%s flow=%s error=%s x-forwarded-proto=%s",
        request.headers.get("host"),
        request.url.scheme,
        bool(code),
        row["flow"],
        error,
        request.headers.get("x-forwarded-proto"),
    )

    # Handle OAuth errors
    if error:
        logger.warning("OAuth callback error from Google: %s", error)
        if _client_error_redirect_ok(oauth_params):
            return RedirectResponse(
                url=f"{oauth_params['redirect_uri']}?error={quote(error)}&state={quote(oauth_params.get('state') or '')}"
            )
        return oauth_binding.clear_login(RedirectResponse(
            url=f"{auth_config.frontend_url}/login?error={quote(error)}"
        ))

    if not code:
        logger.warning("OAuth callback missing code")
        if _client_error_redirect_ok(oauth_params):
            return RedirectResponse(
                url=f"{oauth_params['redirect_uri']}?error=missing_params&state={quote(oauth_params.get('state') or '')}"
            )
        return oauth_binding.clear_login(RedirectResponse(
            url=f"{auth_config.frontend_url}/login?error=missing_params"
        ))

    try:
        # Exchange code for tokens
        tokens = await google_oauth.exchange_code(code)
        access_token = tokens["access_token"]

        # Get user info from Google
        google_user = await google_oauth.get_user_info(access_token)
        # Reserved .invalid addresses must never sign in as a person.
        if (google_user.email or "").strip().lower().rstrip(".").endswith(".invalid"):
            logger.warning("OAuth callback: refusing reserved .invalid address")
            return _refuse_open_signup_callback(oauth_params)
        # Google vouched for this address. The rest of this sign-in presents it.
        db_context.bind_auth_for_request(email=google_user.email, source="google_callback")

        # Run all synchronous DB / allowlist / account-upsert work off the event
        # loop while inheriting the bound `google_callback` contextvars (HUD-524).
        def _finish_callback():
            # Under OPEN_SIGNUPS, resolve any linked account first so revoking
            # either canonical or linked address (or targeting a non-person row)
            # refuses sign-in before any users upsert or session cookie.
            if auth_config.open_signups:
                existing = resolve_person(google_user.email)
                if existing.kind != "person" or (existing.email or "").strip().lower().rstrip(".").endswith(".invalid"):
                    logger.warning("OAuth callback: refusing non-person principal")
                    return _refuse_open_signup_callback(oauth_params)
                addrs = {google_user.email.strip().lower(), (existing.email or google_user.email).strip().lower()}
                if not any(auth_config.is_operator(a) for a in addrs):
                    admitted = (
                        all(auth_config.is_email_allowed(a) for a in addrs)
                        if auth_config.revoked_emails() is not None
                        else any(auth_config.is_email_allowed(a) for a in addrs)
                    )
                    if not admitted:
                        unavail = auth_config.grants_unavailable()
                        logger.warning("OAuth callback: refused under OPEN_SIGNUPS | unavailable=%s", unavail)
                        return _refuse_open_signup_callback(oauth_params, unavailable=unavail)

            # Not on the list: an invite code carried through sign-in can let
            # them in now (HUD-18); otherwise the waitlist (HUD-17).
            if not auth_config.is_email_allowed(google_user.email):
                from ..services import invites as _inv
                redeemed = None
                if invite_code and not (oauth_params and oauth_params.get("redirect_uri")):
                    redeemed = _inv.redeem(invite_code, google_user.email,
                                           path="signin").outcome
                if redeemed in ("granted", "already_admitted"):
                    logger.info("OAuth callback: invite redeemed at sign-in")
                else:
                    logger.warning("OAuth callback: not allowed in; sent to the waitlist")
                    # No session, no users row — being turned away creates
                    # nothing. The token is in the #fragment: browsers never send
                    # it to a server, so it stays out of logs and Referer headers.
                    # Bound to this browser (HUD-105): the token is good only
                    # beside the cookie set on this redirect, so the link can't be
                    # handed to someone else.
                    wl_nonce, wl_tag = oauth_binding.new_waitlist()
                    wl = token_manager.create_waitlist_token(google_user.email, google_user.name or "",
                                                             binding=wl_tag)
                    frag = f"token={quote(wl)}"
                    if oauth_params and oauth_params.get("redirect_uri"):
                        # MCP as a front door (HUD-23): someone connecting an AI
                        # from a directory isn't refused. Their authorization is
                        # kept under a 15-minute nonce; the waitlist page offers an
                        # invite code (which resumes it) or the waitlist.
                        nonce = _store_pending_authorization(oauth_params, google_user.email)
                        client = token_manager.get_oauth_client_by_id(oauth_params.get("client_id") or "") or {}
                        frag += f"&resume={quote(nonce)}&client={quote((client.get('name') or 'Your AI')[:60])}"
                    elif invite_code:
                        frag += "&invite_error=1"
                    if (oauth_params or {}).get("platform") == "mobile":
                        # A sign-in from the iOS app (HUD-56). The page runs in
                        # the system browser over the app, so it says so: its
                        # sign-ins go through the app's flow, and it offers the
                        # way back. Which "Join the waitlist" button started it
                        # comes back too — the web page leaves itself a note in
                        # sessionStorage, which the system browser can't read.
                        frag += "&app=1"
                        # The app's challenge, so a sign-in started from this
                        # page still ends in the app that holds the verifier. A
                        # hash, not a secret; the fragment never reaches a server.
                        frag += f"&cc={quote(oauth_params['code_challenge'])}"
                        if oauth_params.get("intent") == "waitlist":
                            entry = oauth_params.get("entry")
                            frag += f"&entry={entry if entry in ('landing', 'waitlist') else 'waitlist'}"
                    response = oauth_binding.bind_waitlist(
                        oauth_binding.clear_login(
                            RedirectResponse(url=f"{auth_config.frontend_url}/waitlist#{frag}")),
                        wl_nonce, token_manager.WAITLIST_TOKEN_MINUTES * 60)
                    if (oauth_params or {}).get("platform") == "mobile":
                        # A restart from that page must stay bound to the app's
                        # login nonce, which the page never sees (HUD-106). The
                        # handle goes in an HttpOnly cookie, never the fragment,
                        # so it can't be read off the page or handed over.
                        handle = _store_app_resume(oauth_params["code_challenge"],
                                                   oauth_params.get("login_binding"))
                        oauth_binding.bind_app_resume(response, handle,
                                                      token_manager.WAITLIST_TOKEN_MINUTES * 60)
                    return response

            # Upsert user record in database. A new account adopts the analytics
            # id its waitlist row or grant already has (HUD-125), so the funnel
            # follows one person; an existing account keeps its own.
            from ..services.analytics import id_for_new_row
            with get_db_context() as conn:
                conn.execute("""
                    INSERT INTO users (email, name, picture, last_login, analytics_id)
                    VALUES (?, ?, ?, datetime('now'), ?)
                    ON CONFLICT(email) DO UPDATE SET
                        name = excluded.name,
                        picture = excluded.picture,
                        last_login = datetime('now')
                """, (google_user.email, google_user.name, google_user.picture,
                      id_for_new_row(conn, google_user.email)))
                conn.commit()

            # Record the login against the person, capturing Google's subject.
            # `google_id` is the `sub` claim — fetched on every sign-in since this
            # was written, and never stored.
            record_identity(google_user.email, subject=google_user.google_id,
                            name=google_user.name, picture=google_user.picture,
                            email_verified=True)
            from .waitlist import note_sign_in
            _canon = resolve_person(google_user.email).email
            for _addr in {google_user.email.lower(), (_canon or "").lower()} - {""}:
                note_sign_in(_addr)   # first_sign_in, once per grant (linked identities too)

            # If this is an OAuth authorization flow, give the browser its
            # session and send it back to /oauth/authorize.
            if oauth_params and oauth_params.get("redirect_uri"):
                from urllib.parse import urlencode
                resume = urlencode({k: v for k, v in {
                    "response_type": oauth_params.get("response_type") or "code",
                    "client_id": oauth_params["client_id"],
                    "redirect_uri": oauth_params["redirect_uri"],
                    "state": oauth_params.get("state") or "",
                    "scope": oauth_params.get("scope") or "",
                    "code_challenge": oauth_params.get("code_challenge") or "",
                    "code_challenge_method": oauth_params.get("code_challenge_method") or "",
                    "expect": oauth_params.get("expect") or "",
                    "resumed": "1",
                }.items() if v})
                session_token = token_manager.create_session_token(
                    email=google_user.email,
                    name=google_user.name,
                    picture=google_user.picture,
                )
                logger.info("OAuth callback success (authorize resume) | client=%s",
                            oauth_params["client_id"])
                response = oauth_binding.clear_login(
                    RedirectResponse(url=f"/api/auth/oauth/authorize?{resume}", status_code=302))
                response.set_cookie(
                    key=auth_config.cookie_name,
                    value=session_token,
                    httponly=auth_config.cookie_httponly,
                    secure=auth_config.cookie_secure,
                    samesite=auth_config.cookie_samesite,
                    domain=auth_config.cookie_domain,
                    max_age=auth_config.session_expire_days * 24 * 60 * 60,
                )
                return response

            # Mobile (iOS app) flow — hand back a one-time code via the app's
            # custom URL scheme (HUD-103).
            if oauth_params and oauth_params.get("platform") == "mobile":
                person = resolve_person(google_user.email, google_user.name,
                                        google_user.picture)
                mobile_code = _store_mobile_code(person.user_id, person.email, google_user.name,
                                                 oauth_params["code_challenge"],
                                                 oauth_params.get("login_binding"))
                logger.info("OAuth callback success (mobile) | user_id=%s", person.user_id)
                _spend_app_resume(request)
                return oauth_binding.clear_app_resume(
                    RedirectResponse(url=f"fulldna://auth?code={quote(mobile_code)}"
                                         f"&cc={quote(oauth_params['code_challenge'])}"))

            # Regular login flow - create session token
            session_token = token_manager.create_session_token(
                email=google_user.email,
                name=google_user.name,
                picture=google_user.picture,
            )

            # Create response with redirect
            logger.info(
                "OAuth callback success | redirecting_to=%s cookie_secure=%s cookie_domain=%s cookie_samesite=%s",
                auth_config.frontend_url,
                auth_config.cookie_secure,
                auth_config.cookie_domain,
                auth_config.cookie_samesite,
            )

            response = oauth_binding.clear_login(RedirectResponse(
                url=auth_config.frontend_url,
                status_code=302,
            ))

            # Set session cookie
            response.set_cookie(
                key=auth_config.cookie_name,
                value=session_token,
                httponly=auth_config.cookie_httponly,
                secure=auth_config.cookie_secure,
                samesite=auth_config.cookie_samesite,
                domain=auth_config.cookie_domain,
                max_age=auth_config.session_expire_days * 24 * 60 * 60,
            )

            return response

        return await run_in_threadpool(_finish_callback)

    except Exception as e:
        # The type, not the message: a unique-key error on users(email) carries
        # the address in its text (HUD-105 security review).
        logger.error("OAuth callback exception | type=%s", type(e).__name__)
        if _client_error_redirect_ok(oauth_params):
            return RedirectResponse(
                url=f"{oauth_params['redirect_uri']}?error=auth_failed&state={quote(oauth_params.get('state') or '')}"
            )
        return RedirectResponse(
            url=f"{auth_config.frontend_url}/login?error=auth_failed"
        )



def _expired(expires_at) -> bool:
    if expires_at is None:
        return True
    if isinstance(expires_at, str):
        try:
            expires_at = datetime.fromisoformat(expires_at)
        except ValueError:
            return True
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) >= expires_at


MOBILE_CODE_MINUTES = 5


def _store_mobile_code(user_id: int, email: str, name: str, challenge: str,
                       login_binding: Optional[str] = None) -> str:
    """A one-time code for the app's deep link, redeemable for five minutes
    with the verifier behind `challenge` and the login nonce behind
    `login_binding` (HUD-106)."""
    import json
    import secrets
    from datetime import timedelta
    from ..database import get_db_context, purge_expired_oauth_states
    code = secrets.token_urlsafe(32)
    token_manager.store_mobile_code(
        code, user_id, datetime.now(timezone.utc) + timedelta(minutes=MOBILE_CODE_MINUTES),
        json.dumps({k: v for k, v in {
            "user_id": user_id, "email": email, "name": name,
            "code_challenge": challenge, "login_binding": login_binding,
        }.items() if v is not None}))
    return code


class MobileRedeemRequest(BaseModel):
    """The deep link's code, the verifier the app kept (HUD-103) and the
    login nonce /mobile/login/start gave it (HUD-106)."""
    code: str = Field(..., max_length=128)
    code_verifier: Optional[str] = Field(None, max_length=128)
    login_nonce: Optional[str] = Field(None, max_length=128)


# Build 202610102146 (HUD-105) and earlier send no login nonce. Until this
# moment a redemption without one is still accepted, so those builds keep
# signing in while the next TestFlight build reaches people; after it they
# are told to update. Such a build is exposed to HUD-106 exactly as before
# this change, no more. A build that sends a nonce is held to it always:
# a code with no binding, or another sign-in's, is refused, so an attacker
# can't downgrade a current build by starting the sign-in without one.
# Closed Oct 14 rather than the original Oct 24: nonce-sending builds have
# been on TestFlight since 202610110701 (Oct 11), and an older build is only
# told to update, so the extra days bought nothing but an open HUD-106.
LEGACY_NONCELESS_REDEEM_UNTIL = datetime(2026, 10, 14, tzinfo=timezone.utc)


def _legacy_nonceless_until() -> datetime:
    """The window's end. `MOBILE_NONCELESS_REDEEM_UNTIL` (an ISO date or
    time, UTC if unzoned) can close it sooner once testers have the new
    build — `fly secrets set MOBILE_NONCELESS_REDEEM_UNTIL=2026-10-12` —
    but never extend it."""
    import os
    raw = (os.environ.get("MOBILE_NONCELESS_REDEEM_UNTIL") or "").strip()
    if raw:
        try:
            at = datetime.fromisoformat(raw)
            if at.tzinfo is None:
                at = at.replace(tzinfo=timezone.utc)
            return min(at, LEGACY_NONCELESS_REDEEM_UNTIL)
        except ValueError:
            logger.warning("MOBILE_NONCELESS_REDEEM_UNTIL unreadable; closing the window")
            return datetime.min.replace(tzinfo=timezone.utc)
    return LEGACY_NONCELESS_REDEEM_UNTIL


@router.post("/mobile/redeem")
def mobile_redeem(body: MobileRedeemRequest):
    """Trade the fulldna://auth?code= for a bearer token. Only the app that
    started the sign-in holds the verifier, so a code handed to anyone else
    is refused. The code is spent by the first attempt, right or wrong."""
    import json
    from ..database import get_db_context
    with db_context.auth_bound(key=("oauth_states", body.code), source="presented"), get_db_context() as conn:
        row = conn.execute(
            "DELETE FROM oauth_states WHERE state = ? AND flow = 'mobile_code' "
            "RETURNING params, expires_at",
            (body.code,)
        ).fetchone()
        conn.commit()
    params, refusal = {}, None
    if not row:
        refusal = "unknown_code"   # never issued, or already spent
    else:
        try:
            params = json.loads(row["params"] or "{}")
        except (json.JSONDecodeError, TypeError):
            params = {}
        if _expired(row["expires_at"]):
            refusal = "expired"
        elif not body.code_verifier:
            refusal = "missing_verifier"
        elif not oauth_binding.verifier_matches(body.code_verifier, params.get("code_challenge")):
            refusal = "wrong_verifier"
        elif not params.get("user_id") or not params.get("email"):
            refusal = "unknown_code"
        elif body.login_nonce is not None:
            # Held to it whenever one is sent, "" included: only a build
            # that sends no field at all is a legacy build.
            if not oauth_binding.app_login_matches(body.login_nonce, params.get("login_binding")):
                refusal = "wrong_login_nonce"
        elif datetime.now(timezone.utc) >= _legacy_nonceless_until():
            refusal = "missing_login_nonce"
        else:
            logger.warning("Mobile sign-in redeemed without a login nonce (legacy build)")
    if refusal:
        logger.warning("Mobile sign-in redeem refused | reason=%s", refusal)
        error = "app_update_required" if refusal == "missing_login_nonce" else "invalid_grant"
        raise HTTPException(status_code=400, detail={"error": error})
    token, _token_id = token_manager.create_mcp_token(
        user_id=params["user_id"],
        email=params["email"],
        name=params.get("name") or "",
        client_name="iOS App",
        native_app=True,
    )
    return {"access_token": token, "token_type": "Bearer",
            "expires_in": auth_config.mcp_token_expire_days * 24 * 60 * 60}


@router.post("/mobile/token", status_code=410)
def mobile_token():
    """Retired (HUD-105). This traded a Google ID token for a 30-day bearer
    token, outside the PKCE flow that binds an app sign-in to the app that
    started it (HUD-103). No shipped build of the iOS app ever called it; only
    the Expo prototype in mobile/ did. It answers like a pre-PKCE build's
    sign-in start, so anything still calling it is told to update, and it
    reads nothing it is sent and mints nothing."""
    logger.warning("Mobile sign-in refused | reason=legacy_token_route")
    raise HTTPException(status_code=410, detail={"error": "app_update_required"})


class LocalLogin(BaseModel):
    token: str = Field(..., max_length=512)


@router.post("/local/login")
async def local_login(body: LocalLogin, response: Response):
    """Single-user mode's sign-in (HUD-448): FULLDNA_ADMIN_TOKEN for the one
    local account's session cookie. 404 when the mode is off, so a hosted
    deployment does not have the route at all."""
    from ..services import single_user
    if not single_user.enabled():
        raise HTTPException(status_code=404, detail="Not Found")
    if single_user.login_locked():
        raise HTTPException(status_code=429, detail="Too many wrong tokens. Wait a minute.",
                            headers={"Retry-After": "60"})
    if not single_user.secret_matches(body.token):
        single_user.note_failed_login()
        logger.warning("local login refused")
        raise HTTPException(status_code=401, detail="Wrong token")
    from starlette.concurrency import run_in_threadpool
    await run_in_threadpool(single_user.ensure_account)
    email = single_user.owner_email()
    session_token = token_manager.create_session_token(email=email, name="Owner", picture="")
    response.set_cookie(
        key=auth_config.cookie_name,
        value=session_token,
        httponly=auth_config.cookie_httponly,
        secure=auth_config.cookie_secure,
        samesite=auth_config.cookie_samesite,
        domain=auth_config.cookie_domain,
        max_age=auth_config.session_expire_days * 24 * 60 * 60,
    )
    response.headers["Cache-Control"] = "no-store"
    return {"ok": True}


@router.post("/logout")
async def logout(
    request: Request,
    response: Response,
    user: User = Depends(require_auth),
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
):
    """
    Log out: end this session on the server, then clear the cookie.

    Deleting the cookie was all this did, so the session itself stayed valid
    until it expired — and the rolling refresh meant it never did. The phone
    never called it at all; its bearer token outlived sign-out (tenancy audit,
    Oct 2026). Now the cookie's session id is revoked, and a bearer token
    presented here is revoked too.
    """
    from starlette.concurrency import run_in_threadpool
    session = request.cookies.get(auth_config.cookie_name)
    if session:
        payload = token_manager.decode_token(session)
        if payload and payload.token_type == "session":
            await run_in_threadpool(token_manager.revoke_session, payload, user.user_id)
    if credentials:
        payload = token_manager.decode_token(credentials.credentials)
        if payload and payload.token_type == "mcp" and payload.jti:
            await run_in_threadpool(token_manager.revoke_mcp_token, payload.jti, user.user_id)
    response.delete_cookie(
        key=auth_config.cookie_name,
        httponly=auth_config.cookie_httponly,
        secure=auth_config.cookie_secure,
        samesite=auth_config.cookie_samesite,
        domain=auth_config.cookie_domain,
    )

    return {"message": "Logged out successfully"}


@router.get("/status", response_model=AuthStatusResponse)
async def auth_status(
    request: Request,
    user: Optional[User] = Depends(get_current_user),
):
    """
    Check authentication status.

    Returns whether the user is authenticated and user info if so.
    """
    if user:
        return AuthStatusResponse(
            authenticated=True,
            user={
                "email": user.email,
                "name": user.name,
                "picture": user.picture,
            }
        )

    logger.debug(
        "Auth status: not authenticated | has_cookie=%s host=%s",
        auth_config.cookie_name in request.cookies,
        request.headers.get("host"),
    )
    return AuthStatusResponse(authenticated=False)


@router.get("/me", response_model=UserResponse)
async def get_me(user: User = Depends(require_auth)):
    """
    Get current user information.

    Requires authentication.
    """
    return UserResponse(
        email=user.email,
        name=user.name,
        picture=user.picture,
    )


# MCP Token Management Endpoints

# Names the native sign-in routes give their tokens. Nobody else may mint a
# token under them: they read as "the app" in the token list.
RESERVED_CLIENT_NAMES = {"ios app", "mobile app"}


@router.post("/mcp/token", response_model=MCPTokenResponse)
async def create_mcp_token(
    request: Request,
    user: User = Depends(require_auth),
    client_name: Optional[str] = None,
):
    """
    Generate a new MCP bearer token for Claude Desktop/Mobile.

    Requires the web session cookie. It said so and took any credential: a
    bearer token — a connector's, a per-run tenant token — could mint
    itself a fresh 30-day token under any name, "iOS App" included
    (HUD-34 security review). A token can't beget tokens now.
    """
    session = request.cookies.get(auth_config.cookie_name)
    payload = token_manager.decode_token(session) if session else None
    if not payload or payload.token_type != "session" \
            or (payload.email or "").lower() not in {(user.email or "").lower(),
                                                     (user.login_email or "").lower()}:
        raise HTTPException(status_code=403, detail="Sign in on the web to create a token.")
    from starlette.concurrency import run_in_threadpool
    try:
        revoked = await run_in_threadpool(token_manager.session_is_revoked, payload.jti)
    except Exception:  # noqa: BLE001 — can't tell if it was signed out (HUD-434)
        raise HTTPException(status_code=503, detail="Couldn't check your sign-in. Try again.",
                            headers={"Retry-After": "2"}) from None
    if revoked:
        raise HTTPException(status_code=403, detail="Sign in on the web to create a token.")
    if (client_name or "").strip().lower() in RESERVED_CLIENT_NAMES:
        raise HTTPException(status_code=400, detail="That name is reserved. Choose another.")
    token, token_id = await run_in_threadpool(
        token_manager.create_mcp_token,
        user_id=user.user_id,
        email=user.email,
        name=user.name,
        client_name=client_name or "Claude",
    )

    expires_in = auth_config.mcp_token_expire_days * 24 * 60 * 60

    return MCPTokenResponse(
        access_token=token,
        token_type="Bearer",
        expires_in=expires_in,
        token_id=token_id,
    )


@router.get("/mcp/tokens", response_model=MCPTokenListResponse)
async def list_mcp_tokens(user: User = Depends(require_auth)):
    """
    List all active MCP tokens for the current user.
    """
    from starlette.concurrency import run_in_threadpool
    tokens = await run_in_threadpool(token_manager.get_user_mcp_tokens, user.user_id)

    return MCPTokenListResponse(tokens=tokens)


@router.delete("/mcp/tokens/{token_id}")
async def revoke_mcp_token(token_id: str, user: User = Depends(require_auth)):
    """
    Revoke an MCP token by ID.
    """
    from starlette.concurrency import run_in_threadpool
    success = await run_in_threadpool(token_manager.revoke_mcp_token, token_id, user.user_id)

    if not success:
        raise HTTPException(status_code=404, detail="Token not found")

    return {"message": "Token revoked successfully"}


# OAuth Client Management Endpoints (for Claude Custom Connector)

class OAuthClientListResponse(BaseModel):
    """Response with list of OAuth clients."""
    clients: list[dict]


@router.get("/oauth/clients", response_model=OAuthClientListResponse)
async def list_oauth_clients(user: User = Depends(require_auth)):
    """
    List all active OAuth clients for the current user.
    """
    from starlette.concurrency import run_in_threadpool
    clients = await run_in_threadpool(token_manager.get_user_oauth_clients, user.user_id)
    return OAuthClientListResponse(clients=clients)


@router.delete("/oauth/clients/{client_id}")
async def revoke_oauth_client(client_id: str, user: User = Depends(require_auth)):
    """
    Revoke an OAuth client by client_id.
    """
    from starlette.concurrency import run_in_threadpool
    success = await run_in_threadpool(token_manager.revoke_oauth_client, client_id, user.user_id)

    if not success:
        raise HTTPException(status_code=404, detail="Client not found")

    return {"message": "Client credentials revoked successfully"}
