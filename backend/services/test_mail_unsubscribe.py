#!/usr/bin/env python3
"""Email unsubscribe (HUD-320): the token, tampering, and the two routes.

    .venv/bin/python backend/services/test_mail_unsubscribe.py
"""

from __future__ import annotations

import hashlib
import hmac
import os
import sys
import types
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[2]
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.pop("FRONTEND_URL", None)
os.environ.pop("EMAIL_SITE_URL", None)
try:
    import sentry_sdk  # noqa: F401
except ImportError:  # pragma: no cover
    sys.modules["sentry_sdk"] = types.ModuleType("sentry_sdk")

from backend.auth.config import auth_config  # noqa: E402
from backend.services.mail import unsubscribe as U  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:300]}"))
    if not cond:
        failures.append(name)


@contextmanager
def secret(value):
    saved = auth_config.jwt_secret_key
    auth_config.jwt_secret_key = value
    try:
        yield
    finally:
        auth_config.jwt_secret_key = saved


def _q(link):
    return {k: v[0] for k, v in parse_qs(urlsplit(link).query).items()}


def test_token_round_trip_and_tampering():
    with secret("s3cret-A"):
        link = U.url("ann@example.com", "reminders")
        q = _q(link)
        check("the link is on our site's unsubscribe path",
              link.startswith("https://example.com/api/mail/unsubscribe?"), link)
        check("valid", U.verify(q["a"], q["c"], q["t"]) == "ann@example.com")
        check("the address isn't readable in the link", "ann@example.com" not in link and "ann%40" not in link)
        other = _q(U.url("bob@example.com", "reminders"))
        check("another address's token doesn't fit", U.verify(q["a"], "reminders", other["t"]) is None)
        check("swapping in another address fails", U.verify(other["a"], "reminders", q["t"]) is None)
        check("a flipped character fails", U.verify(q["a"], q["c"], q["t"][:-1] + ("A" if q["t"][-1] != "A" else "B")) is None)
        check("a truncated token fails", U.verify(q["a"], q["c"], q["t"][:20]) is None)
        check("an unknown category fails even with a matching MAC",
              U.verify(q["a"], "newsletter", U.token("ann@example.com", "newsletter")) is None)
        check("missing parts fail", U.verify(None, "reminders", q["t"]) is None and U.verify(q["a"], "reminders", "") is None)
        check("junk base64 fails, never raises", U.verify("%%%", "reminders", q["t"]) is None
              and U.verify("A" * 500, "reminders", q["t"]) is None)
        check("a non-normalized address can't be smuggled in",
              U.verify(U._b64(b"Ann@Example.com"), "reminders", U.token("Ann@Example.com", "reminders")) is None)
    with secret("s3cret-B"):
        check("a rotated secret voids old links", U.verify(q["a"], q["c"], q["t"]) is None)


def test_key_is_domain_separated():
    with secret("shared-secret"):
        t = U.token("ann@example.com", "reminders")
        naive = hmac.new(b"shared-secret", b"unsubscribe\x00ann@example.com\x00reminders", hashlib.sha256).digest()
        login_key = hashlib.sha256(b"hh-login-binding\x00shared-secret").digest()
        as_login = hmac.new(login_key, b"unsubscribe\x00ann@example.com\x00reminders", hashlib.sha256).digest()
        check("not a MAC under the raw secret", t != U._b64(naive))
        check("not a MAC under the sign-in binding key", t != U._b64(as_login))
        check("the key carries its own label", U._LABEL == b"hh-mail-unsubscribe\x00")


def test_tokens_never_expire():
    """CAN-SPAM: an unsubscribe must work for at least 30 days after the
    message. These have no time in them at all; pin that."""
    import inspect
    import time as _time
    with secret("s3cret-A"):
        q = _q(U.url("ann@example.com", "reminders"))
        saved = _time.time
        _time.time = lambda: saved() + 5 * 365 * 86400
        try:
            check("still valid five years on", U.verify(q["a"], q["c"], q["t"]) == "ann@example.com")
        finally:
            _time.time = saved
    for fn in (U.token, U.url, U.verify):
        src = inspect.getsource(fn)
        check(f"{fn.__name__}: no clock, no expiry", not any(w in src for w in ("time", "datetime", "exp", "now(")), src)


