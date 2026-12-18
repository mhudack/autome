#!/usr/bin/env python3
"""Connection details never reach stdout/stderr through logging (HUD-111).

HUD-108 scrubbed Sentry events and three MCP log lines. What `fly logs`
shows went around it: uvicorn's traceback for an unhandled pool error, a
`logger.exception` anywhere, an uncaught exception in a thread, each printing
psycopg2's message, which names the host and user and can echo the
connection string or part of the password.

Checked here, with a fake DSN (known password, user, host, database):

  * logging configured the way production configures it (uvicorn's own
    dictConfig, then FastMCP's rich root handler, then basicConfig), a real
    psycopg2 connect failure logged with logger.exception, through
    uvicorn.error the way uvicorn logs an unhandled ASGI error, with the DSN
    as a %s arg, and backend.database's own pool creation failing: nothing
    on the stream names the password, user, host, database or DSN. The same
    run without install_log_scrubbing() does leak, so the check can see one;
  * an uncaught connect error in a thread and in the main thread prints
    scrubbed;
  * ordinary lines, the access log included, come out unchanged;
  * the filter never raises and never drops a record on odd input (bad
    args, a msg whose str() raises, dict args), leaves the original record
    alone, and scrub_text's fast path agrees with the full rules;
  * importing backend.main puts the filter on uvicorn's handlers;
  * sentry_options passes before_send_log only where sentry_sdk takes it.

`python backend/services/test_log_scrubbing.py`. No pytest.
"""

import json
import logging
import os
import random
import subprocess
import sys
import tempfile
import textwrap

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)

from backend.services import secret_scrub as S  # noqa: E402

PW = "Hud111-Fake-Pw-7q2x"
USER = "hud111user"
HOST = "hud111-secret-host.invalid"
DB = "hud111db"
# libpq resolves nothing for a hostaddr: the host name is only echoed back.
DSN_REFUSED = f"host={HOST} hostaddr=127.0.0.1 port=1 user={USER} password={PW} dbname={DB} connect_timeout=3"
DSN_URI = f"postgresql://{USER}:{PW}@{HOST}:5432/{DB}"
DSN_BAD_PCT = f"postgresql://{USER}:{PW}%zz@{HOST}:5432/{DB}"
DSN_ECHO = f"{HOST} {USER} {PW}"  # no '=': libpq echoes the string back

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {str(detail)[:600]}")
        failures.append(name)


def leaks(text: str) -> list:
    needles = [PW, USER, HOST, DB, "Hud111-Fake", "postgresql://" + USER]
    return [n for n in needles if n in text]


