#!/usr/bin/env python3
"""Push subscriptions, the notification ledger and email unsubscribe on a
real Postgres (HUD-320, m229).

Against a throwaway database bootstrapped from the code (every migration,
m229 included): the subscribe tenancy rule through the routes, the ledger's
claim-once, one prompt run end to end, the unsubscribe opt-out honored by
enqueue, and the account export and deletion of both new tables.

`NOTIFY_TEST_DATABASE_URL` names a superuser login on a local throwaway
cluster; it creates and drops one database, `hh_notify_test`. Unset under
./scripts/test.sh (FULLDNA_TEST_SUITE=1) it reports and exits 0; unset
anywhere else it fails.
"""

from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
import zipfile
from contextlib import contextmanager
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
sys.path.insert(0, str(ROOT))

URL = os.environ.get("NOTIFY_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs NOTIFY_TEST_DATABASE_URL; run in CI (tests.yml job 'rls')")
        sys.exit(0)
    print("FAIL: NOTIFY_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres.")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_notify_test"
_dsn = parse_dsn(URL)
if _dsn.get("host", "") not in ("localhost", "127.0.0.1", "::1") or \
        _dsn.get("hostaddr") not in (None, "127.0.0.1", "::1"):
    sys.exit("FAIL: NOTIFY_TEST_DATABASE_URL must be a local throwaway cluster.")
for _var in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
    if os.environ.get(_var):
        sys.exit(f"FAIL: {_var} is set; unset it so the URL alone decides where this connects.")
DB_URL = (f"postgresql://{_dsn.get('user', 'postgres')}"
          + (f":{_dsn['password']}" if _dsn.get("password") else "")
          + f"@{_dsn.get('host')}:{_dsn.get('port', '5432')}/{TEST_DB}")

TMP = Path(tempfile.mkdtemp(prefix="notify_pg_test_"))
os.environ["DATABASE_URL"] = DB_URL
os.environ.setdefault("JWT_SECRET_KEY", "notify-test")
os.environ["UPLOAD_DIR"] = str(TMP / "uploads")
os.environ["WIKI_IMAGES_DIR"] = str(TMP / "uploads" / "wiki-images")
os.environ["EMAIL_KICK"] = "0"

A_ID, B_ID = 3201, 3202
failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:400]}"))
    if not cond:
        failures.append(name)


def _admin():
    c = psycopg2.connect(URL)
    c.autocommit = True
    return c


def sql(q, params=None):
    c = psycopg2.connect(DB_URL)
    c.autocommit = True
    cur = c.cursor()
    cur.execute(q, params)
    out = cur.fetchall() if cur.description else None
    c.close()
    return out


@contextmanager
def conn_ctx():
    from backend.database import ConnectionWrapper
    raw = psycopg2.connect(DB_URL)

    class W(ConnectionWrapper):
        def close(self):
            raw.close()
    w = W(raw)
    try:
        yield w
    finally:
        w.close()


def _keys():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from backend.services.webpush import b64u
    k = ec.generate_private_key(ec.SECP256R1())
    return {"p256dh": b64u(k.public_key().public_bytes(serialization.Encoding.X962,
                                                       serialization.PublicFormat.UncompressedPoint)),
            "auth": b64u(os.urandom(16))}


def test_subscribe_tenancy_on_real_postgres():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import backend.routers.push as R
    from backend.auth.dependencies import User, require_auth
    who = [User(email="a@n.test", name="A", picture="", user_id=A_ID)]
    app = FastAPI()
    app.include_router(R.router)
    app.dependency_overrides[require_auth] = lambda: who[0]
    client = TestClient(app, raise_server_exceptions=False)
    ep = "https://fcm.googleapis.com/fcm/send/pg-test"
    ka, kb = _keys(), _keys()
    r = client.post("/api/push/web/subscribe", json={"endpoint": ep, "keys": ka})
    check("A subscribes", r.status_code == 200 and r.json() == {"status": "subscribed"}, r.text)
    who[0] = User(email="b@n.test", name="B", picture="", user_id=B_ID)
    r = client.post("/api/push/web/subscribe", json={"endpoint": ep, "keys": kb})
    check("B posting A's endpoint gets 409 {status: taken}",
          r.status_code == 409 and r.json() == {"status": "taken"}, (r.status_code, r.text))
    row = sql("SELECT user_id, p256dh FROM web_push_subscriptions WHERE endpoint = %s", (ep,))
    check("the row is still A's, with A's keys", row == [(A_ID, ka["p256dh"])], row)
    client.post("/api/push/web/unsubscribe", json={"endpoint": ep})
    check("B's unsubscribe leaves A's row", sql("SELECT count(*) FROM web_push_subscriptions WHERE endpoint = %s",
                                                (ep,))[0][0] == 1)
    # On 409 the browser drops its subscription (the push service now answers
    # 410 for A's endpoint) and subscribes again, getting a new endpoint.
    client.post("/api/push/web/subscribe", json={"endpoint": ep + "-b", "keys": kb})
    check("B has its own", sql("SELECT user_id FROM web_push_subscriptions WHERE endpoint = %s", (ep + "-b",)) == [(B_ID,)])
    _a_pushes_never_reach_b(ep, ep + "-b")
    r = client.post("/api/push/web/subscribe", json={"endpoint": "https://169.254.169.254/x", "keys": kb})
    check("an off-allowlist endpoint is 422 and not stored", r.status_code == 422
          and sql("SELECT count(*) FROM web_push_subscriptions WHERE endpoint LIKE 'https://169%%'")[0][0] == 0)


