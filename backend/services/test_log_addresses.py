#!/usr/bin/env python3
"""Logs and telemetry refer to people by user id, never an address (HUD-443).

Two halves:

  * the guard: every logging call in backend/, mcp_server/, scripts/ and
    pipeline/ (logger.*, logging.*, `getLogger(...).warning(...)` chains, a
    local `log()`, print, sys.stderr.write, sentry_sdk.*, `set_user` and the
    other scope setters on any base, SystemExit's and sys.exit's message,
    warnings.warn) is parsed, and none may format
    `.email` or an email-named variable (`email`, `user_email`, `emails`,
    `row["email"]`, `recipient`, `reply_to`, `to_addr`). A name passed
    through to a function (`_person_id(args.email)`) is not formatting it and
    isn't flagged. ALLOWED names the few that are fine, each with a reason;
    an entry that no longer matches anything fails too, so the list can't rot;
  * the safety net: secret_scrub masks anything address-shaped as `[email]`
    in a rendered message, in its args, in an exception, in an access-log
    line (raw and `%40`-encoded, and any `email=` value) and in a Sentry
    event and breadcrumb; ordinary text is left alone.

What counts as an address (and what deliberately doesn't) is documented at
`mask_addresses` in secret_scrub.py: `foo@bar`, `pkg@1.2.10`, `@router.get`,
`x@y.c` and Unicode domains are left alone; `a@b.co1` is masked as
`[email]1`. A file the guard can't parse fails it.

`python backend/services/test_log_addresses.py`. No pytest.
"""

import ast
import io
import logging
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)

from backend.services import secret_scrub as S  # noqa: E402

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name}  {str(detail)[:300]}")
        failures.append(name)


# ---------------------------------------------------------------- the guard

SCAN_DIRS = ("backend", "mcp_server", "scripts", "pipeline")
SKIP_DIRS = {"node_modules", ".venv", "venv", "__pycache__", ".git", "frontend", "data"}

EMAILISH = re.compile(r"(?:^|_)e_?mails?(?:$|_)|recipient|reply_to|^to_addr", re.IGNORECASE)
# An email-named thing that isn't an address: a column or kind name, a count.
NOT_AN_ADDRESS = re.compile(r"_(?:col|cols|column|kind|kinds|count|counts|enabled|on|ok|sent|id|ids)$",
                            re.IGNORECASE)

LOG_METHODS = {"debug", "info", "warning", "warn", "error", "exception", "critical", "log", "fatal"}
LOG_FUNC = re.compile(r"(?:^|_)log(?:$|_)|^say$|^print$", re.IGNORECASE)
# Calls that render their argument rather than consume it.
TRANSPARENT = {"str", "repr", "format", "join", "lower", "upper", "strip", "sorted", "list", "set",
               "tuple", "dumps", "get"}

# (path relative to the repo, identifier) -> why it's fine. Near-empty on
# purpose: the answer to a hit is almost always to log the id instead.
ALLOWED = {
    ("backend/services/notify.py", "email"):
        "out['email'] is a count of emails queued for the notification, not an address",
}


def _ident(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) \
            and isinstance(node.slice.value, str):
        return node.slice.value
    return None


def _emailish(name):
    return bool(name) and bool(EMAILISH.search(name)) and not NOT_AN_ADDRESS.search(name)


def _rendered(node, out):
    """Every identifier in `node` whose value ends up in the text: not the
    arguments of a call that consumes them (`_person_id(email)`), but
    through str()/repr()/join/format/.get("email")."""
    if node is None:
        return
    name = _ident(node)
    if name is not None:
        out.append(name)
        if isinstance(node, ast.Subscript):
            _rendered(node.value, [])  # row["email"]: the key is the name
        return
    if isinstance(node, ast.Call):
        f = node.func
        fname = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None
        if fname in TRANSPARENT:
            if fname == "get" and node.args and isinstance(node.args[0], ast.Constant) \
                    and isinstance(node.args[0].value, str):
                out.append(node.args[0].value)
            for a in node.args:
                _rendered(a, out)
            for kw in node.keywords:
                _rendered(kw.value, out)
            if isinstance(f, ast.Attribute):
                _rendered(f.value, out)
        return
    for child in ast.iter_child_nodes(node):
        _rendered(child, out)


