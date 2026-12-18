#!/usr/bin/env python3
"""Support and feedback, without a database (HUD-68).

`python backend/services/test_support.py`. The flows that need the real
schema (tenancy, grants, expiry, limits, drafts, deletion) are in
test_support_pg.py, which runs in CI's `rls` job. This file pins what can be
checked without one:

  V10  text: <script>, <img onerror>, an RTL override, NUL and 5,001
       characters are stripped or refused (S10)
  V11  screenshots: GPS EXIF gone; a decompression bomb, SVG, polyglot,
       HEIC without a decoder and 11 MB refused; 0600 / 0700 / O_EXCL (S13)
  V8   the email kinds: a sentinel message and health terms appear in no
       operator alert; extra keys and free-text values are refused (S15).
       The reply email carries the reply and the thread (HUD-118), never in
       the subject
  V6   operator routes depend on the 404 dependency, which answers 404 to the
       signed out, non-operators and an unset OPERATORS (S7)
  V9   the draft send route takes a cookie session only and checks origin (S12)
  S2   resolvers name explicit columns: no paths, raw JSON or secrets
  S1   six tables, owner-scoped, in the SQL tool's owned list and HUD-34's
       registry; screenshots in FILE_COLUMNS
  S11  no log line in the support code carries a message; refusals are codes
"""

from __future__ import annotations

import asyncio
import inspect
import io
import os
import re
import stat
import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "mcp_server"))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("JWT_SECRET_KEY", "support-unit")
os.environ.pop("FRONTEND_URL", None)
os.environ.pop("EMAIL_SITE_URL", None)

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

from PIL import Image  # noqa: E402

from backend.services import support as S  # noqa: E402
from backend.services import support_images as IMG  # noqa: E402
from backend.services import support_records as REC  # noqa: E402

failures: list[str] = []
SENTINEL = "SENTINEL-7f3a ferritin 12 not 120 BRCA1 metformin"
SIX = ("support_requests", "support_messages", "support_attachments", "support_grants",
       "support_access_log", "support_drafts")


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:300]}"))
    if not cond:
        failures.append(name)


def code_of(fn, *a, **kw):
    try:
        fn(*a, **kw)
        return None
    except S.SupportError as e:
        return e.code
    except IMG.ImageRefused as e:
        return e.code


# ─── V10: text ────────────────────────────────────────────────────────


def test_text_is_stripped_or_refused():
    c = S.clean_message
    check("<script> removed", c("hi <script>alert(1)</script> there") == "hi alert(1) there")
    out = c('look <img src=x onerror="alert(1)"> here')
    check("<img onerror> removed", "<" not in out and "onerror" not in out, out)
    check("tags can't reassemble", "<" not in c("<<b>script>alert(1)<</b>/script>"))
    check("RTL override removed", "‮" not in c("abc‮def"))
    check("zero-width and BOM removed", c("a​b﻿c") == "abc")
    check("NUL removed", c("a\x00b") == "ab")
    check("newlines and tabs kept", c("a\r\nb\tc") == "a\nb\tc")
    check("NFC applied", c("é") == "é")
    check("5,000 characters accepted", len(c("x" * 5000)) == 5000)
    check("5,001 characters refused", code_of(c, "x" * 5001) == "message_too_long")
    check("counted after normalization", len(c("<b>" * 10 + "x" * 5000)) == 5000)
    check("empty after stripping refused", code_of(c, "<p></p>​ ") == "message_empty")
    check("non-text refused", code_of(c, {"a": 1}) == "message_empty")