def _a_pushes_never_reach_b(a_ep, b_ep):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from backend.services import webpush as W
    key = ec.generate_private_key(ec.SECP256R1())
    os.environ["VAPID_PRIVATE_KEY"] = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption()).decode()
    os.environ["VAPID_PUBLIC_KEY"] = W.b64u(W._point(key.public_key()))
    os.environ["VAPID_SUBJECT"] = "mailto:alice@example.com"
    hits = []

    class Resp:
        def __init__(self, status):
            self.status_code = status

    class Client:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, headers=None, content=None):
            hits.append(url)
            return Resp(410 if url == a_ep else 201)   # the browser dropped A's subscription
    try:
        n_b = W.send_web_push(B_ID, "t", "b", "/x", get_conn=conn_ctx, client_factory=Client)
        check("B's pushes go to B's endpoint only", n_b == 1 and hits == [b_ep], hits)
        hits.clear()
        n_a = W.send_web_push(A_ID, "t", "b", "/x", get_conn=conn_ctx, client_factory=Client)
        check("A's push to the dropped endpoint delivers nothing and prunes it", n_a == 0
              and sql("SELECT count(*) FROM web_push_subscriptions WHERE endpoint = %s", (a_ep,))[0][0] == 0, hits)
        hits.clear()
        W.send_web_push(A_ID, "t", "b", "/x", get_conn=conn_ctx, client_factory=Client)
        check("…so A's next push reaches nothing on B's browser", hits == [], hits)
    finally:
        for v in ("VAPID_PRIVATE_KEY", "VAPID_PUBLIC_KEY", "VAPID_SUBJECT"):
            os.environ.pop(v, None)


def test_cap_of_ten_on_real_postgres():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import backend.routers.push as R
    from backend.auth.dependencies import User, require_auth
    app = FastAPI()
    app.include_router(R.router)
    app.dependency_overrides[require_auth] = lambda: User(email="b@n.test", name="B", picture="", user_id=B_ID)
    client = TestClient(app, raise_server_exceptions=False)
    for i in range(12):
        r = client.post("/api/push/web/subscribe",
                        json={"endpoint": f"https://fcm.googleapis.com/fcm/send/cap{i}", "keys": _keys()})
        check(f"subscribe {i}", r.status_code == 200, r.text)
    eps = sorted(r[0] for r in sql("SELECT endpoint FROM web_push_subscriptions WHERE user_id = %s", (B_ID,)))
    check("B keeps 10, the most recent", len(eps) == 10 and not any(e.endswith(("/cap0", "/cap1")) for e in eps), eps)
    sql("DELETE FROM web_push_subscriptions WHERE user_id = %s AND endpoint NOT LIKE '%%/cap11'", (B_ID,))


def test_ledger_claims_once():
    from backend.services import gratitude_prompts as GP
    day = date(2026, 9, 9)
    with conn_ctx() as c1, conn_ctx() as c2:
        first = GP.claim(c1, A_ID, day)
        c1.commit()
        second = GP.claim(c2, A_ID, day)
        c2.commit()
    check("the first claim wins, the second gets nothing", first is True and second is False, (first, second))


