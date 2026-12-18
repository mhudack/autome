#!/usr/bin/env python3
"""Database credentials never reach a log record or a Sentry event (HUD-108).

Two leaks this pins shut:

  * `_reader_for` logged a failed per-person SQL connection with
    `logger.exception`: a traceback whose frames hold the reader's DSN,
    password and all. With Sentry's logging integration an ERROR record is an
    event, and backend/main.py ran Sentry with local-variable capture on (the
    default), so `psycopg2.connect`'s `dsn` went with it. get_db() and the
    startup upkeep had the same shape, and psycopg2's own message names the
    host, address, port and user, sometimes the whole connection string.
  * Sentry itself: any unhandled connect error anywhere shipped its frames'
    locals and its message.

Checked here, with a fake DSN (known password, user, host, database):

  * a real psycopg2 connect failure through get_db(), `_reader_for` (both the
    admin connect and the reader's own) and `prepare_sql_readers` leaves a
    log record with no exc_info and none of the password, user, host,
    database or DSN, for a host that doesn't resolve, a refused port, a
    malformed URI and a keyword DSN libpq echoes back;
  * backend/main.py, imported with SENTRY_DSN set, calls sentry_sdk.init with
    include_local_variables off and a before_send that scrubs an event;
  * the scrubber strips the same values from a hand-built event: exception
    value, log message and params, breadcrumbs, frame vars, extra;
  * with the real sentry_sdk (installed in CI; required there), an event
    captured from a failed connect, an ERROR log record with exc_info and an
    INFO breadcrumb carry none of them through a capturing transport, and a
    route's 500 carries no request body (health data; security review).

`python mcp_server/test_db_credentials_not_logged.py`. No pytest.
"""

import re
import json
import logging
import os
import subprocess
import sys
import tempfile
import textwrap
from contextlib import contextmanager

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)
os.environ.setdefault("JWT_SECRET_KEY", "test-secret-hud108")

import psycopg2  # noqa: E402

import dna_server as D  # noqa: E402
from backend.services import secret_scrub as S  # noqa: E402
from backend.services import sql_reader  # noqa: E402

PW = "Hud108-Fake-Pw-9f3k"
USER = "hud108user"
HOST = "hud108-secret-host.invalid"
DB = "hud108db"
DSN_DNS = f"postgresql://{USER}:{PW}@{HOST}:5432/{DB}"
DSN_REFUSED = f"postgresql://{USER}:{PW}@127.0.0.1:1/{DB}"
DSN_BAD_PORT = f"postgresql://{USER}:{PW}@{HOST}:notaport/{DB}"
DSN_KEYWORD = f"host={HOST} user={USER} password={PW} dbname={DB} sslmode"
READER_PW = sql_reader._password(7)

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {str(detail)[:400]}")
        failures.append(name)


def leaks(text: str, extra=()) -> list:
    """The secret-shaped values found in `text`."""
    needles = [PW, USER, HOST, DB, "127.0.0.1", "postgresql://" + USER, READER_PW, *extra]
    found = [n for n in needles if n and n in text]
    # Not a bare "5432": that also matches inside an event id or a hash.
    if re.search(r"(?<![0-9a-fA-F])5432(?![0-9a-fA-F])", text):
        found.append("5432")
    return found


class Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)


@contextmanager
def captured(dsn: str):
    """Logs from the MCP server's logger, with D.DATABASE_URL = dsn and the
    process on Fly (so get_db raises rather than falls back)."""
    cap = Capture()
    log = logging.getLogger(D.__name__)
    saved = (D.DATABASE_URL, D._pg_conn, log.level, log.propagate, os.environ.get("FLY_APP_NAME"))
    log.addHandler(cap)
    log.setLevel(logging.DEBUG)
    log.propagate = False
    D.DATABASE_URL, D._pg_conn = dsn, None
    os.environ["FLY_APP_NAME"] = "autome-app-test"
    try:
        yield cap.records
    finally:
        log.removeHandler(cap)
        D.DATABASE_URL, D._pg_conn = saved[0], saved[1]
        log.setLevel(saved[2])
        log.propagate = saved[3]
        if saved[4] is None:
            os.environ.pop("FLY_APP_NAME", None)
        else:
            os.environ["FLY_APP_NAME"] = saved[4]


