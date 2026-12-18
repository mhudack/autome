#!/usr/bin/env python3
"""OAuth consent belongs to a person, not to a client.

Approval used to set `oauth_clients.approved_at`, and /oauth/authorize skipped
the consent screen for every signed-in person once it was set. So B could
register a client, approve it for himself, and send A a link: A's browser,
already signed in, sent a code for A's account straight to B's redirect URI.
And a self-registered client with a secret became a client_credentials
credential for whoever approved it first (tenancy audit, Oct 2026).

Driven through the route functions with the token manager stubbed.

`python backend/test_oauth_consent.py`.
"""

import asyncio
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from fastapi import HTTPException  # noqa: E402
from fastapi.responses import HTMLResponse, RedirectResponse  # noqa: E402

from backend.routers import auth as A  # noqa: E402

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


class U:
    def __init__(self, uid):
        self.user_id, self.email = uid, f"u{uid}@example.com"


B_CLIENT = {"client_id": "hh_dcr_b", "user_id": 2, "name": "<b>Claude</b>", "scope": None,
            "revoked_at": None, "redirect_uris": '["https://b.example/cb"]',
            "token_endpoint_auth_method": "none", "approved_at": "2026-10-01T00:00:00+00:00"}
OWN_CLIENT = {"client_id": "hh_mine", "user_id": 1, "name": "My script", "scope": None,
              "revoked_at": None, "redirect_uris": None,
              "token_endpoint_auth_method": "client_secret_post", "approved_at": "2026-01-01"}
CLIENTS = {c["client_id"]: c for c in (B_CLIENT, OWN_CLIENT)}
consents = {(2, "hh_dcr_b")}   # B approved his own client
codes = []

tm = A.token_manager
tm.get_oauth_client_by_id = lambda cid: CLIENTS.get(cid)
tm.has_consent = lambda uid, cid: (uid, cid) in consents
tm.create_authorization_code = lambda **kw: codes.append(kw) or "CODE"


def authorize(user, client_id="hh_dcr_b", redirect="https://b.example/cb", **kw):
    try:
        return A.oauth_authorize(request=None, response_type=kw.get("response_type", "code"),
                                 client_id=client_id, redirect_uri=redirect, state="s",
                                 scope=None, code_challenge=kw.get("challenge", "abc"),
                                 code_challenge_method=kw.get("method", "S256"),
                                 resumed=None, user=user)
    except HTTPException as e:
        return e


def test_someone_elses_approval_does_not_skip_consent():
    codes.clear()
    r = authorize(U(1))
    check("A sees the consent screen for B's client", isinstance(r, HTMLResponse), type(r).__name__)
    check("and no code was minted for A", not codes, str(codes))


def test_the_approver_still_goes_straight_through():
    codes.clear()
    r = authorize(U(2))
    check("B, who approved, gets a code", isinstance(r, RedirectResponse) and codes and codes[0]["user_id"] == 2)


def test_a_settings_client_always_asks_and_names_the_destination():
    # HUD-56. A hand-made client (Settings, no registered redirects) lets the
    # link choose where the code goes, so skipping consent for its owner
    # meant anyone who knew the client id could send the owner a link that
    # silently delivered a code to their own host.
    codes.clear()
    r = authorize(U(1), client_id="hh_mine", redirect="https://evil.example/cb")
    body = r.body.decode() if isinstance(r, HTMLResponse) else ""
    check("the owner sees the consent screen", isinstance(r, HTMLResponse), type(r).__name__)
    check("no code is minted before they approve", not codes, str(codes))
    check("the screen names the host the code goes to", "<strong>evil.example</strong>" in body, body[-400:])
    consents.add((1, "hh_mine"))
    try:
        codes.clear()
        r = authorize(U(1), client_id="hh_mine", redirect="https://claude.ai/api/mcp/auth_callback")
        check("a stored consent doesn't skip it: the next link can name another host",
              isinstance(r, HTMLResponse) and not codes)
    finally:
        consents.discard((1, "hh_mine"))
    r = authorize(U(2), client_id="hh_dcr_b")
    check("a client with registered redirects still goes straight through once approved",
          isinstance(r, RedirectResponse))


def test_a_settings_client_redirect_must_be_https_or_loopback():
    for bad in ("http://evil.example/cb", "http://localhost.evil.example/cb", "javascript:alert(1)",
                "fulldna://x", ""):
        r = authorize(U(1), client_id="hh_mine", redirect=bad)
        check(f"refused: {bad!r}", isinstance(r, HTTPException) and r.status_code == 400, type(r).__name__)
    for good in ("https://claude.ai/api/mcp/auth_callback", "http://localhost:8765/cb", "http://127.0.0.1:9/cb"):
        check(f"accepted: {good}", A.redirect_uri_ok(good))
    forged = A._consent_token(1, {"client_id": "hh_mine", "redirect_uri": "http://evil.example/"})
    r = A.oauth_authorize_approve(consent=forged, user=U(1))
    check("approve refuses it too", isinstance(r, HTMLResponse) and r.status_code == 400)


def test_a_settings_client_gets_errors_as_a_page_not_a_redirect():
    # Security review (HUD-56): an error used to redirect before consent, to
    # whatever https host the link named.
    for kw in ({"response_type": "token"}, {"method": "S512"}):
        r = authorize(U(1), client_id="hh_mine", redirect="https://evil.example/cb", **kw)
        check(f"{kw}: a 400, not a redirect", isinstance(r, HTTPException) and r.status_code == 400,
              type(r).__name__)
    saved = tm.get_oauth_client_by_id
    try:
        check("a sign-in error goes back only to a registered URI",
              A._client_error_redirect_ok({"client_id": "hh_dcr_b", "redirect_uri": "https://b.example/cb"})
              and not A._client_error_redirect_ok({"client_id": "hh_mine", "redirect_uri": "https://evil.example/"})
              and not A._client_error_redirect_ok(None))
    finally:
        tm.get_oauth_client_by_id = saved