def test_metadata_is_exactly_the_listed_fields():
    m = S.clean_metadata({"app_version": "1.4.2", "app_commit": "FCBE326", "platform": "ios",
                          "platform_version": "iOS 26.0", "route_template": "/biomarkers/:id",
                          "url": "https://example.com/biomarkers/12?x", "email": "a@b.c"})
    check("only the five fields come through", set(m) == {"app_version", "app_commit", "platform",
                                                         "platform_version", "route_template"}, m)
    check("commit lowercased", m["app_commit"] == "fcbe326")
    rt = S.route_template
    check("a URL's ids become :id", rt("/blood-tests/42") == "/blood-tests/:id")
    check("a uuid becomes :id", rt("/support/drafts/3f2b9c1e-aaaa-bbbb-cccc-1234567890ab") == "/support/drafts/:id")
    check("query and fragment dropped", rt("/food?day=2026-08-14#x") == "/food")
    check("a template stays", rt("/biomarkers/:id") == "/biomarkers/:id")
    check("an rsID segment becomes :id", rt("/variants/rs429358") == "/variants/:id")
    check("an rsID without digits-first still goes", rt("/variants/RS7412") == "/variants/:id")
    check("a gene symbol with a digit becomes :id", rt("/genes/brca1") == "/genes/:id")
    check("an upper-case gene symbol becomes :id", rt("/genes/APOE") == "/genes/:id")
    check("a word with spaces or markup becomes :id", rt("/a b/<x>") == "/:id/:id")
    check("a digit anywhere in a segment becomes :id", rt("/mood/phq9") == "/mood/:id")
    check("a gene name in plain lowercase becomes :id", rt("/dna/gene/apoe") == "/dna/gene/:id")
    check("a biomarker name becomes :id", rt("/biomarkers/ferritin") == "/biomarkers/:id")
    check("an unknown word becomes :id", rt("/settings/alzheimers") == "/settings/:id")
    check("route words and :params stay", rt("/operator/support/:id") == "/operator/support/:id")
    import re as _re
    routes = (ROOT / "frontend" / "src" / "AppRoutes.tsx").read_text()
    words = {w for p in _re.findall(r"""path[=:]\s*['"]([^'"]+)['"]""", routes)
             for w in p.split("/") if w and not w.startswith(":") and "*" not in w}
    missing = sorted(words - S.ROUTE_WORDS)
    check("every literal word of the app's routes is in ROUTE_WORDS (else it is sent as :id)",
          not missing, missing)
    check("ROUTE_WORDS holds no gene, rsID or biomarker", not ({"apoe", "brca1", "ferritin", "rs429358"}
                                                                & S.ROUTE_WORDS))
    check("not a path is refused", code_of(rt, "https://evil.test/") == "bad_metadata")
    check("an unknown platform is refused", code_of(S.clean_metadata, {"platform": "android"}) == "bad_metadata")
    check("free text in a version is refused",
          code_of(S.clean_metadata, {"app_version": "1.0 my ferritin is 12"}) == "bad_metadata")


# ─── V11: screenshots ─────────────────────────────────────────────────


def _jpeg_with_gps() -> bytes:
    img = Image.new("RGB", (64, 48), (10, 120, 200))
    exif = Image.Exif()
    exif[0x8825] = {2: (51.0, 30.0, 0.0), 1: "N", 4: (0.0, 7.0, 0.0), 3: "W"}
    exif[0x010F] = "SecretPhoneMaker"
    exif[0x0112] = 6   # rotate 90
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif.tobytes())
    return buf.getvalue()


