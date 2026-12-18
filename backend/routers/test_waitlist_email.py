#!/usr/bin/env python3
"""Waitlist mail (HUD-55, finishing HUD-19): joining and approval each
queue exactly one message, in the request's transaction, and nothing is
sent from the request.

`python backend/routers/test_waitlist_email.py`. No database: the email
tables are backend/testing/fake_mail_db.py; the waitlist statements get
scripted answers.
"""

import contextlib
import os
import re
import sys
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ["EMAIL_KICK"] = "0"

from backend.auth.token_manager import token_manager  # noqa: E402
from backend.routers import waitlist as W  # noqa: E402
from backend.services import mail as M  # noqa: E402
from backend.services.mail import providers as P  # noqa: E402
from backend.testing.fake_mail_db import FakeMailDB  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


class Conn:
    """email_* statements go to the mail fake; the rest get scripted answers."""

    def __init__(self, answers, log):
        self.mail = FakeMailDB()
        self.mail.log = log
        self.answers = list(answers)
        self.log = log

    def execute(self, sql, params=()):
        q = " ".join(sql.split())
        if re.search(r"\bemail_(outbox|suppressions|events|preferences)\b", q):
            self.log.append("enqueue")
            return self.mail.execute(sql, params)
        answer = self.answers.pop(0) if self.answers else None

        class R:
            def fetchone(_):
                return answer[0] if isinstance(answer, list) and answer else answer

            def fetchall(_):
                return answer if isinstance(answer, list) else ([] if answer is None else [answer])
        return R()

    def commit(self):
        self.mail.commit()


@contextlib.contextmanager
def harness(answers):
    log: list[str] = []
    conn = Conn(answers, log)
    saved = (W.get_db_context, W.analytics.capture, W.analytics.capture_email, W.analytics.id_for_new_row,
             M.kick_after_commit, P.get_provider, W.auth_config.forget_grants)
    W.get_db_context = contextlib.contextmanager(lambda: (yield conn))
    W.analytics.capture = lambda *a, **k: None
    W.analytics.capture_email = lambda *a, **k: None
    W.analytics.id_for_new_row = lambda conn, email: "5d3c2b1a-0f9e-4d8c-a7b6-c5d4e3f2a1b0"
    M.kick_after_commit = lambda: log.append("kick")

    def no_send():
        raise AssertionError("a provider was asked for inside the request")
    P.get_provider = no_send
    W.auth_config.forget_grants = lambda: None
    try:
        yield conn, log
    finally:
        (W.get_db_context, W.analytics.capture, W.analytics.capture_email, W.analytics.id_for_new_row,
         M.kick_after_commit, P.get_provider, W.auth_config.forget_grants) = saved


def join():
    # The token's binding and single use (HUD-105) are test_waitlist.py's;
    # here it is simply good.
    from fastapi import Response
    t = token_manager.create_waitlist_token("New@Example.com", "New Person")
    saved = W.token_holder, W.spend_token
    W.token_holder = lambda request, token: (token_manager.decode_waitlist_token(token), None)
    W.spend_token = lambda conn, payload: True
    try:
        return W.join_waitlist(W.WaitlistJoin(token=t, tracks=["oura"], ai="claude", has_blood_test=True),
                               None, Response())
    finally:
        W.token_holder, W.spend_token = saved


def test_join_queues_one_confirmation():
    with harness([{"id": 41, "inserted": True}]) as (conn, log):
        out = join()
    rows = conn.mail.outbox
    check("response unchanged", out == {"ok": True, "analytics_id": "5d3c2b1a-0f9e-4d8c-a7b6-c5d4e3f2a1b0"})
    check("exactly one row", len(rows) == 1, str(len(rows)))
    r = rows[0]
    check("kind, address and dedupe key", r["kind"] == "waitlist_confirmation"
          and r["to_address"] == "new@example.com" and r["dedupe_key"] == "waitlist:41", str(r))
    check("queued, not sent", r["status"] == "pending" and r["attempts"] == 0)
    check("enqueue before commit, kick after it",
          log.index("enqueue") < log.index("commit") < log.index("kick"), str(log))
    body = (r["subject"] + r["text"] + r["html"]).lower()
    check("nothing from the survey in the message",
          "oura" not in body and "claude" not in body and "blood" not in body and "new person" not in body)


def test_repeat_join_queues_nothing():
    with harness([{"id": 41, "inserted": False}]) as (conn, log):
        out = join()
    check("same response", out == {"ok": True, "analytics_id": "5d3c2b1a-0f9e-4d8c-a7b6-c5d4e3f2a1b0"})
    check("updating answers sends nothing", conn.mail.outbox == [] and "enqueue" not in log)