# Run in a child so its logging setup is the production one and nothing
# else's. Writes everything to stderr, which the parent reads.
CHILD = textwrap.dedent(r'''
    import logging, os, sys, threading
    sys.path.insert(0, os.environ["HUD111_ROOT"])
    import psycopg2

    # 1. uvicorn configures logging before it imports the app (Config()).
    import uvicorn.config
    uvicorn.config.Config(app="backend.main:app")
    # 2. Importing the MCP server creates FastMCP(), whose basicConfig puts
    #    a rich handler (rich tracebacks) on the root.
    from mcp.server.fastmcp import FastMCP
    FastMCP("hud111")
    # 3. backend.main's startup basicConfig: a no-op once the root has one.
    logging.basicConfig(level=logging.INFO)

    install = os.environ.get("HUD111_INSTALL") == "1"
    if install:
        from backend.services.secret_scrub import install_log_scrubbing
        install_log_scrubbing()

    app_log = logging.getLogger("backend.database")
    uv_err = logging.getLogger("uvicorn.error")
    access = logging.getLogger("uvicorn.access")

    dsns = [os.environ["DSN_REFUSED"], os.environ["DSN_URI_REFUSED"],
            os.environ["DSN_BAD_PCT"], os.environ["DSN_ECHO"]]
    for dsn in dsns:
        try:
            psycopg2.connect(dsn)
        except Exception as e:
            app_log.exception("pool creation failed")
            uv_err.error("Exception in ASGI application\n", exc_info=e)
            app_log.error("connect failed: %s", e)
            app_log.error(f"connect failed: {e}")
            if dsn != os.environ["DSN_ECHO"]:  # plain words, not a DSN
                app_log.warning("connecting to %s", dsn)

    # The real pool creation path: backend.database with a fake DSN.
    import backend.database as bdb
    bdb.DATABASE_URL = os.environ["DSN_REFUSED"]
    try:
        bdb._get_pool()
    except Exception as e:
        uv_err.error("Exception in ASGI application\n", exc_info=e)

    logging.getLogger("backend.main").info("ordinary %s line %d", "HUD111-MARK", 42)
    access.info('%s - "%s %s HTTP/%s" %d', "10.0.0.1:5000", "GET", "/api/oura/daily?start=2026-10-01", "1.1", 200)
    access.info('%s - "%s %s HTTP/%s" %d', "10.0.0.1:5000", "GET",
                "/x?next=" + os.environ["DSN_URI"], "1.1", 404)

    def worker():
        psycopg2.connect(os.environ["DSN_REFUSED"])
    t = threading.Thread(target=worker, name="hud111-thread")
    t.start(); t.join()
    sys.stderr.flush()
    psycopg2.connect(os.environ["DSN_REFUSED"])  # uncaught: sys.excepthook
''')


def run_child(install: bool) -> str:
    env = {**os.environ,
           "HUD111_ROOT": ROOT,
           "HUD111_INSTALL": "1" if install else "0",
           "DSN_REFUSED": DSN_REFUSED,
           "DSN_URI": DSN_URI,
           "DSN_URI_REFUSED": f"postgresql://{USER}:{PW}@127.0.0.1:1/{DB}?connect_timeout=3",
           "DSN_BAD_PCT": DSN_BAD_PCT,
           "DSN_ECHO": DSN_ECHO,
           # Wide, so rich can't wrap a value across lines and hide it.
           "COLUMNS": "1000",
           # Unrelated to the fake DSN, so the env backstop isn't what passes.
           "DATABASE_URL": "postgresql://unused:unused@127.0.0.1:1/unused"}
    proc = subprocess.run([sys.executable, "-c", CHILD], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=180)
    return proc.stdout + proc.stderr


def test_production_logging():
    print("production logging setup, real psycopg2 failures")
    raw = run_child(install=False)
    check("without the filter the same run leaks (the check can see one)", bool(leaks(raw)),
          raw[-800:])
    out = run_child(install=True)
    check("the run reached its end (thread and main-thread excepthooks)",
          "Exception in thread hud111-thread" in out and 'File "<string>", line' in out
          and "in <module>" in out, out[-1500:])
    # Per refused/URI DSN: logger.exception and uvicorn.error; plus the pool,
    # the thread and the main thread. The malformed DSNs are ProgrammingError.
    check("connect errors were logged", out.count("psycopg2.OperationalError") >= 7
          and out.count("psycopg2.ProgrammingError") >= 4, out[-1500:])
    check("a traceback keeps its file paths", "psycopg2/__init__.py\", line" in out, out[-1500:])
    check("pool creation's traceback was logged", "_get_pool" in out, out[-1500:])
    check("no password, user, host, database or DSN on the stream", not leaks(out),
          [(n, out[max(0, out.find(n) - 200):out.find(n) + 60]) for n in leaks(out)][:3])
    check("no logging errors", "--- Logging error ---" not in out, out[:1500])
    check("no line withheld", S.WITHHELD not in out, out[:1500])
    check("an ordinary line is unchanged", "ordinary HUD111-MARK line 42" in out, out[-1500:])
    check("an ordinary access line is unchanged",
          '10.0.0.1:5000 - "GET /api/oura/daily?start=2026-10-01 HTTP/1.1" 200' in out, out[-1500:])
    check("a scrubbed access line keeps its shape",
          '"GET /x?next=postgresql://[redacted] HTTP/1.1" 404' in out, out[-1500:])
    check("the failure kind survives", "Connection refused" in out or "connection to server" in out,
          out[-1500:])