def test_one_run_end_to_end():
    from datetime import datetime, timezone
    from backend.services import gratitude_prompts as GP
    sql("INSERT INTO user_preferences (user_id, key, value) VALUES (%s, 'gratitude.enabled', 'true'::jsonb)", (A_ID,))
    sql("INSERT INTO user_preferences (user_id, key, value) VALUES (%s, 'gratitude.time', '\"08:00\"'::jsonb)", (A_ID,))
    calls = []

    sql("INSERT INTO user_preferences (user_id, key, value) VALUES (%s, 'gratitude.enabled', 'false'::jsonb)", (B_ID,))
    sql("INSERT INTO user_preferences (user_id, key, value) VALUES (%s, 'gratitude.time', '\"08:00\"'::jsonb)", (B_ID,))

    def fake_notify(user_id, kind, **kw):
        calls.append(user_id)
        return {"apns": 0, "web": 1, "email": False}
    now = datetime(2026, 9, 10, 7, 15, tzinfo=timezone.utc)   # 08:15 in London (BST)
    out = GP.run(get_conn=conn_ctx, now_utc=now, notify_fn=fake_notify)
    check("A is prompted once; B, with gratitude.enabled false at the same time, is not",
          calls == [A_ID] and out["sent"] == 1 and out["enabled"] == 1, (calls, out))
    check("the ledger row says web",
          sql("SELECT channels FROM notification_sends WHERE user_id = %s AND local_date = '2026-09-10'", (A_ID,))
          == [("web",)])
    GP.run(get_conn=conn_ctx, now_utc=now, notify_fn=fake_notify)
    check("a second run in the window sends nothing", calls == [A_ID], calls)
    sql("INSERT INTO gratitude_entries (user_id, entry_date, items) VALUES (%s, '2026-09-11', '[\"a\", \"\", \"\"]')",
        (A_ID,))
    GP.run(get_conn=conn_ctx, now_utc=datetime(2026, 9, 11, 7, 15, tzinfo=timezone.utc), notify_fn=fake_notify)
    check("a day already written is not prompted", calls == [A_ID], calls)


def test_overlapping_runs_send_once():
    """Two run() calls at once: the first has claimed but not committed when
    the second tries; the second's INSERT waits on the first's row and then
    finds it taken. Exactly one send."""
    import threading
    import time as _time
    from datetime import datetime, timezone
    from backend.services import gratitude_prompts as GP
    now = datetime(2026, 9, 12, 7, 15, tzinfo=timezone.utc)
    calls = []

    def fake_notify(user_id, kind, **kw):
        calls.append(user_id)
        return {"apns": 1, "web": 0, "email": False}

    class Slow:
        """The first run's connection: its first commit waits, so its claim is
        held uncommitted while the second run starts."""
        def __init__(self, c):
            self._c, self._first = c, True

        def __getattr__(self, name):
            return getattr(self._c, name)

        def commit(self):
            if self._first:
                self._first = False
                _time.sleep(1.5)
            return self._c.commit()

    @contextmanager
    def slow_ctx():
        with conn_ctx() as c:
            yield Slow(c)
    t = threading.Thread(target=lambda: GP.run(get_conn=slow_ctx, now_utc=now, notify_fn=fake_notify))
    t.start()
    _time.sleep(0.5)
    GP.run(get_conn=conn_ctx, now_utc=now, notify_fn=fake_notify)
    t.join(10)
    check("exactly one prompt", calls == [A_ID], calls)


def test_stored_zone_on_real_postgres():
    from datetime import datetime, timezone
    from backend.services import gratitude_prompts as GP
    from backend.services import time_zones as TZ
    with conn_ctx() as c:
        TZ.remember(c, A_ID, "America/Los_Angeles")
        TZ.remember(c, A_ID, "America/Los_Angeles")
        c.commit()
        check("stored once", sql("SELECT tz FROM user_time_zones WHERE user_id = %s", (A_ID,)) == [("America/Los_Angeles",)])
        check("read first", TZ.prompt_zone(c, A_ID, datetime(2026, 9, 13, tzinfo=timezone.utc)) == "America/Los_Angeles")
        check("B, with nothing, gets London", TZ.prompt_zone(c, B_ID, datetime(2026, 9, 13, tzinfo=timezone.utc))
              == "Europe/London")
    calls = []
    fake = lambda user_id, kind, **kw: calls.append(user_id) or {"apns": 1, "web": 0, "email": False}  # noqa: E731
    GP.run(get_conn=conn_ctx, now_utc=datetime(2026, 9, 13, 7, 15, tzinfo=timezone.utc), notify_fn=fake)
    check("not at 08:00 London", calls == [], calls)
    GP.run(get_conn=conn_ctx, now_utc=datetime(2026, 9, 13, 15, 15, tzinfo=timezone.utc), notify_fn=fake)
    check("at 08:00 Los Angeles (15:00 UTC)", calls == [A_ID], calls)