def test_screenshots():
    raw = _jpeg_with_gps()
    check("the fixture really has GPS", b"SecretPhoneMaker" in raw)
    out = IMG.clean_screenshot(raw)
    back = Image.open(io.BytesIO(out.data))
    check("GPS EXIF gone", not back.getexif() and b"SecretPhoneMaker" not in out.data and b"Exif" not in out.data)
    check("orientation applied (64x48 rotated is 48x64)", (out.width, out.height) == (48, 64), (out.width, out.height))
    check("JPEG stays JPEG", out.content_type == "image/jpeg")

    png = io.BytesIO()
    from PIL import PngImagePlugin
    info = PngImagePlugin.PngInfo()
    info.add_text("Comment", SENTINEL)
    Image.new("RGBA", (10, 10), (0, 0, 0, 0)).save(png, format="PNG", pnginfo=info)
    out = IMG.clean_screenshot(png.getvalue())
    check("PNG text chunks gone", SENTINEL.encode() not in out.data and out.content_type == "image/png")

    poly = raw + b"<html><script>alert(1)</script></html>"
    out = IMG.clean_screenshot(poly)
    check("a polyglot comes out as only a picture", b"<html" not in out.data and b"script" not in out.data)

    check("SVG refused", code_of(IMG.clean_screenshot, b'<svg xmlns="http://www.w3.org/2000/svg"/>')
          == "unsupported_type")
    check("HTML with a .png name is still HTML", code_of(IMG.clean_screenshot, b"<html>") == "unsupported_type")
    check("11 MB refused", code_of(IMG.clean_screenshot, b"\x89PNG\r\n\x1a\n" + b"\0" * (11 * 1024 * 1024))
          == "too_large")
    heic = b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic" + b"\0" * 100
    check("HEIC without a decoder refused", IMG._heif_available() or
          code_of(IMG.clean_screenshot, heic) == "unsupported_type")
    for w, h, label in ((20000, 20000, "a side past 16,384"), (7000, 7000, "49M pixels")):
        bomb = io.BytesIO()
        Image.new("1", (w, h)).save(bomb, format="PNG")
        check(f"a decompression bomb ({label}, {len(bomb.getvalue()) // 1024} KB) refused",
              code_of(IMG.clean_screenshot, bomb.getvalue()) == "too_many_pixels")
    check("a truncated PNG is unreadable", code_of(IMG.clean_screenshot, png.getvalue()[:40]) == "unreadable")
    check("a PNG header on a JPEG body is refused",
          code_of(IMG.clean_screenshot, b"\x89PNG\r\n\x1a\n" + raw) in ("unreadable", "unsupported_type"))

    with tempfile.TemporaryDirectory() as d:
        target = Path(d) / "u" / "support"
        p = IMG.write_private(target, "x.png", b"data")
        check("file is 0600", stat.S_IMODE(p.stat().st_mode) == 0o600)
        check("folder is 0700", stat.S_IMODE(target.stat().st_mode) == 0o700)
        try:
            IMG.write_private(target, "x.png", b"again")
            check("O_EXCL: never over an existing file", False)
        except FileExistsError:
            check("O_EXCL: never over an existing file", p.read_bytes() == b"data")


# ─── V8: the two email kinds ──────────────────────────────────────────

HEALTH_TERMS = ("ferritin", "biomarker", "genotype", "variant", "blood", "lab ", "glucose", "apoe",
                "brca", "medication", "metformin", "diagnos", "result", "sentinel", "condition")


