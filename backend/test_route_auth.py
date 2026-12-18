"""Every route requires authentication unless it is on the list below.

Tenancy audit, finding 4: three cron-job routes had no `Depends` on anything.
An unauthenticated GET https://example.com/api/cron-jobs returned 200
with every job's prompt text — the restaurant monitors, the shopping watches,
and a trading job naming the path of its own portfolio file. PATCH and POST
let the open internet disable a job or run one on demand. It was the only
finding in the audit that needed no credentials at all to demonstrate.

Adding three `Depends(require_auth)` fixes those three. This file is the part
that keeps them fixed, and catches the fourth: the open set is enumerated from
the live app and compared against PUBLIC below, so a new route without auth
fails here rather than being found by an audit.

`python backend/test_route_auth.py`.
"""

import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

# Optional instrumentation, declared in requirements but not always installed
# in a bare checkout. Stub it rather than make this test depend on it.
try:
    import sentry_sdk  # noqa: F401
except ImportError:  # pragma: no cover
    fake = types.ModuleType("sentry_sdk")
    fake.init = lambda *a, **k: None
    sys.modules["sentry_sdk"] = fake
    for name in ("sentry_sdk.integrations", "sentry_sdk.integrations.fastapi",
                 "sentry_sdk.integrations.starlette", "sentry_sdk.integrations.logging"):
        mod = types.ModuleType(name)
        for attr in ("FastApiIntegration", "StarletteIntegration", "LoggingIntegration"):
            setattr(mod, attr, lambda *a, **k: None)
        sys.modules[name] = mod

from fastapi.routing import APIRoute  # noqa: E402

from backend.main import app  # noqa: E402

# Anything that establishes who is calling.
AUTH_DEPENDENCIES = {"require_auth", "get_current_user", "get_mcp_user", "require_admin",
                     # HUD-434: the hidden routes' tolerant twins of the two above.
                     "get_current_user_hidden", "get_mcp_user_hidden"}