# --- the filter on its own -------------------------------------------------

class _BadStr:
    def __str__(self):
        raise RuntimeError("no str")


def _record(msg, args=None, exc_info=None, name="t", stack_info=None):
    r = logging.LogRecord(name, logging.ERROR, __file__, 1, msg, args, exc_info)
    r.stack_info = stack_info
    return r


def _emit(record) -> str:
    """What a stdlib handler with the filter writes for `record`."""
    import io
    buf = io.StringIO()
    h = logging.StreamHandler(buf)
    h.setFormatter(logging.Formatter("%(levelname)s %(name)s %(message)s"))
    h.addFilter(S.SecretScrubFilter())
    h.handle(record)
    return buf.getvalue()


def test_filter_unit():
    print("SecretScrubFilter on odd records")
    f = S.SecretScrubFilter()
    ok = _record("hello %s", ("world",))
    check("a clean record passes as itself", f.filter(ok) is True)

    cases = {
        "non-str msg": _record({"a": 1}),
        "msg whose str() raises": _record(_BadStr()),
        "too few args": _record("%s %s", ("one",)),
        "wrong arg type": _record("%d", ("x",)),
        "dict args": _record("%(a)s", ({"a": DSN_URI},)),
        "exc_info=True": _record("x", None, True),
        "args not a tuple": _record("%s", DSN_URI),
        "None msg": _record(None),
    }
    for name, rec in cases.items():
        try:
            rv = f.filter(rec)
            raised = None
        except Exception as e:  # noqa: BLE001
            rv, raised = None, e
        check(f"{name}: doesn't raise", raised is None, raised)
        check(f"{name}: not dropped", rv is True or isinstance(rv, logging.LogRecord), rv)
        if isinstance(rv, logging.LogRecord):
            try:
                text = rv.getMessage()
            except Exception as e:  # noqa: BLE001
                text = f"getMessage raised {e!r}"
            check(f"{name}: no leak", not leaks(text), text)

    out = _emit(_record("%s %s", ("one",)))
    check("bad args print the placeholder, not the args", S.WITHHELD in out and "one" not in out, out)
    out = _emit(_record(_BadStr()))
    check("an unprintable msg prints the placeholder", S.WITHHELD in out, out)

    try:
        raise RuntimeError(f"could not connect to {DSN_URI}")
    except RuntimeError:
        exc = sys.exc_info()
    rec = _record("db down: %s", (DSN_URI,), exc, stack_info=f"Stack:\n  dsn={DSN_URI}")
    rv = f.filter(rec)
    check("a dirty record comes back as a copy", isinstance(rv, logging.LogRecord) and rv is not rec)
    check("the original keeps its exc_info (Sentry reads it after the handlers)",
          rec.exc_info is exc and rec.args == (DSN_URI,))
    check("the copy has no exc_info for a handler to render raw", rv.exc_info is None)
    out = _emit(rec)
    check("message, traceback and stack are scrubbed", not leaks(out) and "RuntimeError" in out
          and "Traceback" in out and "Stack:" in out, out)

    # A host in one arg, the error phrase quoted in another (security review).
    out = _emit(_record("%s %s", ('x "could not connect"', '"db.internal.example"')))
    check("a host in one arg goes when another arg holds the error",
          "db.internal.example" not in out, out)

    # The template quotes its args (security re-review): scrubbed whole.
    rec = _record('connection to server at "%s" (%s), port %d failed: %s',
                  ("db.internal.example", "fdaa::3", 5433, "timeout"))
    rendered = rec.getMessage()
    rv = f.filter(rec)
    check("a template that quotes its args is scrubbed as a whole line",
          isinstance(rv, logging.LogRecord) and rv.getMessage() == S.scrub_text(rendered)
          and "db.internal.example" not in rv.getMessage() and "5433" not in rv.getMessage(),
          rv.getMessage() if isinstance(rv, logging.LogRecord) else rv)

    # Anyone can put "fatal:" in a query string: the access line keeps its
    # five args and prints, and nothing goes to logging's error dump.
    import io
    from uvicorn.logging import AccessFormatter
    for path in ("/api/x?q=fatal:", "/api/x?q=pg_hba&r=connection%20to%20server"):
        buf = io.StringIO()
        h = logging.StreamHandler(buf)
        h.setFormatter(AccessFormatter('%(client_addr)s - "%(request_line)s" %(status_code)s',
                                       use_colors=False))
        h.addFilter(S.SecretScrubFilter())
        err = io.StringIO()
        old_err, sys.stderr = sys.stderr, err
        try:
            h.handle(_record('%s - "%s %s HTTP/%s" %d', ("1.2.3.4:5", "GET", path, "1.1", 200),
                             name="uvicorn.access"))
        finally:
            sys.stderr = old_err
        check(f"access line with {path!r} prints whole",
              buf.getvalue().startswith(f'1.2.3.4:5 - "GET {path} HTTP/1.1" 200'), buf.getvalue())
        check(f"…and no logging error for {path!r}", err.getvalue() == "", err.getvalue()[:300])
    # The backstop: an access line that can't be kept clean by its args
    # still has five args (redacted), never none.
    rec = _record('%s - "%s %s HTTP/%s" %d', ("1.2.3.4:5", "GET", "/x?a=" + DSN_URI, "1.1", 200),
                  name="uvicorn.access")
    rv = f.filter(rec)
    check("a dirty access record keeps five args", isinstance(rv, logging.LogRecord)
          and isinstance(rv.args, tuple) and len(rv.args) == 5 and not leaks(rv.getMessage()), rv)

    tb = ('Traceback (most recent call last):\n'
          '  File "/app/backend/database.py", line 12, in _get_pool\n'
          '    x()\n'
          f'psycopg2.OperationalError: connection to server at "{HOST}" (10.0.0.9), port 5432 failed\n'
          f'  File "{HOST}", line 1, in not a frame')
    out = S.scrub_lines(tb)
    check("scrub_lines keeps frame paths", '"/app/backend/database.py", line 12' in out, out)
    check("…and redacts the host, and a line only shaped like a frame", not leaks(out), out)
    out = _emit(_record("connect failed: %s", (RuntimeError(f'missing "=" after "{HOST}" in connection info string'),)))
    check("an exception as a %s arg is scrubbed as its str", not leaks(out) and "connect failed" in out, out)

    # Something inside scrubbing fails: the line is the placeholder, not raw.
    orig = S._scrub_record
    S._scrub_record = lambda r: 1 / 0
    try:
        rv = f.filter(_record("db %s", (DSN_URI,)))
    finally:
        S._scrub_record = orig
    check("a scrubber failure gives a WITHHELD record, not the raw one",
          isinstance(rv, logging.LogRecord) and rv.getMessage() == S.WITHHELD, rv)