def test_email_kinds():
    from backend.services.mail import kinds as K
    from backend.services.mail import render as R
    op = R.render("support_request_operator",
                  {"request_id": 123, "user_id": 79, "kind_label": "Something's wrong"})
    check("operator alert subject, exactly", op.subject == "New support request #123 from user 79 (Something's wrong)",
          op.subject)
    rep = R.render("support_reply", {"request_id": 123})
    check("reply subject, exactly (HUD-118: one subject per request)", rep.subject == "Support request #123: new reply",
          rep.subject)
    check("reply notice says replies to the email don't reach the thread",
          "Replies to this email don't reach this thread." in rep.text)
    check("reply links to the thread", "https://example.com/support/123" in rep.text)
    check("alert links to the inbox", "https://example.com/operator/support/123" in op.text)
    for name, r in (("operator alert", op), ("reply", rep)):
        blob = (r.subject + r.text + r.html).lower()
        hits = [t for t in HEALTH_TERMS if t in blob]
        check(f"{name}: no health terms in subject, text or HTML", not hits, hits)
        check(f"{name}: no unsubscribe", "unsubscribe" not in blob)
    for kind, ctx in (("support_request_operator", {"request_id": 1, "user_id": 2, "kind_label": "Other",
                                                     "message": SENTINEL}),
                      ("support_reply", {"request_id": 1, "body": SENTINEL})):
        try:
            R.render(kind, ctx)
            check(f"{kind}: an extra key is refused", False)
        except ValueError:
            check(f"{kind}: an extra key is refused", True)
    for ctx, label in (({"request_id": SENTINEL}, "text as request_id"), ({"request_id": True}, "a bool"),
                       ({"request_id": 0}, "zero")):
        try:
            R.render("support_reply", ctx)
            check(f"support_reply refuses {label}", False)
        except ValueError:
            check(f"support_reply refuses {label}", True)
    try:
        R.render("support_request_operator", {"request_id": 1, "user_id": 2, "kind_label": SENTINEL})
        check("a kind label that isn't one of the four is refused", False)
    except ValueError:
        check("a kind label that isn't one of the four is refused", True)
    check("all are account notices (no category)",
          all(K.KINDS[k].category is None
              for k in ("support_request_operator", "support_reply", "support_reply_thread")))
    # HUD-118: a person who opted in gets the reply and the thread by
    # email. The operator alert still carries no text.
    t = K.KINDS["support_reply_thread"]
    check("thread kind takes exactly request_id, reply, thread",
          t.context_keys == frozenset({"request_id", "reply", "thread"}))
    check("thread kind is not retried after an unknown outcome", t.retry_unknown is False)
    tr = R.render("support_reply_thread", {"request_id": 9, "reply": f"{SENTINEL} reply", "thread": [
        {"author": "person", "created_at": "2026-10-01T09:00:00+00:00", "body": f"{SENTINEL} first"}]})
    check("thread email carries the reply and the earlier message",
          f"{SENTINEL} reply" in tr.text and f"{SENTINEL} first" in tr.text)
    check("but never in the subject", "SENTINEL" not in tr.subject and tr.subject == "Support request #9: new reply",
          tr.subject)
    check("thread email links to the thread", "https://example.com/support/9" in tr.text)
    check("thread email: no unsubscribe", "unsubscribe" not in (tr.text + tr.html).lower())
    sample = R.render("support_reply_thread", t.sample)
    blob = (sample.subject + sample.text + sample.html).lower()
    check("the preview sample is free of health terms", not [x for x in HEALTH_TERMS if x in blob],
          [x for x in HEALTH_TERMS if x in blob])
    for ctx, label in (({"request_id": 1, "reply": "x", "thread": [], "body": "x"}, "an extra key"),
                       ({"request_id": 1, "reply": "", "thread": []}, "an empty reply"),
                       ({"request_id": 1, "reply": "x" * 5001, "thread": []}, "a 5,001-character reply"),
                       ({"request_id": 1, "reply": "x", "thread": "x"}, "a thread that isn't a list"),
                       ({"request_id": 1, "reply": "x", "thread": [
                           {"author": "admin", "created_at": "2026-10-01T09:00:00", "body": "x"}]}, "an unknown author"),
                       ({"request_id": 1, "reply": "x", "thread": [
                           {"author": "person", "created_at": "2026-10-01T09:00:00", "body": "x", "email": "e"}]},
                        "a message with an extra field")):
        try:
            R.render("support_reply_thread", ctx)
            check(f"support_reply_thread refuses {label}", False)
        except ValueError:
            check(f"support_reply_thread refuses {label}", True)
    check("the labels are the four kinds", set(K.SUPPORT_KIND_LABELS) == set(S.KINDS))


def test_enqueue_uses_the_kinds_with_their_dedupe_keys():
    src = inspect.getsource(S)
    check("alert deduped on support:new:{id}", 'f"support:new:{rid}"' in src)
    check("reply deduped on support:reply:{message_id}", "f\"support:reply:{row['id']}\"" in src)
    check("enqueue: the operator alert, and the reply kind chosen by the opt-in",
          set(re.findall(r'enqueue\(conn, ([a-z_"]+)', src)) == {'"support_request_operator"', "kind"})
    check("the reply kind is one of the two support reply kinds",
          'kind, ctx = "support_reply_thread"' in src and 'kind, ctx = "support_reply"' in src
          and "kind_for(conn, owner_id)" in src)
    check("push wording is fixed text",
          '"You have a reply to your support request"' in src and '"New support request"' in src)


def test_email_preference_route_gates_consent():
    """HUD-118: turning replies-in-full on is consent, so it takes the
    person's own app session (never an AI connector's token) and the wording
    version they were shown; turning it off takes any credential."""
    from backend.routers import support as RS
    from backend.services import support_email as SE
    src = inspect.getsource(RS.set_email_preference)
    check("on requires the owner's own credential", "via = await owner_credential(" in src
          and 'raise CodedHTTPException(403, "not_owner"' in src)
    check("a stale wording is a 409, not a consent", "stale_wording" in src and "409" in src)
    check("the body's enabled must be a bool", "isinstance(on, bool)" in src)
    check("GET returns the wording the page shows",
          set(inspect.signature(SE.status).parameters) == {"conn", "user_id"}
          and SE.CONSENT_WORDING == (
              "Email me replies in full, including my earlier messages in the thread. Anyone with "
              "access to my inbox can read them, and they pass through Autome's email "
              "provider. I can turn this off in Settings.")
          and SE.CONSENT_VERSION == "support-email-full-v2")
    _email_preference_csrf()
    check("set_enabled refuses any version but the current one",
          'if version != CONSENT_VERSION' in inspect.getsource(SE.set_enabled))