# Routes that are public on purpose. Each one is public because it has to be
# reachable before there is a session, or because it carries nothing personal.
# Adding to this list is a decision; make it deliberately.
PUBLIC = {
    # The SPA and its health probe.
    ("GET", "/"),
    ("GET", "/health"),
    ("GET", "/{full_path:path}"),
    # OAuth discovery — clients read these before they have a token.
    ("GET", "/.well-known/oauth-authorization-server"),
    ("GET", "/.well-known/oauth-authorization-server/api/mcp"),
    ("GET", "/.well-known/oauth-protected-resource"),
    ("GET", "/.well-known/oauth-protected-resource/api/mcp"),
    ("GET", "/.well-known/openid-configuration"),
    # Signing in, which by definition happens before you are signed in.
    ("GET", "/api/auth/login"),
    ("GET", "/api/auth/callback"),
    ("GET", "/api/auth/mobile/login"),
    # The same two, with the invite code in a body instead of the URL (HUD-56).
    ("POST", "/api/auth/login/start"),
    ("POST", "/api/auth/mobile/login/start"),
    # The app's deep-link code, traded for a token with its PKCE verifier
    # (HUD-103); the code and the verifier are the credential.
    ("POST", "/api/auth/mobile/redeem"),
    # HUD-448: single-user mode's sign-in; 404 unless FULLDNA_SINGLE_USER=1.
    ("POST", "/api/auth/local/login"),
    # Retired (HUD-105): refuses everyone with 410 app_update_required and
    # mints nothing. Kept here knowingly rather than by omission.
    ("POST", "/api/auth/mobile/token"),
    ("POST", "/api/auth/oauth/register"),
    ("POST", "/api/auth/oauth/token"),
    # Third-party redirect targets and webhooks; they authenticate by their
    # own state parameter or signature, not by a FullDNA session.
    ("GET", "/api/oura/auth/callback"),
    ("GET", "/api/withings/auth/callback"),
    ("GET", "/api/oura/webhook"),
    ("POST", "/api/oura/webhook"),
    # Genome Computer lifecycle events: HMAC-signed over timestamp + body,
    # five-minute window, deduped by event id (routers/genome_connect.py).
    ("POST", "/api/webhooks/genome-computer"),
    # The 06:30 narrative job: cron token + loopback only, checked in the
    # handler (routers/life_insights.py). It can only start the run.
    ("POST", "/api/insights/life/daily"),
    # The email cron jobs (HUD-55): the same gate — cron token + loopback,
    # checked in the handler (routers/email_admin.py), and Caddy 404s
    # /api/internal/* from outside. One wakes the outbox dispatcher, one
    # pulls delivery events, one runs the retention clean-up; none takes
    # input.
    ("POST", "/api/internal/email/dispatch"),
    ("POST", "/api/internal/email/events"),
    ("POST", "/api/internal/email/retention"),
    # The daily storage snapshot for the cost dashboard (HUD-38): the same
    # gate, checked in the handler (routers/costs.py). It can only start the
    # measurement; it takes no input and returns no numbers.
    ("POST", "/api/internal/costs/snapshot"),
    # Its daily retention pass (HUD-38): same gate; deletes expired and
    # orphaned usage rows and returns counts.
    ("POST", "/api/internal/costs/retention"),
    # The weekly digest (HUD-43): same gate, checked in the handler
    # (routers/digest.py). Takes no input; runs one pass and returns counts.
    ("POST", "/api/internal/digest/run"),
    # The daily gratitude prompt (HUD-320): same gate, checked in the handler
    # (routers/reminders.py). Takes no input; runs one pass and returns counts.
    ("POST", "/api/internal/gratitude/prompts"),
    # Email unsubscribe (HUD-320): a reminder's link and the target of the
    # one-click List-Unsubscribe-Post, which a mail client sends with no
    # session. The credential is the HMAC token in the URL
    # (services/mail/unsubscribe.py); GET changes nothing, POST only adds an
    # opt-out for the address the token was made for.
    ("GET", "/api/mail/unsubscribe"),
    ("POST", "/api/mail/unsubscribe"),
    # The waitlist (HUD-17/54): for people sign-in turned away, by
    # definition, so no session — but joining requires the 15-minute token
    # Google sign-in issues for the address it verified (401 without one; a
    # typed address is never accepted). Strict validation, rate-limited per
    # IP, the same {ok} for a new or a repeated join. The token lookup only
    # decodes that same token.
    ("POST", "/api/waitlist"),
    ("POST", "/api/waitlist/token"),
    # Invite codes (HUD-18), for people who can't sign in yet. lookup says
    # only whether a code is usable and the inviter's first name; redeem
    # needs a waitlist token (an address Google verified) and grants only
    # that address. Both rate-limited per IP, one message for every failure.
    ("POST", "/api/invites/lookup"),
    ("POST", "/api/invites/redeem"),
    # Shareable bio-age cards (HUD-41): public by an unguessable token the
    # person made and can revoke; ages only, no lab values or identity.
    ("GET", "/api/share/bio-age/{token}"),
    ("GET", "/s/{token}"),
    ("GET", "/s/{token}/image.png"),
    # MCP as a front door (HUD-23): re-enters /oauth/authorize, where Google
    # sign-in and the consent screen still decide; single-use, 15-minute
    # nonce, only once the address it was kept for can sign in.
    ("GET", "/api/auth/oauth/resume"),
    # The directory listing: names, descriptions and public URLs only.
    ("GET", "/.well-known/mcp.json"),
    # The MCP client script, which contains no secrets — the token comes from
    # the operator's environment.
    ("GET", "/mcp/remote_server.py"),
    # Questionnaire wording. The same text for everyone; the answers are not
    # here and those routes are authenticated.
    ("GET", "/api/mood/asrm/questions"),
    ("GET", "/api/mood/gad7/questions"),
    ("GET", "/api/mood/phq9/questions"),
    ("GET", "/api/mood/shaps/questions"),
    # The public demo (HUD-30): a made-up person's data from committed
    # fixtures, for anyone, before signing up. No database, no session, no
    # Claude (backend/routers/test_demo_isolation.py); every handler takes no
    # request, cookie or header, so it cannot depend on who asks. Listed one
    # by one, never by prefix; test_demo_routes_live_in_the_demo_router below
    # fails if a real handler is ever mounted under /api/demo/.
    ("GET", "/api/demo/profile"),
    ("GET", "/api/demo/daily"),
    ("GET", "/api/demo/workouts"),
    ("GET", "/api/demo/blood/trends"),
    ("GET", "/api/demo/blood/reports"),
    ("GET", "/api/demo/pgx"),
    ("GET", "/api/demo/journal"),
    ("GET", "/api/demo/answers"),
    # The fixed 404 for anything else under the prefix, so an unknown demo
    # path never falls through to the SPA's 200.
    ("GET", "/api/demo/{rest:path}"),
}