# Sentry's scope setters, on any base (sentry_sdk, a scope, an alias).
SENTRY_METHODS = {"set_user", "set_extra", "set_tag", "set_context", "add_breadcrumb", "capture_message"}


def _base_name(base):
    """The name a method is called on: `logger`, `self.log`, and for a
    `logging.getLogger(__name__).warning(...)` chain, `getLogger`."""
    if isinstance(base, ast.Name):
        return base.id
    if isinstance(base, ast.Attribute):
        return base.attr
    if isinstance(base, ast.Call):
        f = base.func
        return f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
    return ""


def _logging_call(call):
    f = call.func
    if isinstance(f, ast.Name):
        return bool(LOG_FUNC.search(f.id)) or f.id == "SystemExit"
    if isinstance(f, ast.Attribute):
        base = f.value
        bname = _base_name(base)
        if f.attr in LOG_METHODS and re.search(r"log", bname, re.IGNORECASE):
            return True
        if isinstance(base, ast.Name) and base.id == "sentry_sdk":
            return True
        if f.attr in SENTRY_METHODS:
            return True
        if f.attr == "write" and isinstance(base, ast.Attribute) and base.attr in ("stderr", "stdout"):
            return True
        if isinstance(base, ast.Name) and (base.id, f.attr) in (("sys", "exit"), ("warnings", "warn")):
            return True
    return False


def _source_files():
    for d in SCAN_DIRS:
        for dp, dn, fn in os.walk(os.path.join(ROOT, d)):
            dn[:] = [x for x in dn if x not in SKIP_DIRS]
            for f in fn:
                if f.endswith(".py") and not f.startswith("test_"):
                    yield os.path.join(dp, f)


def scan(path, text):
    """[(line, identifier)] for each logging call in `text` that formats an
    email-named value. A file that doesn't parse raises SyntaxError: a file
    the guard can't read is a failure, not a pass."""
    tree = ast.parse(text, filename=path)
    hits = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not _logging_call(node):
            continue
        names = []
        for a in node.args:
            _rendered(a, names)
        for kw in node.keywords:
            if kw.arg not in ("file", "flush", "exc_info", "stack_info", "stacklevel", "end", "sep"):
                _rendered(kw.value, names)
        for n in names:
            if _emailish(n):
                hits.append((node.lineno, n))
    return hits


def test_guard_catches_the_shapes():
    print("the guard recognizes the shapes it is meant to catch")
    # Each line the guard must flag ends in "# FLAG".
    flagged = """
import logging, sys, warnings, sentry_sdk
logger = logging.getLogger(__name__)
def f(user, email, row, owner_email, claims, recipient, scope):
    logger.info(f"user={user.email}")  # FLAG
    logger.info("import: %s", user.email)  # FLAG
    logger.warning(  # FLAG
        "multi %s %s",
        1,
        email,
    )
    logging.error("x %s" % row["email"])  # FLAG
    log(f"by {owner_email}")  # FLAG
    print("to " + str(claims.get("email")))  # FLAG
    sys.stderr.write(f"{email}\\n")  # FLAG
    sentry_sdk.set_user({"id": 1, "email": user.email})  # FLAG
    raise SystemExit(f"no user {email}")  # FLAG
    print(", ".join(r["user_email"] for r in rows))  # FLAG
    logger.info("{}".format(email))  # FLAG
    logging.getLogger(__name__).warning("posted by %s", user.email)  # FLAG
    logger.info("sent to %s", recipient)  # FLAG
    logger.info("x", extra={"who": user.email})  # FLAG
    sys.exit(f"no account for {email}")  # FLAG
    warnings.warn(f"odd address {email}")  # FLAG
    scope.set_user({"email": email})  # FLAG
"""
    want = [n for n, line in enumerate(flagged.split("\n"), start=1) if line.endswith("# FLAG")]
    hits = scan("x.py", flagged)
    lines = sorted({ln for ln, _ in hits})
    check("every flagged call is found, and nothing else", lines == want, (lines, want, hits))

    clean = """
import logging
logger = logging.getLogger(__name__)
def f(user, email, out, args):
    logger.info("user %s", user.user_id)
    print(run(_person_id(args.email)))
    logger.info("email=%d", out["email_count"])
    print(f"{table}.{email_col}: missing")
    send(to=email)
    logger.info("email: queued outbox=%s", 3)
"""
    check("ids, pass-through and email-named counts are left alone", scan("y.py", clean) == [],
          scan("y.py", clean))
    try:
        scan("z.py", "def broken(:\n")
        raised = False
    except SyntaxError:
        raised = True
    check("a file that doesn't parse raises, rather than passing as clean", raised)


