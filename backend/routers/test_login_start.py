#!/usr/bin/env python3
"""Sign-in carries an invite code in a body, not a URL (HUD-56).

Pins:
  * POST /api/auth/login/start and /mobile/login/start return Google's URL
    and keep the invite in the stored state, never in a URL of ours;
  * the GET routes still work for old links and app builds;
  * the iOS app's intent=waitlist is kept in the state, offers the account
    chooser, and comes back to /waitlist as a choice (#entry=waitlist);
  * the access log never records an invite code.

`python backend/routers/test_login_start.py`. No database, no Google.
"""

import asyncio
import contextlib
from fastapi import Response
import json
import logging
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.routers import auth as A  # noqa: E402
import backend.database as DB  # noqa: E402
from backend.middleware import log_redaction as LR  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


class FakeConn:
    def __init__(self):
        self.sql = []

    def execute(self, sql, params=()):
        self.sql.append((" ".join(sql.split()), tuple(params or ())))

        class R:
            def fetchone(_):
                return None

            def fetchall(_):
                return []
        return R()

    def commit(self):
        pass


@contextlib.contextmanager
def google():
    """Stub Google: record what each sign-in stored and asked for."""
    g = A.google_oauth
    saved = (g.generate_state, g.store_state, g.get_authorization_url, A.auth_config.google_client_id,
             DB.get_db_context, DB.purge_expired_oauth_states, A.oauth_binding.new_login)
    seen = {"stored": [], "urls": []}
    conn = FakeConn()
    g.generate_state = lambda: "STATE"
    A.oauth_binding.new_login = lambda: ("NONCE", "STATE")
    g.store_state = lambda state, params=None: seen["stored"].append((state, params))

    def url(state, choose_account=False):
        seen["urls"].append((state, choose_account))
        return f"https://accounts.google.com/o/oauth2/auth?state={state}"
    g.get_authorization_url = url
    A.auth_config.google_client_id = "cid"
    DB.get_db_context = contextlib.contextmanager(lambda: (yield conn))
    DB.purge_expired_oauth_states = lambda c: None
    seen["conn"] = conn
    try:
        yield seen
    finally:
        (g.generate_state, g.store_state, g.get_authorization_url, A.auth_config.google_client_id,
         DB.get_db_context, DB.purge_expired_oauth_states, A.oauth_binding.new_login) = saved


CC = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"   # RFC 7636 appendix B


def test_web_start_keeps_the_code_in_the_state():
    with google() as seen:
        out = A.login_start(A.LoginStart(invite="abcd-2345", intent="waitlist"), Response())
    check("returns Google's URL", out["url"].startswith("https://accounts.google.com/"), out)
    check("the code is in the stored state, normalized",
          seen["stored"] == [("STATE", json.dumps({"invite": "ABCD2345"}))], seen["stored"])
    check("and not in the URL", "ABCD2345" not in out["url"] and "invite" not in out["url"])
    check("joining the waitlist offers the account chooser", seen["urls"] == [("STATE", True)], seen["urls"])
    with google() as seen:
        A.login_start(A.LoginStart(), Response())
    check("a plain sign-in stores no params and no chooser",
          seen["stored"] == [("STATE", None)] and seen["urls"] == [("STATE", False)], seen)