def _check_records(label, records, raised):
    errors = [r for r in records if r.levelno >= logging.ERROR]
    check(f"{label}: logged an error", len(errors) >= 1, [r.getMessage() for r in records])
    check(f"{label}: no record has exc_info (no frames, no locals)",
          all(not r.exc_info for r in records), [r.getMessage() for r in records if r.exc_info])
    text = "\n".join(r.getMessage() for r in records) + "\n" + "\n".join(repr(r.args) for r in records)
    check(f"{label}: no password, user, host, database or DSN in the records", not leaks(text),
          f"{leaks(text)} in {text!r}")
    check(f"{label}: the error says what kind of failure it was",
          any("Error" in r.getMessage() for r in errors), [r.getMessage() for r in errors])
    check(f"{label}: the raised error carries none of it either", not leaks(str(raised)), str(raised))


def test_logs():
    for label, dsn in (("unresolvable host", DSN_DNS), ("refused port", DSN_REFUSED),
                       ("malformed URI", DSN_BAD_PORT), ("keyword DSN", DSN_KEYWORD)):
        print(f"get_db, {label}")
        raised = None
        with captured(dsn) as records:
            try:
                D.get_db()
            except D.DatabaseUnavailable as e:
                raised = e
        check(f"get_db/{label}: raised DatabaseUnavailable", raised is not None)
        _check_records(f"get_db/{label}", records, raised)

    print("_reader_for, admin connect fails")
    raised = None
    with captured(DSN_DNS) as records:
        try:
            with D._reader_for(7):
                pass
        except D.SqlUnavailable as e:
            raised = e
    check("_reader_for/admin: raised SqlUnavailable", raised is not None)
    _check_records("_reader_for/admin", records, raised)

    print("_reader_for, the reader's own connect fails (its DSN holds the reader password)")
    saved = D._ensure_reader
    D._ensure_reader = lambda user_id: None
    raised = None
    try:
        with captured(DSN_DNS) as records:
            try:
                with D._reader_for(7):
                    pass
            except D.SqlUnavailable as e:
                raised = e
    finally:
        D._ensure_reader = saved
    check("_reader_for/reader: raised SqlUnavailable", raised is not None)
    _check_records("_reader_for/reader", records, raised)

    print("prepare_sql_readers, connect fails")
    with captured(DSN_DNS) as records:
        D.prepare_sql_readers()
    _check_records("prepare_sql_readers", records, "")


def _sample_event():
    try:
        psycopg2.connect(DSN_DNS)
        message = "unexpectedly connected"
    except psycopg2.Error as e:
        message = str(e)
    return {
        "message": f"connect failed for {DSN_DNS}",
        "logentry": {"message": "get_db: %s", "params": [DSN_KEYWORD, message]},
        "exception": {"values": [{
            "type": "OperationalError",
            "value": message,
            "stacktrace": {"frames": [{
                "function": "connect",
                "vars": {"dsn": DSN_DNS, "kwargs": {"password": PW}, "url": DSN_REFUSED},
            }]},
        }]},
        "breadcrumbs": {"values": [
            {"category": "db", "message": f"connecting to {DSN_REFUSED}"},
            {"category": "log", "message": 'connection to server at "127.0.0.1", port 1 failed'},
            {"category": "log", "message": f'password authentication failed for user "{USER}"'},
            {"category": "log", "message": f'missing "=" after "{DSN_KEYWORD}" in connection info string'},
        ]},
        "extra": {"DATABASE_URL": DSN_DNS, "note": f"password={PW} host={HOST}"},
    }