def test_fast_path_matches_rules():
    print("scrub_text's fast path agrees with the rules")
    env = S._env_secrets()
    corpus = [
        DSN_URI, DSN_REFUSED, DSN_ECHO, "PASSWORD 'x'", "pwd=abc", "PGPASSWORD=abc",
        'connection to server at "h" (10.0.0.1), port 5432 failed',
        'FATAL:  role "x" does not exist', 'database "x" does not exist',
        'missing "=" after "a b" in connection info string', "invalid dsn: x",
        "no pg_hba.conf entry", "server closed the connection unexpectedly",
        "host=a user=b", "{'host': 'a', 'port': 5}", "ordinary line", "GET /api/x 200",
        "redis://u:p@h/0", "Host: x", "PORT=5", "SERVICE=x port=1",
    ]
    pieces = ["://", "@", "=", ":", " ", "'", '"', "pass", "word", "PASS", "WD", "p", "w", "d",
              "host", "HOST", "addr", "user", "USER", "port", "5432", "db", "name", "PG",
              "connection", "to server", "FATAL:", "role", "database", "dsn", "x", "1", "(", ")",
              "sslmode", "service", "could not", "connect", "translate", "pg_hba"]
    rng = random.Random(111)
    for _ in range(20000):
        corpus.append("".join(rng.choice(pieces) for _ in range(rng.randint(1, 9))))
    bad = [t for t in corpus if S.scrub_text(t) != S._apply_rules(t, env)]
    check("same output with and without the fast path", not bad, bad[:5])


