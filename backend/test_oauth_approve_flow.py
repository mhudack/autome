#!/usr/bin/env python3
"""Approve always ends somewhere visible (HUD-298).

Alice clicked Approve in Claude desktop and nothing happened: the Caddy-wide
`form-action 'self'` CSP applied to the consent page, and browsers apply it to
the redirect after a form POST, so the hop back to claude.ai was blocked with
no page and no error. The consent page now sets its own CSP naming the one
place the code goes, posts a signed token instead of query parameters, and
answers failures with a page.

Drives the real HTTP routes (TestClient) with the token store replaced by an
in-memory one that checks PKCE the way the real exchange does.

`python backend/test_oauth_approve_flow.py`.
"""

import base64
import hashlib
import os
import re
import sys
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend.auth.dependencies import get_current_user  # noqa: E402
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
        self.user_id, self.email, self.login_email = uid, f"u{uid}@example.com", f"u{uid}@example.com"


WEB = "https://claude.ai/api/mcp/auth_callback"
LOOP = "http://127.0.0.1:33418/callback"
CLIENTS = {
    "web": {"client_id": "web", "name": "Claude", "revoked_at": None, "redirect_uris": f'["{WEB}"]',
            "token_endpoint_auth_method": "none"},
    "desk": {"client_id": "desk", "name": "Claude desktop", "revoked_at": None,
             "redirect_uris": '["http://127.0.0.1:1234/callback"]', "token_endpoint_auth_method": "none"},
}
consents, codes = set(), {}
tm = A.token_manager
tm.get_oauth_client_by_id = lambda cid: CLIENTS.get(cid)
tm.has_consent = lambda uid, cid: (uid, cid) in consents
tm.approve_oauth_client = lambda cid, uid: consents.add((uid, cid))


def _create(**kw):
    code = f"CODE{len(codes)}"
    codes[code] = kw
    return code


def _exchange(code, client_id, client_secret, redirect_uri, code_verifier=None):
    row = codes.pop(code, None)
    if not row or row["client_id"] != client_id or row["redirect_uri"] != redirect_uri or not code_verifier:
        return None
    want = base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode()).digest()).rstrip(b"=").decode()
    return {"user_id": row["user_id"], "user_email": "x", "scope": row["scope"] or "mcp"} \
        if want == row["code_challenge"] else None


tm.create_authorization_code = _create
tm.exchange_authorization_code = _exchange
tm.create_access_token_for_client = lambda **kw: ("TOKEN", 3600)
tm.create_oauth_refresh_token = lambda **kw: "REFRESH"

app = FastAPI()
app.include_router(A.router)
current = {"user": U(1)}
app.dependency_overrides[get_current_user] = lambda: current["user"]
http = TestClient(app, follow_redirects=False)

VERIFIER = "v" * 48
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()


def start(client_id, redirect):
    return http.get("/api/auth/oauth/authorize", params={
        "response_type": "code", "client_id": client_id, "redirect_uri": redirect, "state": "st&te=1",
        "code_challenge": CHALLENGE, "code_challenge_method": "S256"})


def consent_field(page):
    m = re.search(r'name="consent" value="([^"]+)"', page.text)
    return m.group(1) if m else None


def flow(client_id, registered_redirect, used_redirect):
    consents.clear()
    page = start(client_id, used_redirect)
    check(f"{used_redirect}: consent page shown", page.status_code == 200 and "Approve" in page.text, page.text[:200])
    csp = page.headers.get("content-security-policy", "")
    origin = "http://127.0.0.1:*" if used_redirect.startswith("http://") else "https://claude.ai"
    check("its CSP lets the form reach the client's callback",
          f"form-action 'self' {origin}" in csp, csp)
    check("no script runs on it", "<script" not in page.text and "script-src" not in csp)
    check("Approve is a plain form POST with no query-string parameters",
          'method="post" action="/api/auth/oauth/authorize/approve"' in page.text)
    token = consent_field(page)
    r = http.post("/api/auth/oauth/authorize/approve", data={"consent": token})
    loc = r.headers.get("location", "")
    check("Approve answers 303 to the client's callback", r.status_code == 303 and loc.startswith(used_redirect + "?"),
          f"{r.status_code} {loc}")
    q = parse_qs(urlsplit(loc).query)
    check("with code and the exact state", "code" in q and q.get("state") == ["st&te=1"], loc)
    tok = http.post("/api/auth/oauth/token", data={
        "grant_type": "authorization_code", "client_id": client_id, "code": q["code"][0],
        "redirect_uri": used_redirect, "code_verifier": VERIFIER})
    check("the code redeems with PKCE", tok.status_code == 200 and tok.json()["access_token"] == "TOKEN",
          tok.text[:200])
    again = http.post("/api/auth/oauth/token", data={
        "grant_type": "authorization_code", "client_id": client_id, "code": q["code"][0],
        "redirect_uri": used_redirect, "code_verifier": VERIFIER})
    check("and only once", again.status_code == 400)