def test_scrubber():
    print("before_send scrubs a hand-built event")
    event = _sample_event()
    before = json.dumps(event)
    check("the sample event does carry the secrets (the test can see them)", leaks(before), before)
    out = S.scrub_event(event, {})
    after = json.dumps(out)
    check("…and the scrubbed one carries none", not leaks(after), f"{leaks(after)} in {after}")
    check("…but keeps the error type", "OperationalError" in after)
    check("ordinary text passes through unchanged",
          S.scrub_text("relation does not exist; 3 rows") == "relation does not exist; 3 rows")
    for crumb in event["breadcrumbs"]["values"]:
        c = S.scrub_event(dict(crumb), {})
        check(f"before_breadcrumb scrubs {crumb['message'][:30]!r}", not leaks(json.dumps(c)), c)

    print("message shapes from the security review")
    long_tail = "x" * 400
    shapes = {
        "percent-token echo": f'invalid dsn: invalid percent-encoded token: "{PW}%zz"',
        "pg_hba rejection": f'FATAL:  no pg_hba.conf entry for host "10.0.0.9", user "{USER}", database "{DB}", SSL off',
        "dict repr": f"{{'host': '{HOST}', 'password': '{PW}'}}",
        "JSON": f'{{"password": "{PW}"}}',
        "PGPASSWORD": f"PGPASSWORD={PW} psql",
        "paren in value": f"password=ab){PW}",
        "quote in URI password": f'postgresql://{USER}:ab"{PW}@{HOST}/x',
        "slash in other URI": f"redis://:pa/{PW}@cache.internal:6379",
        "IPv6 address": f'connection to server at "{HOST}" (fdaa:0:1::3), port 5433 failed',
        "keyword DSN": f"host='{HOST}' port=5432 user={USER} dbname={DB}",
        "SQL role statement": f"ALTER ROLE hh_reader_7 PASSWORD '{READER_PW}'",
    }
    for label, text in shapes.items():
        out = S.scrub_text(text)
        check(f"scrub_text: {label}", not leaks(out, ("fdaa:", "5433", "10.0.0.9")), f"{text!r} -> {out!r}")
    cut = S.describe_db_error(psycopg2.OperationalError(f"invalid dsn: {long_tail} password='{PW} and more"))
    check("describe_db_error scrubs before it truncates", PW[:8] not in cut, cut)
    for text in ('invalid input value "abc" for enum', 'relation "food_log" does not exist',
                 "user=bob asked for port 3 of 4"):
        check(f"ordinary text kept: {text!r}", S.scrub_text(text) == text, S.scrub_text(text))
    deep = {"a": None}
    node = deep
    for _ in range(60):
        node["a"] = {"a": f"password={PW}"}
        node = node["a"]
    check("past the depth limit it fails closed", PW not in json.dumps(S.scrub_event(deep)))

    print("the DATABASE_URL backstop")
    saved = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = f"postgresql://someone:Backstop-Pw-77x@backstop-host.example:5432/x"
    try:
        out = S.scrub_text("odd message mentioning Backstop-Pw-77x at backstop-host.example")
    finally:
        if saved is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = saved
    check("the process's own DATABASE_URL password and host are redacted verbatim",
          "Backstop-Pw-77x" not in out and "backstop-host.example" not in out, out)


FAKE_SENTRY = textwrap.dedent('''
    import json, os, sys
    def init(*args, **kw):
        bs = kw.get("before_send")
        sample = json.loads(os.environ["HUD108_SAMPLE_EVENT"])
        out = {
            "keys": sorted(kw),
            "include_local_variables": kw.get("include_local_variables", "unset"),
            "send_default_pii": kw.get("send_default_pii", "unset"),
            "max_request_body_size": kw.get("max_request_body_size", "unset"),
            "scrubbed": json.dumps(bs(sample, {})) if bs else None,
            "scrubbed_tx": (json.dumps(kw["before_send_transaction"](sample, {}))
                            if kw.get("before_send_transaction") else None),
        }
        with open(os.environ["HUD108_OUT"], "w") as f:
            json.dump(out, f)
        os._exit(0)
''')


def test_main_sentry_init():
    print("backend/main.py's sentry_sdk.init")
    with tempfile.TemporaryDirectory() as tmp:
        pkg = os.path.join(tmp, "sentry_sdk")
        os.makedirs(pkg)
        with open(os.path.join(pkg, "__init__.py"), "w") as f:
            f.write(FAKE_SENTRY)
        out_path = os.path.join(tmp, "out.json")
        env = {**os.environ,
               "PYTHONPATH": os.pathsep.join([tmp, ROOT]),
               "SENTRY_DSN": "https://public@sentry.example.invalid/1",
               "HUD108_OUT": out_path,
               "HUD108_SAMPLE_EVENT": json.dumps(_sample_event())}
        proc = subprocess.run([sys.executable, "-c", "import backend.main"], cwd=ROOT, env=env,
                              capture_output=True, text=True, timeout=120)
        if not os.path.exists(out_path):
            check("main.py called sentry_sdk.init", False, proc.stderr[-1500:])
            return
        with open(out_path) as f:
            got = json.load(f)
    check("include_local_variables is False", got["include_local_variables"] is False,
          got["include_local_variables"])
    check("send_default_pii is False", got["send_default_pii"] is False, got["send_default_pii"])
    check("max_request_body_size is never (no request bodies: health data)",
          got["max_request_body_size"] == "never", got["max_request_body_size"])
    check("a before_send is set", got["scrubbed"] is not None, got["keys"])
    if got["scrubbed"] is not None:
        check("…and it scrubs the sample event", not leaks(got["scrubbed"]), got["scrubbed"][:400])
    check("a before_send_transaction is set and scrubs",
          got["scrubbed_tx"] is not None and not leaks(got["scrubbed_tx"]), got["keys"])
    check("before_breadcrumb is set", "before_breadcrumb" in got["keys"], got["keys"])