def test_uri_scan_is_linear_and_keeps_redacting():
    """HUD-447: the URI rules are a scan from each "://", not a regex whose
    scheme run was retried from every word start (33 s on an 80 KB dotted
    path, reachable unauthenticated through the access log)."""
    print("URI rules: linear, and every URI shape still redacted")
    import re
    import time
    cases = {
        ".https://u:p@h": ".https://[redacted]",
        "postgres://u:p@h.example.com:5432/db": "postgres://[redacted]",
        "POSTGRESQL://u:p@h/db": "POSTGRESQL://[redacted]",
        "postgresql:///db?host=/tmp&password=pw1": "postgresql://[redacted]",
        "postgresql+psycopg://u:p@h/db": "postgresql+psycopg://[redacted]",
        "redis://:pw@cache.internal:6379/0": "redis://[redacted]",
        "https://user:tok@api.example.com/x": "https://[redacted]",
        "dsn=postgres://u@h/d rest": "dsn=postgres://[redacted] rest",
        "postgresql://user:pa'ss@host/db x": "postgresql://[redacted] x",
        "see https://example.com/x ok": "see https://example.com/x ok",
        "x_postgres://u:p@h": "x_postgres://[redacted]",
    }
    for text, want in cases.items():
        got = S._scrub_uris(text)
        check(f"{text!r}", got == want, got)
    # Whatever the old pair of regexes redacted, the scan redacts too.
    old_u = re.compile(r"\b([a-zA-Z][a-zA-Z0-9+.\-]*)://[^\s@]*@[^\s'\"<>]*")
    old_p = re.compile(r"\b(postgres(?:ql)?)://[^\s'\"<>]*", re.IGNORECASE)

    def old(t):
        t = old_p.sub(lambda m: f"{m.group(1)}://[redacted]", t)
        return old_u.sub(lambda m: f"{m.group(1)}://[redacted]", t)

    pieces = ["://", "@", " ", "a", ".", "b", "postgres", "PostgreSQL", "+", "1", "'", "/", "_", "-", ":", "x"]
    rng = random.Random(447)
    leaks = []
    for _ in range(30000):
        t = "".join(rng.choice(pieces) for _ in range(rng.randint(1, 10)))
        o = old(t)
        leaks += [t] if any(p and p not in o for p in S._scrub_uris(t).split("[redacted]")) else []
    check("nothing the old rules redacted survives the scan", not leaks, leaks[:5])
    for label, text in (("80 KB a.a.a…://", "a." * 40_000 + "://"),
                        ("80 KB of a://", "a://" * 20_000),
                        ("80 KB of x@ then a URI", "x@" * 40_000 + "https://h"),
                        ("80 KB of '@ inside one URI", "https://a" + "'@" * 40_000)):
        t = time.perf_counter()
        S.scrub_text(text)
        dt = time.perf_counter() - t
        # The quadratic version took 33 s on the first; 10 s leaves room for a
        # loaded ship gate (the full suite and pg-suite run side by side).
        check(f"{label} scrubs in {dt * 1000:.0f} ms (under 10 s)", dt < 10.0)