def test_mobile_start_keeps_invite_and_intent():
    with google() as seen:
        out = A.mobile_login_start(A.LoginStart(invite="ABCD2345", intent="waitlist", code_challenge=CC), _Req())
    ins = [s for s in seen["conn"].sql if s[0].startswith("INSERT INTO oauth_states")]
    params = json.loads(ins[0][1][2]) if ins else {}
    check("a mobile state", ins and "'mobile'" in ins[0][0], ins)
    check("carrying the invite and the intent",
          {k: v for k, v in params.items() if k != "login_binding"}
          == {"platform": "mobile", "invite": "ABCD2345", "intent": "waitlist", "code_challenge": CC}, params)
    check("and the HMAC of the login nonce it returns (HUD-106)",
          params.get("login_binding") == A.oauth_binding.app_login_tag(out.get("login_nonce") or ""), (params, out))
    check("the account chooser, as on the web", seen["urls"] == [("STATE", True)], seen["urls"])
    check("returns Google's URL", out["url"].startswith("https://accounts.google.com/"))
    with google() as seen:
        A.mobile_login_start(A.LoginStart(intent="something-else", code_challenge=CC), _Req())
    ins = [s for s in seen["conn"].sql if s[0].startswith("INSERT INTO oauth_states")]
    check("an unknown intent isn't stored",
          set(json.loads(ins[0][1][2])) == {"platform", "code_challenge", "login_binding"}, ins)
    with google() as seen:
        A.mobile_login_start(A.LoginStart(intent="waitlist", entry="landing", code_challenge=CC), _Req())
    ins = [s for s in seen["conn"].sql if s[0].startswith("INSERT INTO oauth_states")]
    check("which join button is kept", json.loads(ins[0][1][2]).get("entry") == "landing", ins)
    with google() as seen:
        A.mobile_login_start(A.LoginStart(intent="waitlist", entry="<script>", code_challenge=CC), _Req())
    ins = [s for s in seen["conn"].sql if s[0].startswith("INSERT INTO oauth_states")]
    check("an unknown entry isn't", "entry" not in json.loads(ins[0][1][2]), ins)


def test_the_get_routes_still_work():
    with google() as seen:
        r = asyncio.run(A.login(request=_Req(), invite="ABCD2345", intent=None))
    check("GET /login redirects to Google", r.status_code in (302, 307) and
          r.headers["location"].startswith("https://accounts.google.com/"), r.status_code)
    check("and still carries an old link's code", seen["stored"] == [("STATE", json.dumps({"invite": "ABCD2345"}))])
    with google() as seen:
        r = A.mobile_login(request=_Req(), invite=None, intent=None, code_challenge=CC)
    check("GET /mobile/login redirects to Google", r.headers["location"].startswith("https://accounts.google.com/"))


def test_a_refused_app_sign_in_comes_back_as_a_choice():
    import inspect
    src = inspect.getsource(A.callback)
    i = src.find("frag = f\"token=")
    block = src[i:i + 2500]
    check("a sign-in from the app says so (#app=1)",
          '(oauth_params or {}).get("platform") == "mobile"' in block and 'frag += "&app=1"' in block)
    check("intent=waitlist brings back which button (#entry=landing|waitlist)",
          'oauth_params.get("intent") == "waitlist"' in block
          and "entry if entry in ('landing', 'waitlist') else 'waitlist'" in block)
    check("before the redirect is built", block.find("&app=1") < block.find("/waitlist#{frag}"))


def test_the_routes_are_rate_limited_and_listed_public():
    from backend.middleware.rate_limit import LIMITS
    for path in ("/api/auth/login/start", "/api/auth/mobile/login/start"):
        check(f"{path} is rate-limited", ("POST", path) in LIMITS)
    for path in ("/api/auth/login", "/api/auth/mobile/login"):
        check(f"GET {path} is rate-limited too (it writes the same row)", ("GET", path) in LIMITS)
    # Read, not imported: that test imports the whole app.
    src = open(os.path.join(ROOT, "backend", "test_route_auth.py"), encoding="utf-8").read()
    for path in ("/api/auth/login/start", "/api/auth/mobile/login/start"):
        check(f"{path} is on the public list", f'("POST", "{path}")' in src)