def test_web_callback_flow():
    flow("web", WEB, WEB)


def test_loopback_callback_flow_any_port():
    flow("desk", "http://127.0.0.1:1234/callback", LOOP)


def test_loopback_matching_is_only_the_port():
    ok = A.redirect_uri_registered
    reg = ["http://127.0.0.1:1234/callback"]
    check("other port matches", ok("http://127.0.0.1:55/callback", reg))
    check("other path doesn't", not ok("http://127.0.0.1:55/other", reg))
    check("other host doesn't", not ok("http://localhost:55/callback", reg))
    check("https is exact", not ok("https://claude.ai/other", [WEB]) and ok(WEB, [WEB]))
    check("a lookalike host doesn't", not ok("http://127.0.0.1.evil.example/callback", reg))


def test_a_hostile_redirect_uri_cannot_shape_the_csp():
    for bad in ("https://a.com; script-src * /cb", "https://a.com;form-action *", "https://a.com,x/cb",
                "https://a.com:abc/x", "https://a.com:99999/", "https://a.com/cb'x"):
        check(f"refused: {bad!r}", not A.redirect_uri_ok(bad))
        check(f"adds no CSP source: {bad!r}", A._form_action_source(bad) == "")
    check("localhost and ::1 get a port wildcard",
          A._form_action_source("http://localhost:9/cb") == "http://localhost:*"
          and A._form_action_source("http://[::1]:9/cb") == "http://[::1]:*")
    check("a registered URI with a query keeps it", A.redirect_uri_registered(
        "http://localhost:5/cb?x=1", ["http://localhost:9/cb?x=1"]))


def test_caddy_defaults_its_csp_so_the_pages_own_wins():
    caddy = open(os.path.join(os.path.dirname(__file__), "..", "Caddyfile")).read()
    check("Caddy's CSP is a default (?), not an override", "?Content-Security-Policy" in caddy)


def test_the_stubbed_store_matches_the_real_signature():
    import inspect
    real = inspect.signature(A.token_manager.__class__.create_authorization_code).parameters
    check("create_authorization_code takes what approve passes",
          {"client_id", "user_id", "redirect_uri", "scope", "code_challenge", "code_challenge_method"} <= set(real))


def test_failures_are_pages_not_silence():
    consents.clear()
    token = consent_field(start("web", WEB))
    for name, data, who in (("no token", {}, U(1)), ("garbage token", {"consent": "x.y.z"}, U(1)),
                            ("another person's token", {"consent": token}, U(2))):
        current["user"] = who
        r = http.post("/api/auth/oauth/authorize/approve", data=data)
        check(f"{name}: a visible error page", r.status_code == 400 and "Authorization failed" in r.text,
              f"{r.status_code}")
        check(f"{name}: no code minted and no redirect", "location" not in r.headers)
    current["user"] = None
    r = http.post("/api/auth/oauth/authorize/approve", data={"consent": token})
    check("signed out: a visible error page", r.status_code == 401 and "Authorization failed" in r.text)
    current["user"] = U(1)
    from datetime import datetime, timedelta, timezone
    from jose import jwt
    expired = jwt.encode({"t": "oauth_consent", "uid": "1", "p": {"client_id": "web", "redirect_uri": WEB},
                          "exp": datetime.now(timezone.utc) - timedelta(minutes=1)},
                         tm.secret_key, algorithm=tm.algorithm)
    r = http.post("/api/auth/oauth/authorize/approve", data={"consent": expired})
    check("an expired request is a visible error page", r.status_code == 400 and "expired" in r.text)
    forged = jwt.encode({"t": "oauth_consent", "uid": "1", "p": {"client_id": "web", "redirect_uri": "https://evil.example/"},
                         "exp": datetime.now(timezone.utc) + timedelta(minutes=5)},
                        tm.secret_key, algorithm=tm.algorithm)
    r = http.post("/api/auth/oauth/authorize/approve", data={"consent": forged})
    check("a signed token for an unregistered URI is refused", r.status_code == 400 and "location" not in r.headers)


def test_deny_goes_back_with_access_denied():
    token = consent_field(start("web", WEB))
    r = http.post("/api/auth/oauth/authorize/deny", data={"consent": token})
    loc = r.headers.get("location", "")
    check("deny is a 303 with access_denied and state",
          r.status_code == 303 and "error=access_denied" in loc and "state=st%26te%3D1" in loc, loc)


def _run():
    for t in (test_web_callback_flow, test_loopback_callback_flow_any_port,
              test_loopback_matching_is_only_the_port, test_a_hostile_redirect_uri_cannot_shape_the_csp,
              test_caddy_defaults_its_csp_so_the_pages_own_wins, test_the_stubbed_store_matches_the_real_signature, test_failures_are_pages_not_silence,
              test_deny_goes_back_with_access_denied):
        print(t.__name__)
        t()
    print(f"\n{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