def test_main_installs():
    print("importing backend.main puts the filter on uvicorn's handlers")
    child = textwrap.dedent(r'''
        import json, logging, os, sys, threading
        import uvicorn.config
        uvicorn.config.Config(app="backend.main:app")
        import backend.main  # noqa: F401
        from backend.services.secret_scrub import SecretScrubFilter
        def has(h): return any(isinstance(f, SecretScrubFilter) for f in h.filters)
        names = ["", "uvicorn", "uvicorn.error", "uvicorn.access"]
        hs = [h for n in names for h in logging.getLogger(n).handlers]
        print(json.dumps({"handlers": len(hs), "all": all(has(h) for h in hs),
                          "last_resort": has(logging.lastResort),
                          "excepthook": sys.excepthook is not sys.__excepthook__,
                          "threading": threading.excepthook is not threading.__excepthook__}))
    ''')
    with tempfile.TemporaryDirectory() as tmp:
        path = [ROOT]
        try:
            import sentry_sdk  # noqa: F401
        except ImportError:  # not installed here; CI has the real one
            os.makedirs(os.path.join(tmp, "sentry_sdk"))
            with open(os.path.join(tmp, "sentry_sdk", "__init__.py"), "w") as fh:
                fh.write("def init(**kw):\n    pass\n")
            path.insert(0, tmp)
        if os.environ.get("PYTHONPATH"):
            path.append(os.environ["PYTHONPATH"])
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(path),
               "JWT_SECRET_KEY": os.environ.get("JWT_SECRET_KEY", "test-secret-hud111")}
        env.pop("SENTRY_DSN", None)
        proc = subprocess.run([sys.executable, "-c", child], cwd=ROOT, env=env,
                              capture_output=True, text=True, timeout=180)
    try:
        got = json.loads(proc.stdout.strip().splitlines()[-1])
    except Exception:  # noqa: BLE001
        check("backend.main imported", False, proc.stderr[-1500:])
        return
    check("uvicorn and root handlers found", got["handlers"] >= 3, got)
    check("every one has the filter", got["all"], got)
    check("logging's last resort has it", got["last_resort"], got)
    check("sys.excepthook scrubs", got["excepthook"], got)
    check("threading.excepthook scrubs", got["threading"], got)


def test_sentry_options():
    print("sentry_options and before_send_log")
    opts = S.sentry_options("https://public@sentry.example.invalid/1", "test")
    try:
        import inspect
        from sentry_sdk.consts import ClientConstructor
        accepts = "before_send_log" in inspect.signature(ClientConstructor.__init__).parameters
    except Exception:  # noqa: BLE001
        accepts = False
    check("before_send_log is passed exactly when sentry_sdk takes it",
          ("before_send_log" in opts) == accepts, (accepts, sorted(opts)))
    if "before_send_log" in opts:
        log = {"body": f"connect failed {DSN_URI}", "attributes": {"dsn": DSN_URI, "x": DSN_REFUSED}}
        check("…and it scrubs a log", not leaks(json.dumps(opts["before_send_log"](log, {}))))
    try:
        import sentry_sdk
        sentry_sdk.init(**opts)
        sentry_sdk.init()  # back to a disabled client
        check("sentry_sdk.init accepts the options", True)
    except ImportError:
        print("  (sentry_sdk not installed here; CI runs init with the real one)")
    except Exception as e:  # noqa: BLE001
        check("sentry_sdk.init accepts the options", False, repr(e))


def _run():
    test_filter_unit()
    test_fast_path_matches_rules()
    test_uri_scan_is_linear_and_keeps_redacting()
    test_sentry_options()
    test_main_installs()
    test_production_logging()
    if failures:
        print(f"\n{len(failures)} FAILED")
        sys.exit(1)
    print("\nall passed")


if __name__ == "__main__":
    _run()