def test_no_logging_call_formats_an_address():
    print("no logging call in the repo formats an address")
    found = {}
    unparseable = []
    for path in _source_files():
        rel = os.path.relpath(path, ROOT)
        try:
            text = open(path, encoding="utf-8").read()
        except (OSError, UnicodeDecodeError):
            continue
        try:
            hits = scan(rel, text)
        except SyntaxError as e:
            unparseable.append(f"{rel}: {e.msg} (line {e.lineno})")
            continue
        for ln, name in hits:
            found.setdefault((rel, name), []).append(ln)
    check("every file parses (one the guard can't read is a failure)", not unparseable, unparseable)
    bad = {k: v for k, v in found.items() if k not in ALLOWED}
    check("nothing outside the allowlist",
          not bad, "; ".join(f"{p}:{','.join(map(str, ls))} formats {n} (log the user id instead)"
                             for (p, n), ls in sorted(bad.items())))
    stale = [k for k in ALLOWED if k not in found]
    check("every allowlist entry still matches something (else remove it)", not stale, stale)
    check("every allowlist entry gives a reason", all(len(r) > 20 for r in ALLOWED.values()))


# ---------------------------------------------------------- the safety net

ADDR = "ann.example+tag@mail.example.com"


def test_mask_addresses():
    print("mask_addresses: what is and isn't an address")
    m = S.mask_addresses
    check("a plain address", m(f"user={ADDR} page=2") == "user=[email] page=2", m(f"user={ADDR}"))
    check("upper case and a long TLD", m("Bob@Example.Co.UK.") == "[email].")
    check("percent-encoded @", m("?email=ann%40example.com&x=1") == "?email=[email]&x=1")
    check("percent-encoded + and @", m("a%2Bb%40c.co") == "[email]")
    check("two in a row", m("a@b.co,c@d.org") == "[email],[email]")
    check("in quotes and angle brackets", m("'a@b.io' <c@d.dev>") == "'[email]' <[email]>")
    check("an apostrophe in the local part goes whole", m("for o'brien@x.com") == "for [email]", m("for o'brien@x.com"))
    check("RFC 5322 atom characters", m("a!#$*^{|}~b@x.org") == "[email]", m("a!#$*^{|}~b@x.org"))
    check("= & / and double quotes stay outside", m('k=a@b.co&u/c@d.co "e@f.co"') == 'k=[email]&u/[email] "[email]"')
    long_local = "z" * 100 + "@ex.com"
    check("no part of a local part past 64 characters is left", m(f" {long_local}") == " [email]", m(long_local))
    check("an address glued to a date", m("alice@example.com-2026-11-07") == "[email]-2026-11-07")
    check("an address glued to a digit (decided: masked, the digit stays)",
          m("alice@example.com1") == "[email]1" and m("a@b.co1") == "[email]1")
    check("twice-encoded @", m("q=ann%2540example.com") == "q=[email]", m("q=ann%2540example.com"))
    check("an IDNA TLD", m("x@y.xn--p1ai") == "[email]" and m("x@xn--e1afmkfd.xn--p1ai.") == "[email].")
    for keep in ("user 42", "foo@bar", "pkg@1.2.3", "pkg@1.2.10", "@router.get('/x')", "x@y.c", "no at sign here",
                 "email: outbox=12 kind=digest", "a @ b.com", "git@github", "ann@пример.рф", ""):
        check(f"left alone: {keep!r}", m(keep) == keep, m(keep))
    check("not a string: unchanged", m(None) is None and m(42) == 42)
    check("scrub_text masks too", S.scrub_text(f"hello {ADDR}") == "hello [email]")
    check("the URI rule still wins for userinfo",
          S.scrub_text("postgresql://u:p@db.example.com/x") == "postgresql://[redacted]")
    # One pattern for tests, a linear scan for the logs: they agree.
    corpus = [f"x {ADDR} y", "a%40b.co", "q@w.er.ty", "a@b", "..@..", "a@b.c0m", "@x.com", "x@-a.com",
              "a.b@c-d.e-f.gh", "z" * 70 + "@ex.com", "a@b.co@c.de", "pkg@1.2.10", "a@b.co1",
              "alice@example.com-2026-11-07", "o'brien@x.com", "'a@b.io'", "a%2540b.com", "x@y.xn--p1ai",
              "a!#$*^{|}~b@x.org", "k=a@b.co&u/c@d.co"]
    bad = [t for t in corpus if S.mask_addresses(t) != S._EMAIL.sub(S.EMAIL_MASK, t)]
    check("the linear scan agrees with the single pattern", not bad,
          [(t, S.mask_addresses(t), S._EMAIL.sub(S.EMAIL_MASK, t)) for t in bad])


