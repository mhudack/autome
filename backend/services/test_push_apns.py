#!/usr/bin/env python3
"""services/push.send_push returns how many devices APNs accepted (HUD-320):
notify() falls back to email on 0, so the count is load-bearing. No network,
no database.

    .venv/bin/python backend/services/test_push_apns.py
"""

from __future__ import annotations

import os
import sys
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402

from backend.services import push as P  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:300]}"))
    if not cond:
        failures.append(name)


class _Resp:
    def __init__(self, status, reason=""):
        self.status_code = status
        self._reason = reason

    def json(self):
        return {"reason": self._reason} if self._reason else {}


class _Client:
    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    def __call__(self, *a, **k):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def post(self, url, headers=None, json=None):
        self.calls.append((url, headers, json))
        return self.answers.pop(0)


@contextmanager
def apns(tokens, answers, configured=True):
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    saved = (P._APNS_KEY, P._APNS_KEY_ID, P._APNS_TEAM_ID, P._device_tokens, P._delete_token, P.httpx.Client)
    deleted = []
    client = _Client(list(answers))
    P._APNS_KEY, P._APNS_KEY_ID, P._APNS_TEAM_ID = (pem, "ABCDEFGHIJ", "TEAMID1234") if configured else ("", "", "")
    P._token_cache.update(jwt=None, iat=0.0)
    P._device_tokens = lambda uid: list(tokens)
    P._delete_token = deleted.append
    P.httpx.Client = client
    try:
        yield client, deleted
    finally:
        P._APNS_KEY, P._APNS_KEY_ID, P._APNS_TEAM_ID, P._device_tokens, P._delete_token, P.httpx.Client = saved
        P._token_cache.update(jwt=None, iat=0.0)


def test_200_counts_one():
    with apns(["tok1"], [_Resp(200)]) as (client, deleted):
        n = P.send_push(7, "Gratitude", "Q?", {"url": "/gratitude"})
    check("200 → 1", n == 1, n)
    check("the url rides at the top level of the payload", client.calls[0][2].get("url") == "/gratitude")
    check("nothing pruned", deleted == [])


def test_410_counts_zero_and_prunes():
    with apns(["dead", "live"], [_Resp(410, "Unregistered"), _Resp(200)]) as (client, deleted):
        n = P.send_push(7, "t", "b")
    check("410 counts 0, 200 counts 1", n == 1, n)
    check("the 410 token is pruned", deleted == ["dead"], deleted)
    with apns(["bad"], [_Resp(400, "BadDeviceToken")]) as (client, deleted):
        check("BadDeviceToken: 0 and pruned", P.send_push(7, "t", "b") == 0 and deleted == ["bad"])
    with apns(["t"], [_Resp(500)]) as (client, deleted):
        check("a 500: 0, kept", P.send_push(7, "t", "b") == 0 and deleted == [])


def test_unconfigured_and_no_tokens():
    with apns(["tok1"], [_Resp(200)], configured=False) as (client, deleted):
        check("unconfigured → 0, no request", P.send_push(7, "t", "b") == 0 and client.calls == [])
    with apns([], []) as (client, deleted):
        check("no tokens → 0", P.send_push(7, "t", "b") == 0)
    saved = P._device_tokens

    def boom(uid):
        raise RuntimeError("db down")
    with apns(["x"], []):
        P._device_tokens = boom
        try:
            check("a token lookup failure → 0, not an exception", P.send_push(7, "t", "b") == 0)
        finally:
            P._device_tokens = saved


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