def test_access_log_redacts_the_link():
    import logging
    from backend.middleware.log_redaction import InviteRedactor
    with secret("s3cret-A"):
        link = U.url("ann@example.com", "reminders")
    path = link[len("https://example.com"):]
    q = _q(link)
    rec = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
                            ("203.0.113.9:1234", "POST", path, "1.1", 200), None)
    InviteRedactor().filter(rec)
    line = rec.getMessage()
    check("the access line keeps the path and category", "/api/mail/unsubscribe?" in line and "c=reminders" in line, line)
    check("…and drops the address and the token",
          q["a"] not in line and q["t"] not in line and line.count("[redacted]") == 2, line)
    other = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
                              ("203.0.113.9:1234", "GET", "/api/gratitude/history?a=1&t=2", "1.1", 200), None)
    InviteRedactor().filter(other)
    check("other paths' a= and t= are left alone", "a=1&t=2" in other.getMessage(), other.getMessage())


def test_every_category_has_page_copy():
    from backend.routers import email_admin as A
    check("each category has a question and a done line", set(U.categories()) <= set(A._COPY), A._COPY)


def test_headers_shape():
    h = U.headers("https://example.com/api/mail/unsubscribe?a=x&c=reminders&t=y")
    check("RFC 8058 one-click", h == {
        "List-Unsubscribe": "<https://example.com/api/mail/unsubscribe?a=x&c=reminders&t=y>",
        "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"}, h)


class _Cur:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row


class _DB:
    def __init__(self):
        self.prefs, self.commits = [], 0

    def execute(self, sql, params=()):
        q = " ".join(sql.split())
        if q.startswith("SELECT id FROM users WHERE lower(email) = %s"):
            return _Cur({"id": 7} if params[0] == "ann@example.com" else None)
        if q.startswith("INSERT INTO email_preferences"):
            assert "ON CONFLICT (address, category) DO NOTHING" in q
            if not any(p[1:3] == tuple(params[1:3]) for p in self.prefs):
                self.prefs.append(tuple(params))
            return _Cur(None)
        raise AssertionError(q)

    def commit(self):
        self.commits += 1


def test_routes():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import backend.database as DBM
    from backend.routers import email_admin as A
    db = _DB()

    @contextmanager
    def ctx():
        yield db
    app = FastAPI()
    app.include_router(A.router)
    client = TestClient(app, raise_server_exceptions=False)
    saved = DBM.get_db_context
    DBM.get_db_context = ctx
    try:
        with secret("route-secret"):
            link = U.url("ann@example.com", "reminders")
            path = link[len("https://example.com"):]
            g = client.get(path)
            check("GET shows a page with a POST form and changes nothing",
                  g.status_code == 200 and 'method="post"' in g.text and not db.prefs, g.text[:200])
            check("GET asks the PM's question", "Stop sending reminder emails to this address?" in g.text, g.text)
            check("GET page: CSP allows only a same-origin form post",
                  "form-action 'self'" in g.headers.get("content-security-policy", "")
                  and "default-src 'none'" in g.headers.get("content-security-policy", ""))
            p = client.post(path, content="List-Unsubscribe=One-Click",
                            headers={"content-type": "application/x-www-form-urlencoded"})
            check("one-click POST records the opt-out with the account's id",
                  p.status_code == 200 and db.prefs == [(7, "ann@example.com", "reminders", "one_click")]
                  and db.commits == 1, (p.status_code, db.prefs))
            check("done copy", "You won't get reminder emails from Autome. The gratitude journal stays on "
                               "until you turn it off in Settings." in __import__("html").unescape(p.text), p.text)
            p2 = client.post(path)
            check("a second POST is harmless", p2.status_code == 200 and len(db.prefs) == 1)
            bad = path[:-2] + ("xx" if not path.endswith("xx") else "yy")
            check("invalid copy", "This unsubscribe link isn't valid. Change your email settings in Settings, "
                                  "or reply to the email." in client.get(bad).text)
            check("a tampered token: 400, nothing recorded",
                  client.post(bad).status_code == 400 and client.get(bad).status_code == 400 and len(db.prefs) == 1)
            check("no token at all: 400", client.post("/api/mail/unsubscribe").status_code == 400)
            # A waitlist address with no account still unsubscribes.
            stranger = U.url("wait@example.com", "reminders")[len("https://example.com"):]
            client.post(stranger)
            check("an address with no account: recorded with no user id",
                  (None, "wait@example.com", "reminders", "one_click") in db.prefs, db.prefs)
    finally:
        DBM.get_db_context = saved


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