def test_mask_is_cheap():
    print("masking is linear, not quadratic")
    import time
    for text in ("a" * 200_000 + "@", "a@" * 100_000, "a@" + "b." * 100_000, "x" * 500_000):
        t = time.perf_counter()
        S.mask_addresses(text)
        S.scrub_text(text)
        dt = time.perf_counter() - t
        # A budget a busy ship gate can't hit: about 0.4 s on a quiet box, and
        # the quadratic version took minutes at this size (HUD-447).
        check(f"{len(text):,} chars in {dt * 1000:.0f} ms", dt < 10.0)


def _stream_logger(name):
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.addFilter(S.SecretScrubFilter())
    lg = logging.getLogger(name)
    lg.handlers[:] = [handler]
    lg.propagate = False
    lg.setLevel(logging.DEBUG)
    return lg, buf


def test_filter_masks_records():
    print("the logging filter masks an address in the message, args and traceback")
    lg, buf = _stream_logger("hud443.test")
    lg.info(f"in the message {ADDR}")
    lg.info("in the args %s and %d", ADDR, 42)
    lg.warning("%s", {"to": ADDR})
    try:
        raise ValueError(f"no account for {ADDR}")
    except ValueError:
        lg.exception("lookup failed")
    lg.info("user %s posted to another person's SSE session", 42)
    out = buf.getvalue()
    check("no address anywhere in the output", "@mail.example.com" not in out and ADDR not in out, out)
    check("each line says [email]", out.count("[email]") == 4, out)
    check("ordinary lines pass unchanged", "user 42 posted to another person's SSE session" in out, out)
    check("numbers in args survive", "and 42" in out, out)


def test_filter_never_drops_or_raises():
    print("a record that can't be rendered still logs, never raises")

    class Boom:
        def __str__(self):
            raise RuntimeError("nope")

    lg, buf = _stream_logger("hud443.boom")
    try:
        lg.info("bad %s", Boom())
        lg.info("bad %d", "not a number")
        ok = True
    except Exception as e:  # noqa: BLE001
        ok = repr(e)
    check("nothing raised", ok is True, ok)
    # logging.raiseExceptions prints its own dump to stderr for bad args;
    # what matters is that our filter didn't drop the line or crash.
    out = buf.getvalue()
    check("a line was still written", S.WITHHELD in out, out)