def test_the_access_log_never_records_a_code():
    rec = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
                            ("1.2.3.4:5", "GET", "/?invite=ABCD2345&utm_source=x", "1.1", 200), None)
    LR.InviteRedactor().filter(rec)
    line = rec.getMessage()
    check("the code is redacted", "ABCD2345" not in line and "invite=[redacted]" in line, line)
    check("the rest of the line is intact", "utm_source=x" in line and '"GET /?' in line, line)
    rec = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
                            ("1.2.3.4:5", "GET", "/api/auth/login?intent=waitlist&INVITE=ZZZZ2345", "1.1", 302), None)
    LR.InviteRedactor().filter(rec)
    check("any case, any position", "ZZZZ2345" not in rec.getMessage(), rec.getMessage())
    check("a path without a code is untouched", LR.redact("/api/waitlist?ref=hn") == "/api/waitlist?ref=hn")
    check("the older ?code= on the public pages", LR.redact("/?code=ABCD2345") == "/?code=[redacted]"
          and LR.redact("/waitlist?ref=x&code=ABCD2345") == "/waitlist?ref=x&code=[redacted]")
    check("but not an OAuth code elsewhere",
          LR.redact("/api/auth/callback?code=g&state=s") == "/api/auth/callback?code=g&state=s")
    # HUD-379: Linear's redirect back after a role's install
    rec = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
                            ("1.2.3.4:5", "GET", "/api/linear-agents/callback?code=LINCODE99&state=ST8TE77",
                             "1.1", 303), None)
    LR.InviteRedactor().filter(rec)
    line = rec.getMessage()
    check("the Linear install callback's code and state are redacted",
          "LINCODE99" not in line and "ST8TE77" not in line
          and "code=[redacted]&state=[redacted]" in line, line)
    check("in either order, any case",
          LR.redact("/api/linear-agents/callback?STATE=s1&Code=c1") == "/api/linear-agents/callback?STATE=[redacted]&Code=[redacted]")
    LR.install()
    LR.install()
    n = sum(isinstance(f, LR.InviteRedactor) for f in logging.getLogger("uvicorn.access").filters)
    check("installed once, however often startup runs", n == 1, n)
    src = open(os.path.join(ROOT, "backend", "main.py"), encoding="utf-8").read()
    i = src.find("async def log_config")
    check("installed at startup", i > 0 and "log_redaction.install()" in src[i:i + 1500])


def test_the_app_never_puts_a_code_in_a_url():
    # No frontend test runner here; the invariants are pinned on the source.
    fe = os.path.join(ROOT, "frontend", "src")

    def read(*p):
        return open(os.path.join(fe, *p), encoding="utf-8").read()
    auth, mobile, main, channel = (read("contexts", "AuthContext.tsx"), read("lib", "mobileAuth.ts"),
                                   read("main.tsx"), read("lib", "channel.ts"))
    check("web sign-in posts the code to /login/start",
          "'/api/auth/login'" in auth and "fetch(`${path}/start`" in auth and "{ invite, intent }" in auth)
    check("no sign-in URL is built with an invite", "set('invite'" not in auth and "?invite=" not in auth
          and "invite=" not in mobile)
    check("the app's sign-in posts to /mobile/login/start with the intent",
          "/api/auth/mobile/login/start" in mobile and "intent: opts.intent" in mobile)
    check("…and its PKCE challenge, never the verifier",
          "code_challenge: challenge" in mobile and "code_verifier: verifier" in mobile
          and mobile.count("verifier") >= 3 and "code_challenge: verifier" not in mobile)
    check("native login is given the intent and the code", "loginNative({ invite, intent: opts.intent, entry })" in auth)
    i, j = main.find("takeInviteFromAddress()"), main.find("initAnalytics()")
    check("the address is cleaned before analytics starts", 0 < i < j, (i, j))
    check("?invite= is removed with replaceState", "url.searchParams.delete(k)" in channel
          and "history.replaceState" in channel)
    check("?code= only on the public pages", "url.pathname === '/' || url.pathname === '/waitlist'" in channel)
    wl = read("pages", "Waitlist.tsx")
    check("in the app's browser sheet, sign-ins go through the app's flow",
          "arrival.app" in wl and "startWebLogin(opts.invite ?? pendingInviteCode(), opts.intent, true" in wl
          and "app ? '/api/auth/mobile/login' : '/api/auth/login'" in auth)
    check("and the done screen offers the way back", "fulldna://auth?waitlisted=1" in wl
          and "params.get('waitlisted') === '1'" in mobile and "new JoinedWaitlist()" in mobile
          and "'/?waitlisted=1'" in auth)
    check("a refused code is forgotten", "if (arrival.inviteInvalid) forgetInviteCode()" in wl
          and "setInviteDead(true); forgetInviteCode()" in wl)
    check("the share link format is unchanged", "/?invite=${encodeURIComponent(code)}" in read("hooks", "useInvites.ts"))


class _Req:
    class url:
        scheme = "https"
    headers = {}
    cookies = {}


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