def _email_preference_csrf():
    """Turning it on from the web cookie takes the CSRF check (S12); from the
    iOS app's token it doesn't; turning it off takes neither; a credential
    that isn't the owner's app session can't turn it on."""
    from fastapi import HTTPException
    from backend.routers import support as RS
    calls = []
    saved = (RS.owner_credential, RS._with_conn)
    RS._with_conn = lambda fn, *a: calls.append(a) or {"enabled": a[1]}

    class Req:
        def __init__(self, headers):
            self.headers = headers
            self.base_url = "https://example.com/"
    good = {"origin": "https://example.com", "sec-fetch-site": "same-origin", "x-hh-confirm": "send"}
    user = types.SimpleNamespace(user_id=7)

    def put(via, headers, on=True):
        async def owner(*a):
            return via
        RS.owner_credential = owner
        try:
            asyncio.run(RS.set_email_preference(Req(headers), {"enabled": on, "version": "v"}, user, None, None))
            return "ok"
        except HTTPException as e:
            return getattr(e, "code", e.status_code)
    try:
        check("web cookie, no CSRF headers: refused", put("web", {}) == "csrf")
        check("web cookie, cross-site origin: refused",
              put("web", {**good, "origin": "https://evil.example"}) == "csrf")
        check("web cookie, no confirm header: refused",
              put("web", {k: v for k, v in good.items() if k != "x-hh-confirm"}) == "csrf")
        check("web cookie with the CSRF check: allowed", put("web", good) == "ok")
        check("iOS app token: allowed without browser headers", put("ios", {}) == "ok")
        check("not the owner's app session (an AI connector): refused", put(None, good) == "not_owner")
        n = len(calls)
        check("turning it off needs neither", put(None, {}, on=False) == "ok" and len(calls) == n + 1)
        check("only allowed requests reached the database", len(calls) == 3, calls)
    finally:
        RS.owner_credential, RS._with_conn = saved


# ─── V6 / S7: the operator routes ─────────────────────────────────────


def _app_routes():
    from backend.main import app  # noqa: F401
    from backend.test_route_auth import _dependency_names, all_api_routes
    return all_api_routes(), _dependency_names


def test_operator_routes_are_404_for_everyone_else():
    from fastapi import HTTPException
    from backend.auth import dependencies as DEP
    from backend.auth.config import auth_config
    routes, names = _app_routes()
    ops = [r for r in routes if r.path.startswith("/api/operator/support")]
    check("the inbox, thread, reply, update, granted and attachment routes exist", len(ops) == 6,
          [(r.path, r.methods) for r in ops])
    for r in ops:
        deps = names(r.dependant)
        check(f"{sorted(r.methods)} {r.path}: require_operator_hidden, not require_operator",
              "require_operator_hidden" in deps and "require_operator" not in deps, deps)
    granted = [r for r in ops if r.path.endswith("/granted")]
    params = [p.name for p in granted[0].dependant.query_params] if granted else ["?"]
    check("granted takes no table or id from the caller", granted and params == []
          and [p.name for p in granted[0].dependant.path_params] == ["request_id"], params)

    saved = list(auth_config.operators or [])
    op = DEP.User(email="op@x.test", name="", picture="", user_id=7)
    person = DEP.User(email="p@x.test", name="", picture="", user_id=8)

    from backend.routers import account as ACC
    from fastapi.security import HTTPAuthorizationCredentials
    native = {"tok-native"}
    saved_bearer = ACC._app_bearer
    ACC._app_bearer = lambda token, uid: token in native

    def status(cookie=None, bearer=None, token="tok-connector"):
        creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token) if bearer else None
        try:
            asyncio.run(DEP.require_operator_hidden(cookie, bearer, creds))
            return 200
        except HTTPException as e:
            return e.status_code
    try:
        auth_config.operators = ["op@x.test"]
        check("signed out: 404", status() == 404)
        check("a person: 404", status(person) == 404)
        check("a person's bearer token: 404", status(None, person) == 404)
        check("an operator's cookie session: through", status(op) == 200)
        check("an operator's iOS app token: through", status(None, op, "tok-native") == 200)
        check("an operator's OAuth connector or MCP token: 404", status(None, op, "tok-connector") == 404)
        check("a token for no person: 404",
              status(DEP.User(email="op@x.test", name="", picture="", user_id=None)) == 404)
        auth_config.operators = []
        check("OPERATORS unset: 404 for everyone", status(op) == 404)
    finally:
        auth_config.operators = saved
        ACC._app_bearer = saved_bearer
    from backend.routers.account import _app_bearer
    check("the native-token rule is account's: no jti or not native_app is refused",
          "native_app" in inspect.getsource(_app_bearer) and "payload.jti" in inspect.getsource(_app_bearer))