def test_access_log():
    print("the access log masks addresses in the path and query")
    from backend.middleware.log_redaction import InviteRedactor, redact

    def line(path):
        rec = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
                                ("203.0.113.9:1234", "POST", path, "1.1", 200), None)
        InviteRedactor().filter(rec)
        return rec.getMessage()

    a = line("/api/insights/life/daily?email=alex%40example.com")
    check("an ?email= lookup, encoded", "example.com" not in a and "email=[redacted]" in a, a)
    b = line(f"/api/x?ref=hn&contact={ADDR}&page=2")
    check("a raw address in another param", ADDR not in b and "contact=[email]&page=2" in b, b)
    c = line("/api/admin/users/ann%40example.org/grants")
    check("an address in the path itself", "example.org" not in c and "/users/[email]/grants" in c, c)
    d = line("/api/x?email=ann")
    check("any email= value, address-shaped or not", "email=[redacted]" in d, d)
    for q in ("E-Mail", "user_email", "User-Email"):
        got = line(f"/api/x?{q}=ann&page=2")
        check(f"?{q}= is redacted too", f"?{q}=[redacted]&page=2" in got, got)
    f = line("/api/x?q=ann%40example%2Ecom")
    check("an address the raw path hides (an encoded dot) is found by decoding once",
          "example" not in f and "q=[email]" in f, f)
    h = redact("/x?q=alice%40example%2Ecom%0d%0aFAKE%1b[31m%E2%80%AE")
    check("decoding never writes control or bidi characters into the line",
          "example" not in h and "autome" not in h and not any(ord(ch) < 0x21 or ord(ch) > 0x7e for ch in h)
          and "%0D%0AFAKE%1B" in h, repr(h))
    g = line("/api/x?q=ann%2540example.com")
    check("a twice-encoded @", "example.com" not in g, g)
    e = line("/api/gratitude/history?a=1&t=2&user=42")
    check("an ordinary path is untouched", e.endswith('"POST /api/gratitude/history?a=1&t=2&user=42 HTTP/1.1" 200'), e)
    check("redact() on an invite path still works", redact("/?invite=X") == "/?invite=[redacted]")

    class Weird(logging.LogRecord):
        @property
        def args(self):
            raise RuntimeError("boom")

        @args.setter
        def args(self, v):
            pass

    try:
        kept = InviteRedactor().filter(Weird("uvicorn.access", logging.INFO, __file__, 1, "x", (), None))
    except Exception as ex:  # noqa: BLE001
        kept = repr(ex)
    check("the access filter never raises, never drops", kept is True, kept)

    # And through the handler-level scrubber, the way production writes it.
    lg, buf = _stream_logger("uvicorn.access")
    lg.info('%s - "%s %s HTTP/%s" %d', "203.0.113.9:1234", "GET", f"/x?who={ADDR}", "1.1", 200)
    out = buf.getvalue()
    check("the handler filter masks an access line too, keeping its shape",
          ADDR not in out and '"GET /x?who=[email] HTTP/1.1" 200' in out, out)


def test_sentry_event():
    print("Sentry's before_send and before_breadcrumb mask addresses")
    event = {
        "message": f"lookup for {ADDR}",
        "logentry": {"message": "lookup for %s", "params": [ADDR]},
        "exception": {"values": [{"type": "ValueError", "value": f"no user {ADDR}"}]},
        "request": {"url": "https://health.example.com/api/x", "query_string": "email=ann%40example.com"},
        "extra": {"email": "not-address-shaped", "note": f"cc {ADDR}", "count": 3},
        "user": {"id": "42"},
    }
    out = S.scrub_event(event)
    flat = repr(out)
    check("no address anywhere in the event", "example.com" not in flat.replace("health.example.com", ""), flat)
    check("an email-named key is filtered whatever its value", out["extra"]["email"] == "[Filtered]", out["extra"])
    check("the user id stays", out["user"] == {"id": "42"}, out["user"])
    check("numbers stay", out["extra"]["count"] == 3)
    check("ordinary text stays", out["request"]["url"] == "https://health.example.com/api/x", out["request"])
    crumb = S.scrub_event({"category": "log", "message": f"sent to {ADDR}", "data": {"recipient": ADDR}})
    check("a breadcrumb is masked", crumb["message"] == "sent to [email]" and crumb["data"]["recipient"] == "[Filtered]",
          crumb)
    opts = S.sentry_options("https://k@o.ingest.example.io/1", "test")
    check("sentry_options wires scrub_event to before_send and before_breadcrumb",
          opts["before_send"] is S.scrub_event and opts["before_breadcrumb"] is S.scrub_event)
    check("the Sentry DSN option itself is untouched", opts["dsn"] == "https://k@o.ingest.example.io/1")


def _run():
    test_guard_catches_the_shapes()
    test_no_logging_call_formats_an_address()
    test_mask_addresses()
    test_mask_is_cheap()
    test_filter_masks_records()
    test_filter_never_drops_or_raises()
    test_access_log()
    test_sentry_event()
    if failures:
        print(f"\n{len(failures)} FAILED")
        sys.exit(1)
    print("\nall passed")


if __name__ == "__main__":
    _run()