def test_real_sentry():
    try:
        import sentry_sdk
        from sentry_sdk.transport import Transport
    except ImportError:
        if os.environ.get("CI"):
            check("sentry_sdk is installed in CI", False, "ImportError")
        else:
            print("real sentry_sdk round trip: sentry_sdk not installed here; CI runs it")
        return
    print(f"real sentry_sdk {sentry_sdk.VERSION} round trip, capturing transport")

    envelopes = []

    class CaptureTransport(Transport):
        def capture_envelope(self, envelope):
            envelopes.append(envelope)

    opts = S.sentry_options("https://public@sentry.example.invalid/1", "test")
    opts["traces_sample_rate"] = 0
    opts["profiles_sample_rate"] = 0
    sentry_sdk.init(transport=CaptureTransport(), **opts)
    root = logging.getLogger()
    saved_level = root.level
    root.setLevel(logging.INFO)
    log = logging.getLogger("hud108.test")
    try:
        def connect_like_the_app(dsn):
            database_url = dsn  # noqa: F841 - a local Sentry would have shipped
            log.info("connecting to %s", dsn)
            return psycopg2.connect(dsn)

        try:
            connect_like_the_app(DSN_DNS)
        except psycopg2.Error:
            sentry_sdk.capture_exception()
        # A second failure (Sentry dedupes the same exception), reported the
        # way the old _reader_for did: an ERROR record with its traceback.
        try:
            connect_like_the_app(DSN_REFUSED)
        except psycopg2.Error:
            log.error("connect failed for %s", DSN_KEYWORD, exc_info=True)
        sentry_sdk.flush(timeout=5)
    finally:
        root.setLevel(saved_level)
        client = sentry_sdk.get_client()
        client.close(timeout=2)

    # A 500 from a route that read a JSON body: the Starlette integration
    # attaches bodies whatever send_default_pii says, unless told never.
    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient
    sentry_sdk.init(transport=CaptureTransport(), **opts)
    app = FastAPI()

    @app.post("/api/food")
    async def food(req: Request):
        await req.json()
        raise RuntimeError("route failed")

    # Built at run time: Sentry ships source context lines, and a literal
    # here would be found in them rather than in the request body.
    note = "-".join(("HUD108", "HEALTH", "NOTE"))
    TestClient(app, raise_server_exceptions=False).post("/api/food", json={"note": f"{note} ldl 190 mg/dL"})
    sentry_sdk.flush(timeout=5)
    sentry_sdk.get_client().close(timeout=2)

    payloads = []
    for env in envelopes:
        for item in env.items:
            body = item.payload.get_bytes() if hasattr(item.payload, "get_bytes") else item.payload.bytes
            payloads.append(body.decode("utf-8", "replace"))
    text = "\n".join(payloads)
    check("events were captured", len(payloads) >= 3, len(payloads))
    check("the route's error was captured", "route failed" in text, len(payloads))
    i = text.find(note)
    check("no request body in any event", i < 0, text[max(0, i - 300):i + 50])
    check("a captured event names the error type", "OperationalError" in text, text[:300])
    check("no frame vars in any event", '"vars"' not in text, text[:600])
    check("no password, user, host, database or DSN in any event", not leaks(text),
          f"{leaks(text)}")


def _run():
    test_logs()
    test_scrubber()
    test_main_sentry_init()
    test_real_sentry()
    if failures:
        print(f"\n{len(failures)} FAILED")
        sys.exit(1)
    print("\nall passed")


if __name__ == "__main__":
    _run()
