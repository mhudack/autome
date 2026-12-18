#!/usr/bin/env python3
"""services/notify.py (HUD-320): push to every device and browser, email only
when nothing took it, never raise.

    .venv/bin/python backend/services/test_notify.py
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
os.environ["EMAIL_KICK"] = "0"

from backend.services import notify as N  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:300]}"))
    if not cond:
        failures.append(name)


def _rec(result, calls, label):
    def f(*a):
        calls.append((label, a))
        if isinstance(result, Exception):
            raise result
        return result
    return f


def _go(apns, web, email=True, kind="gratitude_prompt", **kw):
    calls = []
    out = N.notify(7, kind,
                   send_apns=_rec(apns, calls, "apns"), send_web=_rec(web, calls, "web"),
                   send_email=_rec(email, calls, "email"), **kw)
    return out, calls


def test_push_delivered_no_email():
    out, calls = _go(1, 2)
    check("counts both channels", out == {"apns": 1, "web": 2, "email": False}, out)
    check("no email when a push went", [c[0] for c in calls] == ["apns", "web"], calls)
    check("the url reaches both senders", all(c[1][3] == "/gratitude" for c in calls))
    out, calls = _go(0, 1)
    check("one browser is enough to skip email", out["email"] is False and len(calls) == 2)


def test_falls_back_to_email_when_nothing_delivered():
    out, calls = _go(0, 0, email_dedupe_key="gratitude_prompt:7:2026-10-20")
    check("email when no device took it", out == {"apns": 0, "web": 0, "email": True}, out)
    em = [c for c in calls if c[0] == "email"]
    check("with the kind and the caller's dedupe key, never the push text",
          em and em[0][1] == (7, "gratitude_prompt", None, "gratitude_prompt:7:2026-10-20"), em)
    out, calls = _go(RuntimeError("apns down"), RuntimeError("web down"))
    check("every send failing (raising) also falls back", out["email"] is True and out["apns"] == 0)
    em = [c for c in calls if c[0] == "email"]
    check("a default dedupe key is made when none is given", em and em[0][1][3].startswith("gratitude_prompt:7:"))
    saved = dict(N.KINDS)
    N.KINDS["test_push_only"] = N.PushKind("test_push_only", "T", "B", "/x")
    try:
        out, calls = _go(0, 0, kind="test_push_only")
        check("a kind with no email kind: no email", out["email"] is False and not [c for c in calls if c[0] == "email"])
    finally:
        N.KINDS.clear()
        N.KINDS.update(saved)


def test_never_raises():
    out, _ = _go(RuntimeError("a"), RuntimeError("b"), email=RuntimeError("c"))
    check("all three failing returns zeros", out == {"apns": 0, "web": 0, "email": False}, out)
    out, _ = _go(None, None, email=None)
    check("None from a sender counts as 0", out == {"apns": 0, "web": 0, "email": False}, out)


def test_text_comes_only_from_the_registry():
    out, calls = _go(1, 0)
    k = N.KINDS["gratitude_prompt"]
    check("the push carries the registry's title, body and url",
          calls[0][1][1:] == (k.title, k.body, k.url), calls)
    check("gratitude_prompt's fixed text", (k.title, k.body, k.url, k.email_kind) == (
        "Gratitude", "What are you grateful for today?", "/gratitude", "gratitude_prompt"))
    for bad in ({"title": "x"}, {"body": "your glucose is 180"}, {"url": "/elsewhere"}, {"email_context": {}}):
        try:
            N.notify(7, "gratitude_prompt", **bad)
            check(f"notify refuses {list(bad)[0]}=", False)
        except TypeError:
            check(f"notify refuses {list(bad)[0]}= (no free text can be passed)", True)
    out, calls = _go(1, 1, kind="nope")
    check("an unknown kind sends nothing and doesn't raise", out == {"apns": 0, "web": 0, "email": False}
          and calls == [], (out, calls))


def test_registry_entries_are_safe():
    import re
    from backend.services.mail.kinds import KINDS as MAIL
    health = re.compile(r"glucose|blood|weight|dose|glp|insulin|medic|drug|lab|result|genom|variant|apoe|"
                        r"symptom|sleep|heart|mood|alcohol|caffeine|calorie|\d", re.I)
    for name, k in N.KINDS.items():
        check(f"{name}: key matches its name", k.name == name)
        check(f"{name}: url is a path on our own site", k.url.startswith("/") and not k.url.startswith("//"))
        check(f"{name}: email kind exists and is a category kind (it has an unsubscribe)",
              k.email_kind is None or (k.email_kind in MAIL and MAIL[k.email_kind].category), k.email_kind)
        check(f"{name}: no health words or numbers in the text", not health.search(k.title + " " + k.body),
              k.title + " " + k.body)


def test_channels_label():
    check("apns,web", N.channels({"apns": 1, "web": 1, "email": False}) == "apns,web")
    check("email", N.channels({"apns": 0, "web": 0, "email": True}) == "email")
    check("none", N.channels({"apns": 0, "web": 0, "email": False}) == "none")


class _Cur:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row


class _Conn:
    def __init__(self, email):
        self.email, self.commits, self.stmts = email, 0, []

    def execute(self, sql, params=()):
        self.stmts.append(" ".join(sql.split()))
        return _Cur({"email": self.email} if self.email else None)

    def commit(self):
        self.commits += 1


def test_real_email_path_enqueues_commits_then_kicks():
    """_send_email: enqueue in the transaction, commit, THEN kick (CLAUDE.md)."""
    import backend.database as DB
    import backend.services.mail as M
    order = []
    conn = _Conn("person@example.com")

    @contextmanager
    def ctx():
        yield conn

    class Q:
        will_send = True

    def fake_enqueue(c, kind, to, context=None, dedupe_key="", user_id=None):
        order.append(("enqueue", kind, to, dedupe_key, user_id, c.commits))
        return Q()
    saved = (DB.get_db_context, M.enqueue, M.kick_after_commit)
    DB.get_db_context, M.enqueue = ctx, fake_enqueue
    M.kick_after_commit = lambda: order.append(("kick", conn.commits))
    try:
        ok = N._send_email(7, "gratitude_prompt", None, "gratitude_prompt:7:2026-10-20")
        check("queued", ok is True)
        check("enqueued before the commit, kicked after it",
              order == [("enqueue", "gratitude_prompt", "person@example.com", "gratitude_prompt:7:2026-10-20", 7, 0),
                        ("kick", 1)], order)
        order.clear()
        conn.email = None
        check("no address: no email", N._send_email(7, "gratitude_prompt", None, "k") is False and not order)
    finally:
        DB.get_db_context, M.enqueue, M.kick_after_commit = saved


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
