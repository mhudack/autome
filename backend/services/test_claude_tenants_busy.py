#!/usr/bin/env python3
"""A full tenant broker is "try again", not a 500 (HUD-102, L5).

`python backend/services/test_claude_tenants_busy.py`. No root, no network.

The broker refuses a connection past its cap, or a request past its byte
budget, by writing {"error": "capacity"} and closing. The app was still
sending a large request at that moment, so it saw BrokenPipe or
ConnectionReset and raised a 500; and status() returned the refusal itself,
a dict with no `connected`, which callers read as "not connected" (and
account deletion read a refused disconnect as done).

These pin, against a fake broker on a real unix socket:
  * a refusal mid-send is TenantBusy("capacity");
  * a "capacity" reply to any op is TenantBusy, so status() never returns a
    reply without `connected` and disconnect() never looks done;
  * a run's own "busy" (this person has one going) is still TenantBusy("busy");
  * the account routes answer a busy broker with 503 and Retry-After.
"""

import os
import shutil
import socket
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://test@127.0.0.1:1/test")

failures: list[str] = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        failures.append(name)
        print(f"  FAIL {name} {detail}")


class FakeBroker:
    """Answers each connection with `reply` after reading `read_first`
    bytes (0: at once, without reading), then closes."""

    def __init__(self, reply: bytes, read_first: int = 0):
        self.tmp = tempfile.mkdtemp(prefix="tb", dir="/tmp")
        self.path = os.path.join(self.tmp, "b.sock")
        self.reply, self.read_first = reply, read_first
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(self.path)
        self.sock.listen(4)
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            try:
                got = 0
                while got < self.read_first:
                    chunk = c.recv(65536)
                    if not chunk:
                        break
                    got += len(chunk)
                if self.reply:
                    c.sendall(self.reply)
            except OSError:
                pass
            finally:
                c.close()

    def close(self):
        self.sock.close()
        shutil.rmtree(self.tmp, ignore_errors=True)


def _with(ct, broker, fn):
    saved = ct.BROKER_SOCKET
    ct.BROKER_SOCKET = broker.path
    try:
        return fn()
    finally:
        ct.BROKER_SOCKET = saved
        broker.close()


def test_refused_mid_send():
    from backend.services import claude_tenants as ct
    big = [{"type": "text", "text": "x" * (8 * 1024 * 1024)}]
    b = FakeBroker(b'{"ok": false, "error": "capacity"}\n')
    time.sleep(0.05)

    def go():
        try:
            ct.extract_sync(7, big, timeout_s=10)
            return None
        except Exception as e:
            return e
    err = _with(ct, b, go)
    check("a refusal while the request is still being sent is TenantBusy(capacity)",
          isinstance(err, ct.TenantBusy) and err.reason == "capacity", repr(err))


def test_capacity_reply_to_any_op():
    from backend.services import claude_tenants as ct
    for op, fn in (("status", lambda: ct.status(7)), ("disconnect", lambda: ct.disconnect(7)),
                   ("set_api_key", lambda: ct.set_api_key(7, "sk-ant-" + "a" * 40))):
        b = FakeBroker(b'{"ok": false, "error": "capacity"}\n', read_first=1)

        def go():
            try:
                return fn()
            except Exception as e:
                return e
        got = _with(ct, b, go)
        check(f"{op}: a capacity reply is TenantBusy, never a dict without `connected`",
              isinstance(got, ct.TenantBusy) and got.reason == "capacity", repr(got))


def test_run_busy_is_still_busy():
    from backend.services import claude_tenants as ct
    b = FakeBroker(b'{"ok": false, "error": "busy"}\n', read_first=1)

    def go():
        try:
            ct.extract_sync(7, [{"type": "text", "text": "hi"}], timeout_s=10)
        except Exception as e:
            return e
    err = _with(ct, b, go)
    check("a run's own busy stays TenantBusy(busy)",
          isinstance(err, ct.TenantBusy) and err.reason == "busy", repr(err))


def test_closed_without_reply_unchanged():
    from backend.services import claude_tenants as ct
    b = FakeBroker(b"", read_first=1)

    def go():
        try:
            ct.status(7)
        except Exception as e:
            return e
    err = _with(ct, b, go)
    check("a broker that closes without a word is still a run error, not busy",
          isinstance(err, ct.TenantRunError) and not isinstance(err, ct.TenantBusy), repr(err))


def test_status_ok_passes_through():
    from backend.services import claude_tenants as ct
    b = FakeBroker(b'{"connected": true, "method": "api_key", "state": "ok"}\n', read_first=1)
    got = _with(ct, b, lambda: ct.status(7))
    check("a normal status reply is returned as before", got.get("connected") is True, got)


def test_account_routes_answer_503():
    from fastapi import HTTPException
    from backend.routers import claude_account as ca
    from backend.services import claude_tenants as ct

    class U:
        user_id = 7

    saved = (ct.status, ct.set_api_key, ct.disconnect, ca.is_operator_user)

    def busy(*a, **k):
        raise ct.TenantBusy("capacity")
    ct.status = ct.set_api_key = ct.disconnect = busy
    ca.is_operator_user = lambda uid: False
    try:
        for name, call in (("status", lambda: ca.claude_status(U())),
                           ("api-key", lambda: ca.claude_api_key(ca.ApiKey(key="sk-ant-" + "a" * 40), U())),
                           ("disconnect", lambda: ca.claude_disconnect(U()))):
            try:
                call()
                check(f"/{name}: a busy broker is a 503", False, "no exception")
            except HTTPException as e:
                check(f"/{name}: a busy broker is a 503 with Retry-After",
                      e.status_code == 503 and (e.headers or {}).get("Retry-After"),
                      (e.status_code, e.detail))
    finally:
        ct.status, ct.set_api_key, ct.disconnect, ca.is_operator_user = saved


def _run():
    started = time.monotonic()
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        try:
            t()
        except Exception as e:
            check(t.__name__, False, f"{type(e).__name__}: {e}")
    print(f"\n{'FAILED: ' + ', '.join(failures) if failures else 'all passed'}"
          f" ({time.monotonic() - started:.1f}s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