def test_person_routes_and_the_draft_send():
    routes, names = _app_routes()
    mine = [r for r in routes if r.path.startswith("/api/support/")]
    check("person routes exist", len(mine) >= 12, len(mine))
    for r in mine:
        deps = names(r.dependant)
        check(f"{sorted(r.methods)} {r.path} needs a session", deps & {"require_auth", "require_cookie_session"}, deps)
    writes = [r for r in mine if r.methods & {"POST"} and not r.path.endswith("/send")
              and not r.path.endswith("/reference")]
    check("sending, replying, attaching, granting and closing: five write routes", len(writes) == 5,
          [r.path for r in writes])
    for r in writes:
        check(f"POST {r.path}: the person's own app session, not a connector's token",
              "require_account_owner" in names(r.dependant))
    send = [r for r in mine if r.path.endswith("/send")]
    deps = names(send[0].dependant) if send else set()
    check("draft send: cookie session only, no bearer path",
          "require_cookie_session" in deps and "get_mcp_user" not in deps and "require_auth" not in deps, deps)


def test_csrf_check():
    from backend.routers.support import csrf_ok
    from backend.auth.config import auth_config

    class Req:
        def __init__(self, headers):
            self.headers = {k.lower(): v for k, v in headers.items()}
            self.base_url = "https://example.com/"
    saved = auth_config.frontend_url
    auth_config.frontend_url = "https://example.com"
    good = {"Origin": "https://example.com", "X-HH-Confirm": "send", "Sec-Fetch-Site": "same-origin"}
    try:
        check("our page passes", csrf_ok(Req(good)))
        check("no Origin is refused", not csrf_ok(Req({k: v for k, v in good.items() if k != "Origin"})))
        check("a foreign Origin is refused", not csrf_ok(Req({**good, "Origin": "https://evil.test"})))
        check("a look-alike Origin is refused", not csrf_ok(Req({**good, "Origin": "https://example.com.evil.test"})))
        check("Sec-Fetch-Site cross-site is refused", not csrf_ok(Req({**good, "Sec-Fetch-Site": "cross-site"})))
        check("no confirm header is refused", not csrf_ok(Req({k: v for k, v in good.items() if k != "X-HH-Confirm"})))
        check("the native app's origin is refused (it holds a bearer token)",
              not csrf_ok(Req({**good, "Origin": "capacitor://localhost"})))
    finally:
        auth_config.frontend_url = saved


# ─── S2: resolvers ────────────────────────────────────────────────────