def test_unsubscribe_is_honored_by_enqueue():
    from backend.services.mail import enqueue
    from backend.services.mail import unsubscribe as U
    with conn_ctx() as c:
        U.record(c, "a@n.test", "reminders")
        U.record(c, "a@n.test", "reminders")
        c.commit()
    check("one opt-out row, with A's id",
          sql("SELECT user_id, category FROM email_preferences WHERE address = 'a@n.test'") == [(A_ID, "reminders")])
    with conn_ctx() as c:
        q = enqueue(c, "gratitude_prompt", "a@n.test", dedupe_key="gp-pg:1", user_id=A_ID)
        q2 = enqueue(c, "gratitude_prompt", "b@n.test", dedupe_key="gp-pg:2", user_id=B_ID)
        c.commit()
    check("A's reminder is written as suppressed; B's is pending",
          q.status == "suppressed" and q2.status == "pending", (q, q2))
    h = sql("SELECT headers FROM email_outbox WHERE dedupe_key = 'gp-pg:2'")[0][0]
    check("the stored headers carry one-click unsubscribe",
          h.get("List-Unsubscribe-Post") == "List-Unsubscribe=One-Click" and h["List-Unsubscribe"].startswith("<https://"), h)


def test_export_and_account_deletion():
    from backend.services import account_data as AD
    for t in ("web_push_subscriptions", "notification_sends"):
        check(f"{t} is in the delete list", t in AD.BY_USER_ID)
    check("subscriptions are credentials, not exported", "web_push_subscriptions" in AD.NOT_EXPORTED)
    with conn_ctx() as c:
        cat = AD.read_catalog(c)
        dest = TMP / "export.zip"
        AD.write_export(c, A_ID, str(dest), cat)
    names = zipfile.ZipFile(dest).namelist()
    check("export has the ledger and no subscriptions",
          "tables/notification_sends.csv" in names and "tables/web_push_subscriptions.csv" not in names, names[:8])
    with conn_ctx() as c:
        did = AD.request_deletion(c, A_ID)
    fx = AD.Effects(revoke_provider=lambda *a: "skipped", disconnect_tenant=lambda u: "ok",
                    drop_reader_role=lambda u: "ok", delete_analytics_person=lambda d: "ok",
                    refresh_views=lambda: {}, alert=lambda m: None, notify=False)
    AD.run_deletion(conn_ctx, did, fx)
    for t in ("web_push_subscriptions", "notification_sends", "user_time_zones"):
        check(f"deletion emptied A's {t}", sql(f"SELECT count(*) FROM {t} WHERE user_id = %s", (A_ID,))[0][0] == 0)
    check("…and left B's subscription", sql("SELECT count(*) FROM web_push_subscriptions WHERE user_id = %s",
                                             (B_ID,))[0][0] == 1)
    check("…and B's ledger", sql("SELECT count(*) FROM notification_sends WHERE user_id = %s", (B_ID,))[0][0] == 0
          and sql("SELECT count(*) FROM users WHERE id = %s", (B_ID,))[0][0] == 1)


def _run():
    c = _admin()
    c.cursor().execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    c.cursor().execute(f"CREATE DATABASE {TEST_DB}")
    c.close()
    try:
        from backend import database
        log = io.StringIO()
        with contextlib.redirect_stdout(log):
            database._get_pool()
        bad = [l for l in log.getvalue().splitlines() if "failed" in l.lower()]
        check("schema and every migration bootstrap, m229 included", not bad, bad)
        check("m229 is recorded", sql("SELECT count(*) FROM schema_migrations WHERE version = 229")[0][0] == 1)
        for uid, email in ((A_ID, "a@n.test"), (B_ID, "b@n.test")):
            sql("INSERT INTO users (id, email) VALUES (%s, %s)", (uid, email))
            sql("INSERT INTO user_identities (user_id, provider, email, is_primary) VALUES (%s, 'google', %s, TRUE)",
                (uid, email))
        for name, fn in list(globals().items()):
            if name.startswith("test_") and callable(fn):
                print(f"\n{name}")
                try:
                    fn()
                except Exception as e:  # noqa: BLE001
                    import traceback
                    traceback.print_exc()
                    check(f"{name} raised", False, repr(e))
    finally:
        try:
            from backend import database
            if database._pool is not None:
                database._pool.closeall()
                database._pool = None
        except Exception:  # noqa: BLE001
            pass
        try:
            c = _admin()
            c.cursor().execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
            c.close()
        except Exception as e:  # noqa: BLE001
            print(f"  (cleanup: {e})")
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