def _row(i, email, verified=True):
    return {"id": i, "email": email, "email_verified": verified,
            "created_at": datetime.now(timezone.utc) - timedelta(days=2), "status": "pending", "fit_score": 3}


def _answers(rows):
    """SELECT rows; then per row: the grant insert, the waitlist update."""
    out = [rows]
    for n, _ in enumerate(rows):
        out += [{"id": n + 1}, None]
    return out


USER = W.User("ops@x.com", "", "", 1, "ops@x.com")


def test_approve_queues_one_per_person():
    rows = [_row(7, "Ann@Example.com"), _row(8, "bob@example.com")]
    with harness(_answers(rows)) as (conn, log):
        out = W.approve_waitlist(W.Ids(ids=[7, 8]), user=USER)
    check("Copy emails response intact, plus who was emailed",
          out == {"approved": [7, 8], "emails": ["ann@example.com", "bob@example.com"],
                  "emailed": [7, 8], "not_emailed": []}, str(out))
    ob = conn.mail.outbox
    check("one message per approved person", len(ob) == 2)
    check("approval:<waitlist id> keys", [r["dedupe_key"] for r in ob] == ["approval:7", "approval:8"])
    check("you're-in kind, lowercased addresses",
          all(r["kind"] == "waitlist_approved" for r in ob)
          and [r["to_address"] for r in ob] == ["ann@example.com", "bob@example.com"])
    check("the message names the address to sign in with", "Sign in with Google as ann@example.com" in ob[0]["text"])
    check("both enqueued before the commit, one kick after",
          log.count("kick") == 1 and log.index("commit") > max(i for i, x in enumerate(log) if x == "enqueue")
          and log.index("kick") > log.index("commit"), str(log))
    check("account notice: no unsubscribe header", all("List-Unsubscribe" not in r["headers"] for r in ob))

    # Approving the same people again (revoked, then re-approved) mails nothing new.
    with harness(_answers(rows)) as (conn2, _):
        conn2.mail.state["outbox"] = [dict(r) for r in ob]
        out2 = W.approve_waitlist(W.Ids(ids=[7, 8]), user=USER)
    check("dedupe holds across a second approval", len(conn2.mail.outbox) == 2)
    check("and they're reported as emailed before",
          out2["emailed"] == [] and out2["not_emailed"] == [{"id": 7, "reason": "emailed_before"},
                                                            {"id": 8, "reason": "emailed_before"}], str(out2))


def test_typed_email_join_queues_one_confirmation():
    from fastapi import Response
    with harness([None, {"id": 42, "inserted": True}]) as (conn, log):
        out = W.join_waitlist(
            W.WaitlistJoin(email="Typed@Example.com", tracks=["oura"], ai="claude"),
            None, Response(),
        )
    check("typed join returns {ok: True}", out == {"ok": True}, str(out))
    rows = conn.mail.outbox
    check("exactly one confirmation queued", len(rows) == 1 and rows[0]["to_address"] == "typed@example.com"
          and rows[0]["dedupe_key"] == "waitlist:42", str(rows))
    check("enqueue before commit, kick after it",
          log.index("enqueue") < log.index("commit") < log.index("kick"), str(log))


def test_approve_emails_typed_and_skips_bad_and_suppressed():
    rows = [_row(1, "good@example.com"), _row(2, "typed@example.com", verified=False),
            _row(3, "bad..dots@example.com"), _row(4, "bounced@example.com")]
    with harness(_answers(rows)) as (conn, log):
        from backend.services.mail import dispatcher as D
        D.suppress(conn.mail, "bounced@example.com", "hard_bounce", "event:bounced")
        out = W.approve_waitlist(W.Ids(ids=[1, 2, 3, 4]), user=USER)
    check("every row is still approved", out["approved"] == [1, 2, 3, 4])
    check("both verified and typed usable unsuppressed addresses are emailed",
          out["emailed"] == [1, 2] and out["not_emailed"] == [
              {"id": 3, "reason": "suppressed"},
              {"id": 4, "reason": "suppressed"}], str(out))
    addrs = [r["to_address"] for r in conn.mail.outbox]
    check("typed address is emailed on approval", "typed@example.com" in addrs)
    check("a bad address doesn't fail the batch", "bad..dots@example.com" not in addrs)
    check("a suppressed address is recorded as suppressed",
          [r["status"] for r in conn.mail.outbox if r["to_address"] == "bounced@example.com"] == ["suppressed"])


def _run():
    for name, fn in sorted(globals().items()):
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
        print(f"\033[31m{len(failures)} failed\033[0m: {', '.join(failures)}")
        return 1
    print("\033[32mall passed\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