def test_resolvers_name_safe_columns():
    from backend.services.account_data import _SECRET_COLUMN
    check("the issue's record list is covered", {"blood_test_results", "blood_test_reports", "variants",
                                                 "pharmcat_diplotypes", "food_log", "manual_workouts",
                                                 "dna_insights"} <= set(REC.REFERENCEABLE))
    check("the import scopes are exactly the three",
          set(REC.IMPORT_SCOPES) == {"upload_jobs", "nutrition_imports", "genome_sources"})
    src = inspect.getsource(REC)
    cols = set()
    for spec in REC.REFERENCEABLE.values():
        cols |= set(spec.columns)
    for m in re.finditer(r"_(?:[A-Z_]+)_COLUMNS = \(([^)]*)\)", src):
        cols |= set(re.findall(r'"([a-z_0-9]+)"', m.group(1)))
    bad = sorted(c for c in cols if _SECRET_COLUMN.search(c) or "path" in c or c in ("raw_json", "filename")
                 or c.endswith("_json") or c in ("coverage", "concordance", "marker_fingerprint", "sources",
                                                  "data_refs", "evidence"))
    check("no file path, raw JSON or secret column is returned", not bad, bad)
    check("no SELECT * in the resolvers", "select *" not in src.lower())
    joined = re.sub(r'"\s*\n\s*f?"', "", src)     # adjacent literals are one query
    queries = re.findall(r'"(SELECT [^"]+FROM (?:upload_jobs|nutrition_imports|genome_sources|'
                         r'blood_test_reports|food_log)\b[^"]*)"', joined)
    unscoped = [q for q in queries if "user_id = %s" not in q]
    check("every import query filters on the owner", len(queries) >= 8 and not unscoped, (len(queries), unscoped))
    check("a direct record query filters on the owner", "WHERE id = %s AND user_id = %s" in REC._select(
        REC.REFERENCEABLE["food_log"]))
    check("a parent-owned record query goes through the parent",
          "JOIN blood_test_reports p ON p.id = c.report_id WHERE c.id = %s AND p.user_id = %s"
          in REC._select(REC.REFERENCEABLE["blood_test_results"]))
    check("the genome import reader never selects variants",
          "variants" not in inspect.getsource(REC._read_genome_source).split('"""', 2)[2])
    for bad_id in ("1 OR 1=1", "1.0", 1.5, True, -3, 0, "", None, "9" * 30):
        check(f"id {bad_id!r} is not an id", code_of_rec(REC.parse_id, bad_id))
    check("masking is by table alone: every gated table, never a lookup",
          all(REC.reference_is_gated(t) == (REC.REFERENCEABLE[t].gate != "none") for t in REC.REFERENCEABLE)
          and list(inspect.signature(REC.reference_is_gated).parameters) == ["table"])
    check("a gated spec for every table SQL_GATED gates",
          all(REC.REFERENCEABLE[t].gate != "none" for t in REC.REFERENCEABLE
              if t in __import__("backend.services.disclosure", fromlist=["SQL_GATED"]).SQL_GATED))


def code_of_rec(fn, v):
    try:
        fn(v)
        return False
    except REC.RecordUnavailable:
        return True


def test_mcp_tool():
    from backend.routers import mcp as M
    desc = M.TOOL_DESCRIPTIONS["send_feedback"]
    check("send_feedback is registered", "send_feedback" in M.TOOLS)
    check("its description says confirmation is required and nothing is sent",
          "confirmation is required" in desc["description"].lower() and "not send" in desc["description"].lower())
    enum = desc["inputSchema"]["properties"]["record_table"]["enum"]
    check("its record_table enum is REFERENCEABLE", set(enum) == set(REC.REFERENCEABLE), enum)
    import dna_server as D
    src = inspect.getsource(D.send_feedback)
    check("the tool only drafts", "create_draft" in src and "send_draft" not in src and "create_request" not in src)


# ─── S1, S17: where the tables sit ────────────────────────────────────


def test_tables_are_registered():
    from backend.services import account_data as AD
    import dna_server as D
    mig = (ROOT / "backend" / "migrations" / "m182_support.py").read_text()
    for t in SIX:
        body = mig[mig.index(f"CREATE TABLE IF NOT EXISTS {t} ("):]
        body = body[:body.index('""")')]
        check(f"m182 creates {t} with the owner's user_id NOT NULL", re.search(r"\buser_id\s+INTEGER NOT NULL", body))
        check(f"{t} is in the SQL tool's owned list", t in D.reader_lists()["owned"])
        check(f"{t} is erased and exported by user_id", t in AD.BY_USER_ID and t not in AD.NOT_EXPORTED)
        check(f"{t} has a line in the export's dictionary", AD.describe(t) != AD.UNDESCRIBED)
    check("screenshots are in FILE_COLUMNS", AD.FILE_COLUMNS.get("support_attachments") == ("file_path",))
    check("operator-written rows carry author_operator_id",
          all("author_operator_id" in mig[mig.index(f"CREATE TABLE IF NOT EXISTS {t} ("):][:1500]
              for t in ("support_messages", "support_access_log")))
    check("at most one unrevoked grant per request", "ON support_grants (request_id) WHERE revoked_at IS NULL" in mig)
    check("request_deletion ends support grants", "UPDATE support_grants SET revoked_at" in
          inspect.getsource(AD.request_deletion))