def test_the_destination_is_shown_in_punycode():
    line = A._destination_line("https://hud\u0430ck.com/cb")
    check("a lookalike shows as the different host it is", "xn--" in line and "\u0430" not in line, line)
    check("loopback is described", "an app on this computer" in A._destination_line("http://127.0.0.1:9/cb"))


def test_state_is_encoded_on_the_success_redirect():
    codes.clear()
    r = A.oauth_authorize(request=None, response_type="code", client_id="hh_dcr_b",
                          redirect_uri="https://b.example/cb", state="s&x=1", scope=None,
                          code_challenge="abc", code_challenge_method="S256", resumed=None, user=U(2))
    check("state can't add parameters", isinstance(r, RedirectResponse)
          and r.headers["location"].endswith("&state=s%26x%3D1"), getattr(r, "headers", {}).get("location"))


def test_registration_parses_loopback_rather_than_prefix_matching():
    r = A.oauth_register(A.ClientRegistrationRequest(redirect_uris=["http://localhost.evil.example/cb"]),
                         request=None)
    check("http://localhost.evil.example is not loopback", r.status_code == 400)


def test_client_name_is_escaped():
    r = authorize(U(1))
    body = r.body.decode() if isinstance(r, HTMLResponse) else ""
    check("name is escaped on the consent page", "&lt;b&gt;Claude&lt;/b&gt;" in body and "<b>Claude</b>" not in body)


def test_no_redirect_before_the_client_is_known():
    r = authorize(U(1), client_id="nope", redirect="https://evil.example/")
    check("unknown client is a 400, not a redirect", isinstance(r, HTTPException) and r.status_code == 400)
    r = authorize(U(1), redirect="https://evil.example/")
    check("unregistered redirect_uri is refused", isinstance(r, HTTPException) and r.status_code == 400)
    r = authorize(U(1), response_type="token")
    check("bad response_type still goes only to the registered URI",
          isinstance(r, RedirectResponse) and r.headers["location"].startswith("https://b.example/cb?"))


def test_unknown_pkce_method_is_refused():
    codes.clear()
    r = authorize(U(2), method="S512")
    check("S512 is refused", isinstance(r, RedirectResponse) and "invalid_request" in r.headers["location"]
          and not codes)
    codes.clear()
    authorize(U(2), method="")
    check("a challenge with no method is stored as plain", codes and codes[0]["code_challenge_method"] == "plain")


def test_deny_redirects_only_to_a_registered_uri():
    bad = A._consent_token(2, {"client_id": "hh_dcr_b", "redirect_uri": "https://evil.example/", "state": "s"})
    r = A.oauth_authorize_deny(consent=bad, user=U(2))
    check("deny refuses an unregistered URI", isinstance(r, HTMLResponse) and r.status_code == 400)
    good = A._consent_token(2, {"client_id": "hh_dcr_b", "redirect_uri": "https://b.example/cb", "state": "s"})
    ok = A.oauth_authorize_deny(consent=good, user=U(2))
    check("deny redirects to a registered one", ok.headers["location"].startswith("https://b.example/cb?error=access_denied"))


def test_client_credentials_only_for_clients_made_in_settings():
    from starlette.requests import Request
    req = Request({"type": "http", "headers": []})
    tm.validate_oauth_client = lambda cid, secret: {"user_id": 2, "user_email": "u2@example.com", "scope": None}
    tm.create_access_token_for_client = lambda **kw: ("TOKEN", 3600)
    try:
        asyncio.run(A.oauth_token(request=req, grant_type="client_credentials", client_id="hh_dcr_b", client_secret="x",
                                  code=None, redirect_uri=None, code_verifier=None, refresh_token=None, scope=None))
        refused = False
    except HTTPException as e:
        refused = e.status_code == 400
    check("a self-registered client can't use client_credentials", refused)
    tm.validate_oauth_client = lambda cid, secret: {"user_id": 1, "user_email": "u1@example.com", "scope": "mcp:read"}
    r = asyncio.run(A.oauth_token(request=req, grant_type="client_credentials", client_id="hh_mine", client_secret="x",
                                  code=None, redirect_uri=None, code_verifier=None, refresh_token=None, scope=None))
    check("a Settings client still can", getattr(r, "access_token", None) == "TOKEN")


def _run():
    for t in (test_someone_elses_approval_does_not_skip_consent, test_the_approver_still_goes_straight_through,
              test_a_settings_client_always_asks_and_names_the_destination,
              test_a_settings_client_redirect_must_be_https_or_loopback,
              test_registration_parses_loopback_rather_than_prefix_matching, test_client_name_is_escaped,
              test_a_settings_client_gets_errors_as_a_page_not_a_redirect,
              test_the_destination_is_shown_in_punycode, test_state_is_encoded_on_the_success_redirect,
              test_no_redirect_before_the_client_is_known, test_unknown_pkce_method_is_refused,
              test_deny_redirects_only_to_a_registered_uri, test_client_credentials_only_for_clients_made_in_settings):
        print(t.__name__)
        t()
    print(f"\n{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