def all_api_routes():
    """Every APIRoute with its full path, whatever FastAPI version is installed.

    `app.routes` used to be a flat list of APIRoute. Newer FastAPI wraps each
    `include_router` in an `_IncludedRouter` exposing neither `.routes` nor
    `.app` — the routes hang off `.original_router`, and they carry the path
    they were declared with, *before* the prefix `include_router` added.

    Both halves matter and the second one bites quietly. Reaching through the
    wrapper but ignoring the prefix returns the right number of routes with
    some of the paths wrong: a router that sets `APIRouter(prefix=...)` comes
    out correct, and one prefixed at include time comes out short. That put
    `/api/variants` in the table as `/`, where it collided with the real root
    route and made this file believe `GET /` required auth.

    So the prefix is carried down the walk. On the older FastAPI the
    top-level routes are already flat and complete, the prefix stays empty,
    and the same code gives the same answer.
    """
    out, seen = [], set()

    def walk(routes, prefix="", depth=0):
        if depth > 8:
            return
        for r in routes:
            if isinstance(r, APIRoute):
                path = prefix + r.path
                key = (path, tuple(sorted(r.methods or ())))
                if key in seen:
                    continue
                seen.add(key)
                # A copy, so the full path travels with the route without
                # mutating the app's own routing table.
                out.append(_Resolved(path, r))
                continue
            ctx = getattr(r, "include_context", None)
            inner = getattr(r, "original_router", None) or getattr(r, "app", None)
            sub = getattr(r, "routes", None) or getattr(inner, "routes", None)
            if sub:
                walk(sub, prefix + getattr(ctx, "prefix", "") if ctx else prefix,
                     depth + 1)

    walk(app.routes)
    return out


class _Resolved:
    """An APIRoute seen at its mounted path.

    Everything else about the route is the route's; only `path` is rewritten,
    because that is the part the wrapper withheld.
    """

    def __init__(self, path, route):
        self.path = path
        self._route = route

    def __getattr__(self, name):
        return getattr(self._route, name)


def _dependency_names(dep):
    out = set()
    call = getattr(dep, "call", None)
    name = getattr(call, "__name__", None)
    if name:
        out.add(name)
    for sub in dep.dependencies:
        out |= _dependency_names(sub)
    return out


def unauthenticated_routes():
    found = set()
    for route in all_api_routes():
        if _dependency_names(route.dependant) & AUTH_DEPENDENCIES:
            continue
        for method in route.methods - {"HEAD", "OPTIONS"}:
            found.add((method, route.path))
    return found


def test_no_route_is_open_by_accident():
    unexpected = sorted(unauthenticated_routes() - PUBLIC)
    if unexpected:
        listing = "\n".join(f"    {m} {p}" for m, p in unexpected)
        raise AssertionError(
            f"{len(unexpected)} route(s) require no authentication and are not "
            f"on the PUBLIC list:\n{listing}\n"
            "Add Depends(require_auth), or add it to PUBLIC and say why.")


# The SPA's routes are registered only when a built frontend is on disk
# (`main.py`: `if FRONTEND_DIR.exists()`). In CI there is no `dist`, so they do
# not exist to be found — which is absence, not a route that quietly gained
# auth, and the difference is the whole point of the check below.
FRONTEND_ONLY = {("GET", "/"), ("GET", "/{full_path:path}")}


def _frontend_present() -> bool:
    from backend.main import FRONTEND_DIR
    return FRONTEND_DIR.exists()


def test_the_public_list_has_no_dead_entries():
    """A route that gained auth should leave PUBLIC, or the list stops
    describing anything."""
    expected = PUBLIC if _frontend_present() else PUBLIC - FRONTEND_ONLY
    stale = sorted(expected - unauthenticated_routes())
    assert not stale, f"PUBLIC lists routes that are no longer open: {stale}"


def test_the_spa_routes_are_open_where_they_exist():
    """And when the frontend IS built, they must still be open to everyone —
    the login page is served by them."""
    if not _frontend_present():
        return
    missing = sorted(FRONTEND_ONLY - unauthenticated_routes())
    assert not missing, f"the SPA is no longer reachable without a session: {missing}"


def test_the_cron_routes_are_closed():
    """The three the audit found, named so the regression is unmistakable."""
    open_paths = {p for _, p in unauthenticated_routes()}
    for path in ("/api/cron-jobs", "/api/cron-jobs/{job_id}",
                 "/api/cron-jobs/{job_id}/run"):
        assert path not in open_paths, f"{path} is reachable without authentication"


def test_the_scan_sees_the_routes():
    """A check that found nothing would pass everything."""
    total = len(all_api_routes())
    assert total > 300, f"only {total} routes seen; the scan is broken"
    assert unauthenticated_routes(), "no open routes at all — /health should be one"