# ─── S11: no text in logs or errors ──────────────────────────────────


def test_no_text_reaches_logs_or_errors():
    files = [ROOT / "backend" / "services" / f for f in ("support.py", "support_records.py", "support_images.py")]
    files.append(ROOT / "backend" / "routers" / "support.py")
    for f in files:
        src = f.read_text()
        for m in re.finditer(r"logger\.\w+\((.*)", src):
            line = m.group(1)
            check(f"{f.name}: log line carries no text ({line[:50]})",
                  not re.search(r"\b(body|message|text|msg|payload|data|row|e)\b(?!\.code)", line.split('"', 2)[-1]
                                if line.count('"') >= 2 else line), line)
        check(f"{f.name}: every rate limit says which limit", 'SupportError("rate_limited")' not in src)
        for code in re.findall(r'SupportError\("([a-z_]+)"\)', src):
            check(f"{f.name}: SupportError({code}) is a known code", code in S.SupportError.STATUS)
    from backend.routers.support import DETAIL
    check("every code has fixed copy", set(S.SupportError.STATUS) <= set(DETAIL))
    from backend.routers.support import LIMIT_DETAIL, _refuse
    for limit, words in (("requests", "You can send 10 requests in 24 hours. Try again later."),
                         ("messages", "You can send 50 messages in 24 hours. Try again later.")):
        try:
            _refuse(S.SupportError("rate_limited", limit))
        except Exception as e:  # noqa: BLE001
            check(f"rate limit copy for {limit}", getattr(e, "detail", None) == words and e.code == "rate_limited",
                  getattr(e, "detail", None))
    check("every limit has copy", set(LIMIT_DETAIL) == {"requests", "messages", "drafts"})
    check("no copy repeats a value", not any("{" in v for v in DETAIL.values()))
    from backend.services.secret_scrub import sentry_options
    o = sentry_options("https://x@o0.ingest.sentry.io/0", "test")
    check("Sentry keeps request bodies and locals off",
          o["max_request_body_size"] == "never" and o["include_local_variables"] is False)
    e = S.SupportError("rate_limited")
    check("a refusal's str is its code", str(e) == "rate_limited")


def test_preview():
    p = S.preview
    check("short text comes whole", p("my ferritin is wrong") == "my ferritin is wrong")
    long = "word " * 60
    out = p(long)
    check("long text cut on a word boundary with an ellipsis",
          out.endswith("…") and len(out) <= S.PREVIEW_CHARS + 1 and not out[:-1].endswith(" ")
          and out[:-1].split(" ")[-1] == "word", out)
    check("one long word is cut at the limit", len(p("x" * 300)) == S.PREVIEW_CHARS + 1)
    check("whitespace collapsed", p("a\n\n b\tc") == "a b c")
    check("nothing is no preview", p("") is None and p(None) is None)
    src = inspect.getsource(S)
    check("preview never reaches a log, email or push",
          not re.search(r"(logger\.\w+|enqueue|_push|_capture)\([^)]*preview", src))


def test_analytics_is_enums_only():
    seen, pushed = [], []
    saved = (S._capture, S._push, S._kick)
    S._capture = lambda did, ev, props: seen.append((ev, props))
    S._push = lambda uid, t, b, u: pushed.append((t, b, u))
    S._kick = lambda: None
    try:
        S._after_create(5, 9, "idea", "cmdk", [1], "p@x.test")
    finally:
        S._capture, S._push, S._kick = saved
    check("one event, kind and entry only", seen == [("support_request_sent", {"kind": "idea", "entry": "cmdk"})], seen)
    check("operator push names the number, the user id and the label",
          pushed == [("New support request", "New support request #5 from user 9 (An idea)", "/operator/support/5")],
          pushed)
    check("the entry enum is the issue's", S.ENTRIES == ("menu", "cmdk", "record", "mcp"))


def _run():
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                check(f"{name} raised", False, repr(e))
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
