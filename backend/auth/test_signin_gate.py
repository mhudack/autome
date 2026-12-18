"""Who is allowed to sign in — tenancy audit findings 3 and 10.

Finding 3: POST /api/auth/mobile/token validated a Google ID token with
Google's tokeninfo endpoint and issued a 30-day FullDNA bearer token off the
email claim. tokeninfo confirms Google *signed* the token. It says nothing
about who the token was issued TO, so an ID token minted by any other Google
OAuth client was accepted — anyone running any Google app held a credential
this endpoint would trade for access. The path also skipped the allowlist the
web callback applies, and upserted into `users` on the way past, so an
outsider got an account as a side effect.

That endpoint was retired in HUD-105 (it refuses with 410); the audience
check stays tested below for whatever verifies an ID token next.

Finding 10: the allowlist itself returned True when ALLOWED_USERS was empty.
The one gate between a stranger and this database, undone by a typo, silently.

`python backend/auth/test_signin_gate.py`.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.auth.config import AuthConfig  # noqa: E402

WEB_CLIENT = "000000000000-web.apps.googleusercontent.com"


def _config(**env):
    base = {"ALLOWED_USERS": "", "ALLOW_ANY_GOOGLE_USER": "", "OPEN_SIGNUPS": "",
            "GOOGLE_CLIENT_ID": WEB_CLIENT, "GOOGLE_EXTRA_AUDIENCES": ""}
    base.update(env)
    old = {k: os.environ.get(k) for k in base}
    try:
        for k, v in base.items():
            if v:
                os.environ[k] = v
            else:
                os.environ.pop(k, None)
        return AuthConfig.from_env()
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


# ─── finding 10: the allowlist ────────────────────────────────────────────

def test_an_empty_allowlist_admits_nobody():
    c = _config()
    assert c.is_email_allowed("stranger@gmail.com") is False
    assert c.is_email_allowed("alice@example.com") is False
    assert "CLOSED" in c.describe_access()


def test_dev_can_open_it_but_has_to_say_so():
    c = _config(ALLOW_ANY_GOOGLE_USER="1")
    assert c.is_email_allowed("stranger@gmail.com") is True
    assert "OPEN TO ANY GOOGLE ACCOUNT" in c.describe_access()


def test_the_opt_out_does_not_override_a_real_list():
    """A set list wins: the escape hatch is for having no list, not for
    ignoring one."""
    c = _config(ALLOWED_USERS="alice@example.com", ALLOW_ANY_GOOGLE_USER="1")
    assert c.is_email_allowed("alice@example.com") is True
    assert c.is_email_allowed("stranger@gmail.com") is False


def test_the_list_is_matched_case_and_space_insensitively():
    c = _config(ALLOWED_USERS=" Alice@Example.com , bob@example.org ")
    assert c.is_email_allowed("alice@example.com") is True
    assert c.is_email_allowed("BOB@EXAMPLE.ORG") is True
    assert c.is_email_allowed("alice@example.com.evil.example") is False


def test_the_table_is_the_allowlist():
    """HUD-16: access_grants decides once it can be read; ALLOWED_USERS only
    seeds it and covers a table that has never been readable."""
    c = _config(ALLOWED_USERS="alice@example.com")
    c.grants_loader = lambda: {"bob@example.com"}
    assert c.is_email_allowed("bob@example.com") is True
    assert c.is_email_allowed("alice@example.com") is False
    c = _config(ALLOWED_USERS="alice@example.com")
    c.grants_loader = lambda: set()
    assert c.is_email_allowed("alice@example.com") is False, "an empty table admits nobody"
    assert "CLOSED" in c.describe_access()


def test_the_startup_line_reports_the_real_state():
    assert "2 allowed user" in _config(ALLOWED_USERS="a@b.com,c@d.com").describe_access()


# ─── finding 3: which audiences are accepted ──────────────────────────────

def test_only_this_applications_tokens_are_accepted():
    c = _config()
    assert c.accepted_google_audiences() == [WEB_CLIENT]
    # The shape of the attack: a token Google really signed, for someone else.
    assert "some-other-app.apps.googleusercontent.com" not in c.accepted_google_audiences()


def test_a_native_client_can_be_added_deliberately():
    ios = "000000000000-ios.apps.googleusercontent.com"
    c = _config(GOOGLE_EXTRA_AUDIENCES=ios)
    assert set(c.accepted_google_audiences()) == {WEB_CLIENT, ios}


def test_an_unconfigured_deployment_accepts_none():
    """With no client id there is nothing to check `aud` against, and the
    endpoint refuses rather than accepting anything."""
    c = _config(GOOGLE_CLIENT_ID="")
    assert c.accepted_google_audiences() == []


def test_the_legacy_token_route_is_retired():
    """HUD-105: the route that bought a bearer token with a Google ID token
    now refuses everyone, outside the PKCE flow or not. It mints nothing and
    reads nothing it is sent, so no audience check can be dropped from it."""
    from fastapi import HTTPException
    from backend.routers import auth as A
    minted = []
    saved = A.token_manager.create_mcp_token
    A.token_manager.create_mcp_token = lambda **kw: minted.append(kw) or ("T", "id")
    try:
        try:
            A.mobile_token()
            raise AssertionError("mobile_token answered")
        except HTTPException as e:
            assert e.status_code == 410, e.status_code
            assert e.detail == {"error": "app_update_required"}, e.detail
    finally:
        A.token_manager.create_mcp_token = saved
    assert not minted, "a retired route minted a token"
    src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "..", "routers", "auth.py"), encoding="utf-8").read()
    body = src[src.index("def mobile_token"):src.index('@router.post("/logout")')]
    for needle in ("create_mcp_token", "tokeninfo", "INSERT INTO users"):
        assert needle not in body, f"the retired route does {needle} again"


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
            print(f"  FAIL {t.__name__}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


# ─── findings 7 and 8: who may drive the shared Claude session ────────────
#
# /api/assistant/ask runs a 20,000-character prompt in the ONE server-side
# Claude session — the session with the MCP tools, the plugin surface and the
# filesystem. Insight regeneration goes through the same channel and files the
# result under the requester's name. The in-app chat was removed in HUD-136.

def _ops(value):
    old = os.environ.get("OPERATORS")
    try:
        if value:
            os.environ["OPERATORS"] = value
        else:
            os.environ.pop("OPERATORS", None)
        return AuthConfig.from_env()
    finally:
        if old is None:
            os.environ.pop("OPERATORS", None)
        else:
            os.environ["OPERATORS"] = old


def test_an_unset_operator_list_admits_nobody():
    assert _ops("").is_operator("alice@example.com") is False


def test_operators_are_matched_exactly():
    c = _ops("alice@example.com, alice@work.example")
    assert c.is_operator("alice@example.com") is True
    assert c.is_operator("ALICE@WORK.EXAMPLE") is True
    assert c.is_operator("bob@example.org") is False


def test_signing_in_is_not_operating():
    """The two lists are independent on purpose: being allowed through the
    front door must not imply being allowed to run prompts as the server."""
    old = os.environ.get("ALLOWED_USERS")
    try:
        os.environ["ALLOWED_USERS"] = "bob@example.org"
        c = _ops("")
        assert c.is_email_allowed("bob@example.org") is True
        assert c.is_operator("bob@example.org") is False
    finally:
        if old is None:
            os.environ.pop("ALLOWED_USERS", None)
        else:
            os.environ["ALLOWED_USERS"] = old


def test_open_signups_admits_strangers_even_with_existing_list():
    c = _config(ALLOWED_USERS="alice@example.com", OPEN_SIGNUPS="true")
    c.revoked_loader = lambda: set()
    assert c.is_email_allowed("stranger@gmail.com") is True
    assert c.is_email_allowed("alice@example.com") is True
    assert c.is_email_allowed("") is False
    assert "OPEN TO ANY GOOGLE ACCOUNT" in c.describe_access()
    assert "0 revoked" in c.describe_access()


def test_open_signups_blocks_revoked_addresses_and_forget_grants_refreshes():
    revoked = {"banned@example.com"}
    c = _config(ALLOWED_USERS="alice@example.com", OPEN_SIGNUPS="1")
    c.revoked_loader = lambda: set(revoked)
    assert c.is_email_allowed("BANNED@EXAMPLE.COM") is False
    assert c.is_email_allowed("newuser@gmail.com") is True
    assert "1 revoked" in c.describe_access()
    # Re-approving / unrevoking takes effect immediately after forget_grants().
    revoked.clear()
    c.forget_grants()
    assert c.is_email_allowed("banned@example.com") is True


def test_open_signups_fails_closed_when_revoked_table_unreadable():
    c = _config(ALLOWED_USERS="alice@example.com", OPEN_SIGNUPS="true")

    def boom():
        raise RuntimeError("db down")

    c.revoked_loader = boom
    assert c.is_email_allowed("stranger@gmail.com") is False
    assert c.is_email_allowed("alice@example.com") is True
    assert c.grants_unavailable() is True
    assert "unreadable" in c.describe_access()


def test_open_signups_keeps_stale_revoked_cache_and_forgets_on_reset():
    c = _config(ALLOWED_USERS="alice@example.com", OPEN_SIGNUPS="true")
    c.revoked_loader = lambda: {"banned@example.com"}
    assert c.is_email_allowed("banned@example.com") is False
    # Expire TTL and fail refresh: last good revoked set is preserved.
    c._revoked_at = 0.0
    c.revoked_loader = lambda: (_ for _ in ()).throw(RuntimeError("db down"))
    assert c.is_email_allowed("banned@example.com") is False
    assert c.is_email_allowed("ok@example.com") is True
    assert c.grants_unavailable() is False
    # forget_grants clears both _revoked and _revoked_failed_at.
    c.revoked_loader = lambda: set()
    c.forget_grants()
    assert c._revoked_failed_at < 0
    assert c.is_email_allowed("banned@example.com") is True


def test_load_access_grants_revoked_only_handles_reapproval():
    import contextlib
    from backend import database as DB
    from backend.auth import config as C

    seen_sql = []

    class FakeConn:
        def execute(self, sql, params=()):
            seen_sql.append(" ".join(sql.split()))

            class R:
                def fetchall(_):
                    return [
                        {"email": "live@example.com", "revoked_at": None},
                        {"email": "banned@example.com", "revoked_at": "2026-11-01T00:00:00Z"},
                        {"email": "reapproved@example.com", "revoked_at": "2026-10-01T00:00:00Z"},
                        {"email": "reapproved@example.com", "revoked_at": None},
                    ]
            return R()

    saved = DB.get_db_context
    DB.get_db_context = contextlib.contextmanager(lambda: (yield FakeConn()))
    try:
        out = C.load_access_grants(revoked_only=True)
        assert out == {"banned@example.com"}, out
        assert seen_sql == ["SELECT lower(email) AS email, revoked_at FROM access_grants"], seen_sql
    finally:
        DB.get_db_context = saved


def test_open_signups_rejects_agent_and_deleting_and_linked_revocation():
    from backend.auth import dependencies as D
    c = _config(ALLOWED_USERS="alice@example.com", OPEN_SIGNUPS="true")
    c.revoked_loader = lambda: {"alice@gmail.com"}
    assert c.is_email_allowed("agent-daniel@agents.invalid") is False
    assert c.is_email_allowed("team@agents.invalid") is False
    c.block_addresses(["deleting@example.com"])
    assert c.is_email_allowed("deleting@example.com") is False
    c.unblock_addresses(["deleting@example.com"])
    assert c.is_email_allowed("deleting@example.com") is True

    # Linked-identity revocation in _admitted: revoking either canonical or
    # login_email refuses the person under OPEN_SIGNUPS (no OR bypass).
    saved = (D.auth_config.open_signups, D.auth_config.revoked_loader, D.auth_config.operators)
    try:
        D.auth_config.open_signups = True
        D.auth_config.operators = ["op@example.com"]
        D.auth_config.revoked_loader = lambda: {"alice@gmail.com"}
        D.auth_config.forget_grants()
        linked_user = D.User(email="alice@gmail.com", login_email="alice@work.com",
                             name="Alice", picture="", user_id=42)
        assert D._admitted(linked_user) is None, "canonical revoked must refuse linked login"
        rev_login = D.User(email="bob@gmail.com", login_email="alice@gmail.com",
                           name="Bob", picture="", user_id=43)
        assert D._admitted(rev_login) is None, "login_email revoked must refuse canonical"
        ok_user = D.User(email="carol@gmail.com", login_email="carol@work.com",
                         name="Carol", picture="", user_id=44)
        assert D._admitted(ok_user) is ok_user
        op_user = D.User(email="op@example.com", login_email="alice@gmail.com",
                         name="Op", picture="", user_id=1)
        assert D._admitted(op_user) is op_user
    finally:
        (D.auth_config.open_signups, D.auth_config.revoked_loader, D.auth_config.operators) = saved
        D.auth_config.forget_grants()


def test_open_signups_callback_refuses_agent_revoked_linked_and_unreadable():
    import asyncio
    import contextlib
    import json
    from datetime import datetime, timedelta, timezone
    from backend import database as DB
    from backend.auth.google_oauth import GoogleUser
    from backend.auth.dependencies import User
    from backend.routers import auth as A
    from backend.services import invites as INV
    from backend.utils import oauth_binding as OB

    nonce, state = OB.new_login()
    redeemed_calls = []
    inserted_users = []

    class FakeReq:
        def __init__(self):
            self.cookies = {OB.login_cookie(): nonce}
            self.headers = {"host": "example.com", "x-forwarded-proto": "https"}

            class _U:
                scheme = "https"
            self.url = _U()

    def make_db(params_dict):
        future = datetime.now(timezone.utc) + timedelta(minutes=5)

        class FakeConn:
            def execute(self, sql, params=()):
                q = " ".join(sql.split())
                if "INSERT INTO users" in q:
                    inserted_users.append(params)

                class R:
                    def fetchone(_):
                        if q.startswith("SELECT flow, params, expires_at FROM oauth_states"):
                            return {"flow": "google", "params": json.dumps(params_dict), "expires_at": future}
                        if q.startswith("DELETE FROM oauth_states"):
                            return {"state": state}
                        return None
                return R()

            def commit(self):
                pass

        return contextlib.contextmanager(lambda: (yield FakeConn()))

    saved = (
        DB.get_db_context, A.google_oauth.exchange_code, A.google_oauth.get_user_info,
        A.resolve_person, INV.redeem, A.auth_config.open_signups, A.auth_config.revoked_loader,
        A.auth_config.allowed_users, A.auth_config.operators,
    )
    try:
        async def fake_exchange(code):
            return {"access_token": "tok"}

        A.google_oauth.exchange_code = fake_exchange
        INV.redeem = lambda *a, **kw: redeemed_calls.append((a, kw)) or INV.Redeemed("granted")
        A.auth_config.open_signups = True
        A.auth_config.allowed_users = ["alice@example.com"]
        A.auth_config.operators = []

        # 1. Agent address refused
        async def agent_info(_):
            return GoogleUser(email="agent-daniel@agents.invalid", name="D", picture="", google_id="1")
        A.google_oauth.get_user_info = agent_info
        A.resolve_person = lambda email, **kw: User(email=email, name="", picture="", user_id=None)
        A.auth_config.revoked_loader = lambda: set()
        A.auth_config.forget_grants()
        DB.get_db_context = make_db({})
        resp = asyncio.run(A.callback(FakeReq(), code="c", state=state))
        assert resp.headers["location"].endswith("/login?error=unauthorized_email"), resp.headers["location"]
        assert not inserted_users

        # 2. Revoked address with an invite code: NOT redeemed, NOT sent to waitlist
        async def revoked_info(_):
            return GoogleUser(email="banned@example.com", name="B", picture="", google_id="2")
        A.google_oauth.get_user_info = revoked_info
        A.auth_config.revoked_loader = lambda: {"banned@example.com"}
        A.auth_config.forget_grants()
        DB.get_db_context = make_db({"invite": "ABCD2345"})
        resp = asyncio.run(A.callback(FakeReq(), code="c", state=state))
        assert resp.headers["location"].endswith("/login?error=unauthorized_email"), resp.headers["location"]
        assert not redeemed_calls, "revoked user must not redeem an invite under OPEN_SIGNUPS"
        assert not inserted_users

        # 3. Linked identity whose canonical email is revoked: refused
        async def linked_info(_):
            return GoogleUser(email="alice@work.com", name="A", picture="", google_id="3")
        A.google_oauth.get_user_info = linked_info
        A.resolve_person = lambda email, **kw: User(email="banned@example.com", login_email=email,
                                                    name="A", picture="", user_id=7)
        DB.get_db_context = make_db({})
        resp = asyncio.run(A.callback(FakeReq(), code="c", state=state))
        assert resp.headers["location"].endswith("/login?error=unauthorized_email"), resp.headers["location"]
        assert not inserted_users

        # 4. Unreadable access_grants under OPEN_SIGNUPS: fails closed with auth_failed
        async def stranger_info(_):
            return GoogleUser(email="stranger@gmail.com", name="S", picture="", google_id="4")
        A.google_oauth.get_user_info = stranger_info
        A.resolve_person = lambda email, **kw: User(email=email, name="", picture="", user_id=None)
        A.auth_config.revoked_loader = lambda: (_ for _ in ()).throw(RuntimeError("db down"))
        A.auth_config.forget_grants()
        DB.get_db_context = make_db({})
        resp = asyncio.run(A.callback(FakeReq(), code="c", state=state))
        assert resp.headers["location"].endswith("/login?error=auth_failed"), resp.headers["location"]
        assert not inserted_users
    finally:
        (
            DB.get_db_context, A.google_oauth.exchange_code, A.google_oauth.get_user_info,
            A.resolve_person, INV.redeem, A.auth_config.open_signups, A.auth_config.revoked_loader,
            A.auth_config.allowed_users, A.auth_config.operators,
        ) = saved
        A.auth_config.forget_grants()


def test_google_auth_url_drops_offline_and_forced_consent():
    from urllib.parse import parse_qs, urlsplit
    from backend.auth.google_oauth import GoogleOAuth
    g = GoogleOAuth()
    g.client_id = WEB_CLIENT
    g.redirect_uri = "https://example.com/api/auth/callback"
    q_default = parse_qs(urlsplit(g.get_authorization_url("st1", choose_account=False)).query)
    assert "access_type" not in q_default, q_default
    assert "prompt" not in q_default, q_default
    assert q_default["scope"] == ["openid email profile"]
    q_choose = parse_qs(urlsplit(g.get_authorization_url("st2", choose_account=True)).query)
    assert "access_type" not in q_choose, q_choose
    assert q_choose["prompt"] == ["select_account"], q_choose


def test_run_annotations_is_operator_only_and_dna_uploads_rate_limited():
    from backend.middleware import rate_limit as RL
    here = os.path.dirname(os.path.abspath(__file__))
    upload_src = open(os.path.join(here, "..", "routers", "upload.py"), encoding="utf-8").read()
    idx = upload_src.index("def run_annotations_manual(")
    assert "require_operator" in upload_src[idx:idx + 300]
    assert RL.LIMITS[("POST", "/api/upload/dna")] == RL.Limit(20, 3600)
    assert RL.LIMITS[("POST", "/api/upload/dna/chunked")] == RL.Limit(20, 3600)
    assert RL.USER_LIMITS[("POST", "/api/upload/dna")] == RL.Limit(10, 3600)
    assert RL.USER_LIMITS[("POST", "/api/upload/dna/chunked")] == RL.Limit(10, 3600)
    assert RL.USER_LIMITS[("POST", "/api/upload/jobs/retry")] == RL.Limit(10, 3600)


def test_the_shared_session_routes_are_operator_only():
    """Read the routers: these are the paths that reach the one session."""
    here = os.path.dirname(os.path.abspath(__file__))
    routers = os.path.join(here, "..", "routers")
    expect = {
        "assistant.py": ["async def ask(", "def assistant_login_start(",
                         "def assistant_login_complete("],
        "insights.py": ["def regenerate_insights("],
        "life_insights.py": ["def regenerate_life_insights("],
    }
    for filename, signatures in expect.items():
        src = open(os.path.join(routers, filename), encoding="utf-8").read()
        for sig in signatures:
            start = src.index(sig)
            window = src[start:start + 400]
            assert "require_operator" in window, f"{filename}:{sig} is not operator-only"
if __name__ == "__main__":
    sys.exit(_run())