def private_handlers():
    """Routes whose handler is a module-private helper.

    A decorator sits on the line above a def, so inserting a helper between
    the two silently moves the route onto the helper. That happened to both
    connector callbacks: `@router.get("/auth/callback")` landed on
    `_person_id_for(email)`, so GET /api/oura/auth/callback answered with the
    person id for any address handed to it — unauthenticated, because an
    OAuth redirect target has to be — while the real callback became
    unreachable and neither connector could be reconnected.

    Nothing about that is visible in the diff; the helper reads as a helper.
    A leading underscore on a route handler is the signal.
    """
    out = set()
    for route in all_api_routes():
        name = getattr(route.endpoint, "__name__", "")
        if name.startswith("_"):
            for method in route.methods - {"HEAD", "OPTIONS"}:
                out.add((method, route.path, name))
    return sorted(out)


def test_no_route_is_served_by_a_private_helper():
    bad = private_handlers()
    if bad:
        listing = "\n".join(f"    {m} {p}  ->  {n}()" for m, p, n in bad)
        raise AssertionError(
            f"{len(bad)} route(s) whose handler is a private helper — most "
            f"likely a decorator that drifted onto the wrong def:\n{listing}")


def test_demo_routes_live_in_the_demo_router():
    """D-08: everything under /api/demo/ is served by backend.routers.demo,
    is a GET, and is on PUBLIC by name. A real handler mounted under the
    prefix (with or without auth) fails here."""
    demo = [r for r in all_api_routes() if r.path.startswith("/api/demo")]
    assert len(demo) >= 9, f"only {len(demo)} demo routes seen"
    wrong_module = sorted(f"{r.path} -> {r.endpoint.__module__}" for r in demo
                          if r.endpoint.__module__ != "backend.routers.demo")
    assert not wrong_module, f"handlers under /api/demo/ from elsewhere: {wrong_module}"
    not_get = sorted((sorted(r.methods - {"HEAD", "OPTIONS"}), r.path) for r in demo
                     if r.methods - {"GET", "HEAD", "OPTIONS"})
    assert not not_get, f"non-GET routes under /api/demo/: {not_get}"
    unlisted = sorted(r.path for r in demo if ("GET", r.path) not in PUBLIC)
    assert not unlisted, f"demo routes missing from PUBLIC: {unlisted}"


# ── The Claude session has more than one door ───────────────────────────────
#
# `/api/assistant/ask` and the chat stream have required an operator since the
# first audit, because the session holds one identity's MCP tools, plugin
# surface and filesystem. The cron-job routes reached the same session by
# another door on plain `require_auth`: reading a job is reading what that
# session is told to do, and running one is telling it (tenancy audit IV,
# finding 1).
#
# Listing them here rather than inferring the set: a route that reaches the
# session is a judgement about what the handler does, not something the
# signature reveals.
#
# The chat stream left this list in Oct 2026, and the in-app chat was
# removed entirely in HUD-136.
OPERATOR_ONLY = {
    ("GET", "/api/agy/login/status"),
    ("POST", "/api/agy/login/start"),
    ("POST", "/api/agy/login/complete"),
    ("POST", "/api/agy/login/api-key"),
    ("DELETE", "/api/agy/login"),
    ("POST", "/api/agy/login/test"),
    ("POST", "/api/assistant/ask"),
    ("POST", "/api/assistant/login/start"),
    ("POST", "/api/assistant/login/complete"),
    ("GET", "/api/cron-jobs"),
    ("PATCH", "/api/cron-jobs/{job_id}"),
    ("POST", "/api/cron-jobs/{job_id}/run"),
    ("POST", "/api/dna/insights/regenerate"),
    ("POST", "/api/insights/life/regenerate"),
    ("POST", "/api/upload/run-annotations"),
}


def operator_gated_routes():
    found = set()
    for route in all_api_routes():
        if "require_operator" not in _dependency_names(route.dependant):
            continue
        for method in route.methods - {"HEAD", "OPTIONS"}:
            found.add((method, route.path))
    return found


def test_the_claude_session_routes_require_an_operator():
    gated = operator_gated_routes()
    missing = sorted(r for r in OPERATOR_ONLY if r not in gated)
    if missing:
        listing = "\n".join(f"    {m} {p}" for m, p in missing)
        raise AssertionError(
            "route(s) that reach the server's Claude session are no longer "
            "operator-only:\n" + listing)


def test_the_operator_list_matches_the_routes():
    """A route dropping off OPERATOR_ONLY should be a decision, not a typo."""
    gated = operator_gated_routes()
    assert gated, "no operator-gated routes found; the scan is broken"
    stale = sorted(r for r in OPERATOR_ONLY if r not in gated)
    assert not stale, f"listed but not gated: {stale}"


def _run():
    tests = [v for k, v in sorted(globals().items())
             if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  ok   {t.__name__}")
        except Exception as e:
            failed += 1
            print(f"  FAIL {t.__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
