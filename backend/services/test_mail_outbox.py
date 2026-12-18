#!/usr/bin/env python3
"""The email outbox (HUD-55): enqueue, dispatch, events.

`python backend/services/test_mail_outbox.py`. No database and no network:
the tables are backend/testing/fake_mail_db.py, the provider and the queue
are fakes defined here.
"""

import base64
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("JWT_SECRET_KEY", "test-secret")
os.environ["EMAIL_KICK"] = "0"
os.environ.pop("EMAIL_PROVIDER", None)

import backend.services.mail as M  # noqa: E402
from backend.services.mail import dispatcher as D  # noqa: E402
from backend.services.mail import events as E  # noqa: E402
from backend.services.mail import kinds as K  # noqa: E402
from backend.services.mail import outbox as O  # noqa: E402
from backend.services.mail import providers as P  # noqa: E402
from backend.services.mail import render as R  # noqa: E402
from backend.services.mail import retention as RT  # noqa: E402
from backend.testing.fake_mail_db import FakeMailDB  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


class ScriptedProvider(P.Provider):
    """Answers each send with the next scripted SendResult."""
    name = "scripted"

    def __init__(self, *results):
        self.results = list(results)
        self.sent: list[P.Message] = []

    def send(self, msg):
        self.sent.append(msg)
        r = self.results.pop(0) if self.results else P.SendResult("sent", message_id=f"<m{msg.outbox_id}@x>")
        if isinstance(r, Exception):
            raise r
        return r


def _db_with(kind="waitlist_confirmation", to="a@example.com", key="k1", **kw):
    db = FakeMailDB()
    ctx = {"email": to} if kind == "waitlist_approved" else None
    oid = O.enqueue(db, kind, to, ctx, dedupe_key=key, **kw)
    db.commit()
    return db, oid


# ─── enqueue ──────────────────────────────────────────────────────────

def test_enqueue_dedupes():
    db = FakeMailDB()
    a = O.enqueue(db, "waitlist_confirmation", "Ann@Example.com", dedupe_key="waitlist:7")
    b = O.enqueue(db, "waitlist_confirmation", "ann@example.com", dedupe_key="waitlist:7")
    check("first enqueue returns an id that will send", a.id == 1 and a.will_send)
    check("same dedupe key returns None", b is None)
    check("exactly one row", len(db.outbox) == 1)
    check("the insert is ON CONFLICT (dedupe_key) DO NOTHING",
          any("ON CONFLICT (dedupe_key) DO NOTHING" in s for s in db.statements))
    r = db.outbox[0]
    check("address stored lowercased", r["to_address"] == "ann@example.com")
    check("pending, nothing attempted", r["status"] == "pending" and r["attempts"] == 0)
    check("default From", r["from_address"] == R.DEFAULT_FROM)
    check("Reply-To comes from EMAIL_REPLY_TO's default", r["reply_to"] == R.reply_to_address())
    check("user_id may be null (waitlist mail)", r["user_id"] is None)


def test_reply_to_is_configurable():
    saved = os.environ.get("EMAIL_REPLY_TO")
    os.environ["EMAIL_REPLY_TO"] = "someone@elsewhere.test"
    try:
        db, _ = _db_with()
        check("EMAIL_REPLY_TO overrides the default", db.outbox[0]["reply_to"] == "someone@elsewhere.test")
    finally:
        if saved is None:
            os.environ.pop("EMAIL_REPLY_TO", None)
        else:
            os.environ["EMAIL_REPLY_TO"] = saved
    db = FakeMailDB()
    O.enqueue(db, "waitlist_confirmation", "a@example.com", dedupe_key="k", reply_to=None)
    check("reply_to=None omits it", db.outbox[0]["reply_to"] is None)


def test_enqueue_never_sends_and_needs_a_key():
    db = FakeMailDB()
    O.enqueue(db, "waitlist_confirmation", "a@example.com", dedupe_key="k")
    check("enqueue only touches the outbox tables",
          all("email_" in s for s in db.statements) and not db.log)
    for bad, label in (("", "empty dedupe key"),):
        try:
            O.enqueue(db, "waitlist_confirmation", "a@example.com", dedupe_key=bad)
            check(f"{label} refused", False)
        except ValueError:
            check(f"{label} refused", True)
    for addr in ("a@b.com, c@d.com", "a@b.com\r\nBcc: x@y.com", "<a@b.com>", "nobody", "a@b",
                 # L2: control and invisible characters, dots, hyphens
                 "a\x00b@example.com", "a\x07@example.com", "ab\x7f@example.com",
                 "a\u200b@example.com", "a@exa\u200dmple.com", "a\u202e@example.com", "a\ufeff@example.com",
                 "a..b@example.com", "a@example..com", ".a@example.com", "a.@example.com",
                 "a@-example.com", "a@example-.com", "a@mail.-x.com", "a@x.example-"):
        try:
            O.enqueue(db, "waitlist_confirmation", addr, dedupe_key=f"x{addr}")
            check(f"bad address refused: {addr!r}", False)
        except ValueError:
            check(f"bad address refused: {addr!r}", True)
    try:
        O.enqueue(db, "no_such_kind", "a@example.com", dedupe_key="z")
        check("unknown kind refused", False)
    except ValueError:
        check("unknown kind refused", True)
    try:
        O.enqueue(db, "waitlist_confirmation", "a@example.com", {"biomarker": "x"}, dedupe_key="y")
        check("context keys outside the kind's list refused", False)
    except ValueError:
        check("context keys outside the kind's list refused", True)


def test_suppressed_at_enqueue():
    db = FakeMailDB()
    D.suppress(db, "Bounced@Example.com", "hard_bounce", "event:bounced")
    q = O.enqueue(db, "waitlist_approved", "bounced@example.com", {"email": "bounced@example.com"},
                  dedupe_key="approval:1")
    check("enqueue says it won't send", q.status == "suppressed" and not q.will_send)
    r = db.outbox[0]
    check("a suppressed address is written as suppressed", r["status"] == "suppressed", r["status"])
    check("with the reason", "suppressed" in (r["last_error"] or ""))
    p = ScriptedProvider()
    D.dispatch(db.connect, p)
    check("and never sent", not p.sent)


def test_opted_out_category():
    saved = dict(K.KINDS)
    K.KINDS["test_digest"] = K.Kind("test_digest", retry_unknown=True, category="digest")
    try:
        db = FakeMailDB()
        db.state["preferences"].append({"address": "a@example.com", "category": "digest"})
        saved_render = O.render
        O.render = lambda kind, ctx=None, **kw: R.Rendered("s", "<p>h</p>", "t")
        try:
            O.enqueue(db, "test_digest", "a@example.com", dedupe_key="digest:1")
            O.enqueue(db, "test_digest", "b@example.com", dedupe_key="digest:2")
        finally:
            O.render = saved_render
        check("opted-out category is suppressed", db.outbox[0]["status"] == "suppressed")
        check("others are pending", db.outbox[1]["status"] == "pending")
        check("a category kind carries one-click unsubscribe headers (HUD-320)",
              all(r["headers"].get("List-Unsubscribe-Post") == "List-Unsubscribe=One-Click"
                  and r["headers"].get("List-Unsubscribe", "").startswith("<https://") for r in db.outbox))
    finally:
        K.KINDS.clear()
        K.KINDS.update(saved)


def test_unsubscribe_headers_only_on_category_kinds():
    """HUD-320: the gratitude reminder carries List-Unsubscribe and the link
    in its body; account and security kinds carry neither."""
    from backend.services.mail import unsubscribe as U
    db = FakeMailDB()
    O.enqueue(db, "gratitude_prompt", "Rem@Example.com", dedupe_key="gp:1", user_id=7)
    r = db.outbox[0]
    h = r["headers"]
    check("reminder: List-Unsubscribe-Post is one-click",
          h.get("List-Unsubscribe-Post") == "List-Unsubscribe=One-Click", h)
    link = h.get("List-Unsubscribe", "")[1:-1]
    check("reminder: List-Unsubscribe is <https://our site/api/mail/unsubscribe?...>",
          h.get("List-Unsubscribe", "").startswith("<https://example.com/api/mail/unsubscribe?")
          and h["List-Unsubscribe"].endswith(">"), h)
    check("reminder: the same link is in the text and (escaped) in the HTML",
          link in r["text"] and link.replace("&", "&amp;") in r["html"])
    from urllib.parse import parse_qs, urlsplit
    q = {k: v[0] for k, v in parse_qs(urlsplit(link).query).items()}
    check("the link verifies for the recipient's normalized address",
          U.verify(q.get("a"), q.get("c"), q.get("t")) == "rem@example.com" and q.get("c") == "reminders", q)
    check("the address is not in the link in the clear", "rem@example.com" not in link)
    for i, kind in enumerate(("waitlist_confirmation", "export_ready", "dna_ready", "account_deleted")):
        O.enqueue(db, kind, "acct@example.com", dedupe_key=f"acct:{i}")
        row = db.outbox[-1]
        check(f"{kind}: no List-Unsubscribe", not any(k.lower().startswith("list-unsub") for k in row["headers"]),
              row["headers"])
        check(f"{kind}: no unsubscribe link", "unsubscribe" not in (row["text"] + row["html"]).lower())


# ─── dispatch ─────────────────────────────────────────────────────────

def test_dispatch_sends_and_records():
    db, oid = _db_with()
    p = ScriptedProvider(P.SendResult("sent", message_id="<abc@example.com>"))
    counts = D.dispatch(db.connect, p)
    r = db.outbox[0]
    check("sent", r["status"] == "sent" and counts.get("sent") == 1, f"{r['status']} {counts}")
    check("message id stored", r["provider_message_id"] == "<abc@example.com>")
    check("sent_at set, one attempt", r["sent_at"] is not None and r["attempts"] == 1)
    check("no X-Outbox-Id (correlation is by message_id)", "X-Outbox-Id" not in p.sent[0].headers)
    check("send_started_at set before the send", r["send_started_at"] is not None)
    check("provider recorded", r["provider"] == "scripted")
    D.dispatch(db.connect, p)
    check("a sent row isn't sent again", len(p.sent) == 1)


def test_retry_with_backoff_then_failed():
    db, _ = _db_with()
    p = ScriptedProvider(*[P.SendResult("retry", error="http 503")] * D.MAX_ATTEMPTS)
    D.dispatch(db.connect, p)
    r = db.outbox[0]
    check("5xx goes back to pending", r["status"] == "pending")
    check("first backoff is BASE_DELAY", r["next_attempt_at"] == db.clock + D.BASE_DELAY,
          f"{r['next_attempt_at'] - db.clock}")
    D.dispatch(db.connect, p)
    check("not due yet: not retried early", len(p.sent) == 1)
    delays = []
    for _ in range(D.MAX_ATTEMPTS - 1):
        db.clock = r["next_attempt_at"]
        D.dispatch(db.connect, p)
        delays.append(r["next_attempt_at"] - db.clock)
    check("tried MAX_ATTEMPTS times", len(p.sent) == D.MAX_ATTEMPTS, str(len(p.sent)))
    check("then failed", r["status"] == "failed" and "gave up" in r["last_error"], r["status"])
    check("backoff doubles", D.backoff_seconds(1) == 60 and D.backoff_seconds(2) == 120
          and D.backoff_seconds(3) == 240)
    check("backoff is capped", D.backoff_seconds(30) == D.MAX_DELAY)
    check("Retry-After is honored, under the cap",
          D.backoff_seconds(1, 600) == 600 and D.backoff_seconds(1, 99999) == D.MAX_DELAY)


def test_4xx_is_terminal():
    db, _ = _db_with()
    p = ScriptedProvider(P.SendResult("failed", error="http 400 invalid_request_schema"))
    D.dispatch(db.connect, p)
    db.clock += 10 ** 6
    D.dispatch(db.connect, p)
    check("4xx fails at once and is never retried",
          db.outbox[0]["status"] == "failed" and len(p.sent) == 1)


def test_classify_response():
    c = P.classify_response
    check("200 with message_id → sent",
          c(200, {"success": True, "result": {"message_id": "<x@y>", "delivered": ["a@b.com"]}}).message_id == "<x@y>")
    check("429 → retry with Retry-After",
          (lambda r: r.outcome == "retry" and r.retry_after == 30)(c(429, {}, {"retry-after": "30"})))
    check("500, 502, 503 → retry", all(c(s, None).outcome == "retry" for s in (500, 502, 503)))
    check("400, 401, 403, 422 → failed", all(c(s, {}).outcome == "failed" for s in (400, 401, 403, 422)))
    check("error message kept, short",
          "invalid_request_schema" in c(400, {"errors": [{"message": "email.sending.error.invalid_request_schema"}]}).error)
    r = c(200, {"success": True, "result": {"message_id": "<x@y>", "suppressed_recipients": ["A@B.com"]}},
          recipient="a@b.com")
    check("provider-suppressed recipient → suppressed + our suppression",
          r.outcome == "suppressed" and r.suppress_reason)
    r = c(200, {"success": True, "result": {"permanent_bounces": ["a@b.com"]}}, recipient="a@b.com")
    check("permanent bounce at send → failed + suppression", r.outcome == "failed" and r.suppress_reason == "hard_bounce")
    check("200 success=false → failed", c(200, {"success": False, "errors": []}).outcome == "failed")


def test_cloudflare_body_shape_and_transport_errors():
    import httpx
    msg = P.Message(1, "waitlist_confirmation", "a@b.com", R.DEFAULT_FROM, "r@x.test", "S", "<p>h</p>", "t",
                    {"X-Test": "1"})
    b = P.CloudflareRestProvider.body(msg)
    check("from is a string, to an array, reply_to snake_case, headers an object",
          b["from"] == R.DEFAULT_FROM and b["to"] == ["a@b.com"] and b["reply_to"] == "r@x.test"
          and b["headers"] == {"X-Test": "1"})

    class Client:
        def __init__(self, exc=None, status=200, data=None):
            self.exc, self.status, self.data, self.calls = exc, status, data, []

        def post(self, url, json=None, headers=None):
            self.calls.append((url, json, headers))
            if self.exc:
                raise self.exc

            class Resp:
                status_code = self.status
                headers = {}

                def json(_):
                    return self.data
            return Resp()

    req = httpx.Request("POST", "https://x")
    for exc, want in ((httpx.ConnectError("x", request=req), "retry"),
                      (httpx.ConnectTimeout("x", request=req), "retry"),
                      (httpx.ReadTimeout("x", request=req), "unknown"),
                      (httpx.WriteTimeout("x", request=req), "unknown"),
                      (httpx.RemoteProtocolError("x", request=req), "unknown")):
        prov = P.CloudflareRestProvider("acct", "tok-secret", client=Client(exc))
        check(f"{type(exc).__name__} → {want}", prov.send(msg).outcome == want)
    cl = Client(data={"success": True, "result": {"message_id": "<m@x>"}})
    prov = P.CloudflareRestProvider("acct", "tok-secret", client=cl)
    res = prov.send(msg)
    url, body, headers = cl.calls[0]
    check("posts to the account's send endpoint",
          url == "https://api.cloudflare.com/client/v4/accounts/acct/email/sending/send")
    check("bearer token in the header only", headers == {"Authorization": "Bearer tok-secret"}
          and "tok-secret" not in json.dumps(body))
    check("token not in repr", "tok-secret" not in repr(prov))
    check("sent with id", res.outcome == "sent" and res.message_id == "<m@x>")


def test_unknown_per_kind():
    saved = dict(K.KINDS)
    K.KINDS["test_digest"] = K.Kind("test_digest", retry_unknown=True, category="digest")
    K.KINDS["test_security"] = K.Kind("test_security", retry_unknown=False)
    try:
        u = P.SendResult("unknown", error="transport: ReadTimeout")
        check("digest-type: unknown is retried", D.decide("test_digest", 1, u).status == "pending")
        check("digest-type: but not past MAX_ATTEMPTS",
              D.decide("test_digest", D.MAX_ATTEMPTS, u).status == "unknown")
        check("security notice: unknown is final", D.decide("test_security", 1, u).status == "unknown")
        check("waitlist mail: unknown is final", D.decide("waitlist_approved", 1, u).status == "unknown")
        check("a kind no longer defined: unknown is final", D.decide("gone", 1, u).status == "unknown")
        check("no shipped kind retries after unknown yet",
              not any(k.retry_unknown for n, k in saved.items()))
    finally:
        K.KINDS.clear()
        K.KINDS.update(saved)

    db, _ = _db_with("waitlist_approved")
    p = ScriptedProvider(P.SendResult("unknown", error="transport: ReadTimeout"))
    D.dispatch(db.connect, p)
    db.clock += 10 ** 6
    D.dispatch(db.connect, p)
    check("an unknown account notice is not resent", db.outbox[0]["status"] == "unknown" and len(p.sent) == 1)

    db, _ = _db_with("waitlist_approved")
    D.dispatch(db.connect, ScriptedProvider(RuntimeError("provider bug")))
    check("a provider exception counts as unknown", db.outbox[0]["status"] == "unknown")


def test_stale_sending_after_send_started_is_unknown():
    db, _ = _db_with("waitlist_approved")
    rows = D.claim(db)
    D.mark_started(db, rows[0]["id"], rows[0]["attempts"])   # then the process died mid-send
    db.clock += D.STALE_SECONDS + 1
    p = ScriptedProvider()
    D.dispatch(db.connect, p)
    check("a row that reached the provider becomes unknown and isn't resent",
          db.outbox[0]["status"] == "unknown" and not p.sent, db.outbox[0]["status"])


def test_reload_mid_batch_returns_unstarted_rows():
    """M1: a reload between claim and send used to strand the whole batch as
    'unknown'. Rows never handed to the provider go back to pending."""
    db = FakeMailDB()
    for i in range(3):
        O.enqueue(db, "waitlist_approved", f"p{i}@example.com", {"email": f"p{i}@example.com"},
                  dedupe_key=f"b{i}")
    db.commit()
    rows = D.claim(db)
    D.mark_started(db, rows[0]["id"], rows[0]["attempts"])   # only the first got as far as the provider
    db.clock += D.STALE_SECONDS + 1
    p = ScriptedProvider()
    D.dispatch(db.connect, p)
    st = [r["status"] for r in db.outbox]
    check("the started row is unknown", st[0] == "unknown", str(st))
    check("the unstarted rows were sent after all", st[1:] == ["sent", "sent"], str(st))
    check("exactly those two went to the provider",
          sorted(m.to for m in p.sent) == ["p1@example.com", "p2@example.com"])


def test_a_lost_claim_stands_down():
    """A slow sender whose row was recovered and claimed again by another
    dispatcher must neither send nor overwrite the new claim's outcome."""
    db, _ = _db_with("waitlist_approved")
    old = D.claim(db)[0]                      # slow sender, attempts=1, never marked started
    db.clock += D.STALE_SECONDS + 1
    D.recover_stale(db)                       # back to pending
    new = D.claim(db)[0]                      # someone else, attempts=2
    check("the new claim has a higher attempt count", new["attempts"] == old["attempts"] + 1)
    p = ScriptedProvider()
    d = D.send_one(db, p, old)
    check("the old claim doesn't send", d is None and not p.sent)
    check("and can't record over the new claim",
          not D.record(db, old["id"], old["attempts"], old["to_address"], "x", D.Decision("failed"))
          and db.outbox[0]["status"] == "sending")
    D.send_one(db, p, new)
    check("the new claim sends once", len(p.sent) == 1 and db.outbox[0]["status"] == "sent")
    check("record is fenced on status and attempts in SQL",
          any("WHERE id = %s AND status = 'sending' AND attempts = %s" in q for q in db.statements))


def test_release_is_fenced():
    """A stale release (its rows since recovered and reclaimed by another
    dispatcher) must not hand the new claim's row back."""
    db, _ = _db_with("waitlist_approved")
    old = D.claim(db)[0]
    db.clock += D.STALE_SECONDS + 1
    D.recover_stale(db)
    new = D.claim(db)[0]
    D.release(db, [(old["id"], old["attempts"])])
    check("the new claim keeps its row", db.outbox[0]["status"] == "sending"
          and db.outbox[0]["attempts"] == new["attempts"], str(db.outbox[0]["status"]))
    D.release(db, [(new["id"], new["attempts"])])
    check("its own claim can release it", db.outbox[0]["status"] == "pending")
    check("release is fenced on attempts in SQL",
          any(q.startswith("UPDATE email_outbox SET status = 'pending', attempts = GREATEST")
              and "AND attempts = %s" in q for q in db.statements))


def test_forget_address():
    db = FakeMailDB()
    O.enqueue(db, "waitlist_confirmation", "Leaver@Example.com", dedupe_key="waitlist:1")
    O.enqueue(db, "waitlist_approved", "other@example.com", {"email": "other@example.com"},
              dedupe_key="approval:2", user_id=42)          # same person, another address on file
    O.enqueue(db, "waitlist_confirmation", "stays@example.com", dedupe_key="waitlist:3")
    db.commit()
    D.dispatch(db.connect, ScriptedProvider(P.SendResult("sent", message_id="<f1@x>"),
                                            P.SendResult("sent", message_id="<f2@x>"),
                                            P.SendResult("sent", message_id="<f3@x>")))
    E.apply_events(db, [E.parse_event(_event("delivered", mid="<f1@x>", eid="f1", recipient="leaver@example.com"), "x"),
                        E.parse_event(_event("complained", mid="<f1@x>", eid="f1c", recipient="leaver@example.com"), "x"),
                        E.parse_event(_event("delivered", mid="<f2@x>", eid="f2", recipient="other@example.com"), "x"),
                        E.parse_event(_event("delivered", mid="<f3@x>", eid="f3", recipient="stays@example.com"), "x"),
                        # an event with no outbox row left, matched by recipient
                        E.parse_event(_event("bounced", mid="<gone@x>", eid="f4", recipient="leaver@example.com",
                                             terminal=True, bounce={"type": "transient"}), "x")])
    db.state["preferences"] += [{"address": "leaver@example.com", "category": "digest", "user_id": None},
                                {"address": "stays@example.com", "category": "digest", "user_id": None}]
    db.commit()
    before = len(db.log)
    out = M.forget_address(db, " LEAVER@example.com ", user_id=42)
    committed = "commit" in db.log[before:]
    check("counts", out == {"outbox": 2, "events": 4, "preferences": 1}, str(out))
    check("their outbox rows are gone, by address and by user id",
          [r["to_address"] for r in db.outbox] == ["stays@example.com"])
    check("their events are gone, linked or by recipient",
          [e["provider_event_id"] for e in db.state["events"]] == ["f3"])
    check("their preferences are gone, others' stay",
          [x["address"] for x in db.state["preferences"]] == ["stays@example.com"])
    check("the do-not-email entry stays", db.suppressed("leaver@example.com"))
    check("it doesn't commit (the caller's transaction)", not committed)
    try:
        M.forget_address(db, "", None)
        check("needs an address or a user id", False)
    except ValueError:
        check("needs an address or a user id", True)


def test_suppression_expiry():
    db = FakeMailDB()
    D.suppress(db, "Hard@Example.com", "hard_bounce", "event:bounced")
    D.suppress(db, "angry@example.com", "complaint", "event:complained")
    by = {x["address"]: x for x in db.state["suppressions"]}
    check("hard bounce lifts after 24 months",
          by["hard@example.com"]["expires_at"] == db.clock + D.HARD_BOUNCE_DAYS * 86400
          and D.HARD_BOUNCE_DAYS == 730)
    check("complaint never lifts", by["angry@example.com"]["expires_at"] is None)
    D.suppress(db, "angry@example.com", "hard_bounce", "event:bounced")
    check("a later bounce doesn't downgrade a complaint",
          by["angry@example.com"]["reason"] == "complaint" and by["angry@example.com"]["expires_at"] is None)
    D.suppress(db, "hard@example.com", "complaint", "event:complained")
    check("a complaint after a bounce makes it permanent",
          by["hard@example.com"]["reason"] == "complaint" and by["hard@example.com"]["expires_at"] is None)
    D.suppress(db, "late@example.com", "hard_bounce", "event:bounced")
    db.clock += D.HARD_BOUNCE_DAYS * 86400 + 1
    check("an expired suppression no longer blocks", not O.is_suppressed(db, "late@example.com"))
    out = RT.run(db)
    check("retention deletes expired suppressions, keeps complaints",
          out["suppressions_expired"] == 1 and db.suppressed("angry@example.com")
          and not db.suppressed("late@example.com"))


def test_retention():
    day = 86400
    db = FakeMailDB()
    O.enqueue(db, "waitlist_confirmation", "a@example.com", dedupe_key="old-sent")
    O.enqueue(db, "waitlist_confirmation", "b@example.com", dedupe_key="pending")
    db.commit()
    D.dispatch(db.connect, ScriptedProvider(P.SendResult("sent", message_id="<r1@x>"),
                                            P.SendResult("retry", error="http 503")))
    E.apply_events(db, [E.parse_event(_event("delivered", mid="<r1@x>", eid="r-ev"), "x")])
    db.commit()
    sent, pending = db.outbox

    db.clock += 29 * day
    check("bodies kept before 30 days", RT.run(db)["bodies_cleared"] == 0 and sent["html"])
    db.clock += 2 * day
    out = RT.run(db)
    check("bodies cleared 30 days after a final status",
          out["bodies_cleared"] == 1 and sent["html"] == "" and sent["text"] == "" and sent["headers"] == {})
    check("the record of who/what/outcome stays",
          sent["to_address"] == "a@example.com" and sent["subject"] and sent["status"] == "sent")
    check("a row not in a final status keeps its body", pending["html"] != "")

    ev = db.state["events"][0]
    check("event payload kept before 90 days", ev["recipient"] == "a@example.com" and "messageId" in ev["payload"])
    db.clock += 60 * day
    out = RT.run(db)
    check("event payload reduced after 90 days",
          out["events_reduced"] == 1 and set(ev["payload"]) == {"type", "outbox_id", "received_at"}
          and ev["recipient"] is None and ev["payload"]["type"] == "delivered")
    check("reducing is done once", RT.run(db)["events_reduced"] == 0)

    db.clock += 13 * 30 * day
    out = RT.run(db)
    check("final rows deleted after 13 months", out["outbox_deleted"] == 1
          and [r["dedupe_key"] for r in db.outbox] == ["pending"], str([r["status"] for r in db.outbox]))
    check("their events stay, unlinked", db.state["events"][0]["outbox_id"] is None)
    check("the periods are what the policy says",
          (RT.BODY_DAYS, RT.OUTBOX_MONTHS, RT.EVENT_PAYLOAD_DAYS) == (30, 13, 90))


def test_suppressed_between_enqueue_and_send():
    db, _ = _db_with()
    D.suppress(db, "a@example.com", "complaint", "event:complained")
    db.commit()
    p = ScriptedProvider()
    D.dispatch(db.connect, p)
    check("checked again at send", db.outbox[0]["status"] == "suppressed" and not p.sent)


def test_db_failure_releases_unsent_claims():
    db = FakeMailDB()
    for i in range(3):
        O.enqueue(db, "waitlist_approved", f"p{i}@example.com", {"email": "x@example.com"}, dedupe_key=f"a{i}")
    db.commit()
    p = ScriptedProvider()
    db.fail_on = "SELECT 1 FROM email_suppressions"
    try:
        D.dispatch(db.connect, p)
        check("the failure surfaces", False)
    except RuntimeError:
        check("the failure surfaces", True)
    st = [r["status"] for r in db.outbox]
    check("rows never handed to the provider go back to pending", st[1:] == ["pending", "pending"], str(st))
    check("nothing sent", not p.sent)


def test_console_provider_is_the_default():
    os.environ.pop("EMAIL_PROVIDER", None)
    check("unset → console", isinstance(P.get_provider(), P.ConsoleProvider))
    os.environ["EMAIL_PROVIDER"] = "something"
    check("anything but cloudflare → console", isinstance(P.get_provider(), P.ConsoleProvider))
    os.environ["EMAIL_PROVIDER"] = "cloudflare"
    os.environ["CLOUDFLARE_ACCOUNT_ID"] = "acct"
    os.environ["CLOUDFLARE_EMAIL_API_TOKEN"] = "tok"
    try:
        check("cloudflare selects the REST provider", isinstance(P.get_provider(), P.CloudflareRestProvider))
    finally:
        for k in ("EMAIL_PROVIDER", "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_EMAIL_API_TOKEN"):
            os.environ.pop(k, None)
    import io
    import contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        r = P.ConsoleProvider().send(P.Message(9, "waitlist_confirmation", "secret@example.com",
                                               R.DEFAULT_FROM, None, "Subj", "<p>BODY</p>", "BODY"))
    out = buf.getvalue()
    check("console sends nothing and logs no address or body",
          r.outcome == "sent" and "secret@example.com" not in out and "BODY" not in out and "outbox=9" in out)


# ─── events ───────────────────────────────────────────────────────────

def _event(etype, mid="<abc@example.com>", eid="ev1", nest=None, **fields):
    payload = {"eventId": eid, "messageId": mid, "sender": "noreply@example.com",
               "recipient": "a@example.com", "subject": "s", **fields}
    env = {"type": f"cf.email.sending.message.{etype}",
           "source": {"type": "email.sending", "zoneId": "z", "domain": "example.com"},
           "metadata": {"accountId": "a", "eventSubscriptionId": "s", "eventSchemaVersion": 1,
                        "eventTimestamp": "2026-10-10T00:00:00Z"}}
    if nest:
        env[nest] = payload
    else:
        env.update(payload)
    return env


def test_parse_each_type_both_nestings():
    for nest in (None, "data", "payload"):
        where = nest or "top level"
        for etype, extra in (("delivered", {"terminal": True}),
                             ("deferred", {"terminal": False}),
                             ("bounced", {"terminal": True, "bounce": {"type": "permanent", "classification": "bad-mailbox", "reason": "550 no such user"}}),
                             ("failed", {"terminal": True, "failure": {"reason": "x"}}),
                             ("rejected", {"terminal": True, "rejection": {"reason": "policy", "party": "recipient", "detail": "d"}}),
                             ("complained", {"complaint": {"type": "abuse"}})):
            ev = E.parse_event(_event(etype, nest=nest, **extra), "fb")
            ok = (ev.type == etype and ev.event_id == "ev1" and ev.message_id == "<abc@example.com>"
                  and ev.recipient == "a@example.com")
            check(f"{etype} parses ({where})", ok, repr(ev))
        hb = E.parse_event(_event("bounced", nest=nest, terminal=True, bounce={"type": "permanent"}), "fb")
        sb = E.parse_event(_event("bounced", nest=nest, terminal=False, bounce={"type": "transient"}), "fb")
        cp = E.parse_event(_event("complained", nest=nest), "fb")
        dv = E.parse_event(_event("delivered", nest=nest), "fb")
        check(f"hard bounce suppresses ({where})", hb.suppresses == "hard_bounce")
        check(f"soft bounce doesn't ({where})", sb.suppresses is None)
        check(f"complaint suppresses ({where})", cp.suppresses == "complaint")
        check(f"delivery doesn't ({where})", dv.suppresses is None)


def test_decode_queue_bodies():
    obj = _event("delivered")
    js = json.dumps(obj)
    b64 = base64.b64encode(js.encode()).decode()
    for label, body in (("object", obj), ("JSON string", js), ("base64 JSON", b64), ("bytes", js.encode())):
        ev = E.parse_message({"lease_id": "l", "body": body})
        check(f"body as {label}", ev.type == "delivered" and ev.event_id == "ev1", repr(ev))
    bad = E.parse_message({"lease_id": "l", "body": "not json, not base64!"})
    check("unreadable body → 'unparsed' with a stable id",
          bad.type == "unparsed" and bad.event_id.startswith("sha256:")
          and bad.event_id == E.parse_message({"lease_id": "m", "body": "not json, not base64!"}).event_id)
    noid = dict(obj)
    noid.pop("eventId")
    ev = E.parse_message({"body": noid})
    check("an event without eventId gets a content hash id", ev.event_id.startswith("sha256:"))


def _sent_row(db, mid="<abc@example.com>"):
    O.enqueue(db, "waitlist_approved", "a@example.com", {"email": "x@example.com"}, dedupe_key=f"r{len(db.outbox)}")
    db.commit()
    D.dispatch(db.connect, ScriptedProvider(P.SendResult("sent", message_id=mid)))


def test_events_update_outbox_and_suppress():
    db = FakeMailDB()
    _sent_row(db)
    E.apply_events(db, [E.parse_event(_event("delivered", eid="d1"), "x")])
    check("delivery keeps 'sent'", db.outbox[0]["status"] == "sent")
    check("event linked to its outbox row", db.state["events"][0]["outbox_id"] == 1)
    E.apply_events(db, [E.parse_event(_event("bounced", eid="b1", terminal=True,
                                             bounce={"type": "permanent", "reason": "550"}), "x")])
    check("hard bounce marks the row failed", db.outbox[0]["status"] == "failed")
    check("and suppresses the address", db.suppressed("a@example.com"))
    db2 = FakeMailDB()
    _sent_row(db2)
    E.apply_events(db2, [E.parse_event(_event("deferred", eid="f1", terminal=False), "x")])
    check("deferral changes nothing", db2.outbox[0]["status"] == "sent" and not db2.suppressed("a@example.com"))
    E.apply_events(db2, [E.parse_event(_event("complained", eid="c1"), "x")])
    check("complaint suppresses", db2.suppressed("a@example.com"))
    O.enqueue(db2, "waitlist_confirmation", "A@example.com", dedupe_key="later")
    check("and later mail to that address is suppressed at enqueue", db2.outbox[-1]["status"] == "suppressed")
    db3 = FakeMailDB()
    E.apply_events(db3, [E.parse_event(_event("bounced", mid="<unknown@x>", eid="u1", terminal=True,
                                              bounce={"type": "permanent"}), "x")])
    check("an event for no known message is still stored and still suppresses",
          db3.state["events"][0]["outbox_id"] is None and db3.suppressed("a@example.com"))


def test_event_dedupe():
    db = FakeMailDB()
    _sent_row(db)
    ev = E.parse_event(_event("complained", eid="same"), "x")
    a = E.apply_events(db, [ev])
    b = E.apply_events(db, [ev, ev])
    check("first time new", a["new"] == 1)
    check("redelivery is a duplicate, no new rows", b == {"new": 0, "duplicate": 2, "suppressed": 0}
          and len(db.state["events"]) == 1, str(b))


class FakeQueue:
    def __init__(self, db, batches):
        self.db, self.batches, self.acked = db, list(batches), []

    def pull(self, batch_size, visibility_timeout_ms):
        self.db.log.append("pull")
        return self.batches.pop(0) if self.batches else []

    def ack(self, lease_ids):
        self.db.log.append("ack")
        self.acked.extend(lease_ids)


def test_ack_after_commit():
    db = FakeMailDB()
    _sent_row(db)
    db.log.clear()
    msgs = [{"lease_id": "L1", "body": _event("delivered", eid="e1")},
            {"lease_id": "L2", "body": base64.b64encode(json.dumps(_event("complained", eid="e2")).encode()).decode()}]
    q = FakeQueue(db, [msgs])
    totals = E.pull_once(q, db.connect, batch_size=100)
    check("pull → commit → ack, in that order", db.log == ["pull", "commit", "ack"], str(db.log))
    check("every lease acked", q.acked == ["L1", "L2"])
    check("totals", totals["pulled"] == 2 and totals["new"] == 2 and totals["suppressed"] == 1, str(totals))

    db = FakeMailDB()
    db.fail_on = "INSERT INTO email_events"
    q = FakeQueue(db, [[{"lease_id": "L9", "body": _event("delivered", eid="e9")}]])
    try:
        E.pull_once(q, db.connect)
        check("a DB failure surfaces", False)
    except RuntimeError:
        check("a DB failure surfaces", True)
    check("and nothing is acked", q.acked == [] and "ack" not in db.log, str(db.log))
    check("the transaction was rolled back", "rollback" in db.log)


def test_queue_client_shapes():
    class Client:
        def __init__(self):
            self.calls = []

        def post(self, url, json=None, headers=None):
            self.calls.append((url, json, headers))

            class Resp:
                def raise_for_status(_):
                    pass

                def json(_):
                    return {"success": True, "result": {"messages": [{"lease_id": "x", "body": "{}"}]}}
            return Resp()
    c = Client()
    q = E.QueueClient("acct", "qid", "tok", client=c)
    msgs = q.pull(10, 5000)
    q.ack(["x"])
    check("pull path and body", c.calls[0][0].endswith("/accounts/acct/queues/qid/messages/pull")
          and c.calls[0][1] == {"batch_size": 10, "visibility_timeout_ms": 5000})
    check("ack path and body", c.calls[1][0].endswith("/messages/ack")
          and c.calls[1][1] == {"acks": [{"lease_id": "x"}], "retries": []})
    check("messages returned", msgs == [{"lease_id": "x", "body": "{}"}])
    check("token not in repr", "tok" not in repr(q))


def test_no_addresses_or_bodies_in_info_logs():
    import logging
    records = []

    class H(logging.Handler):
        def emit(self, rec):
            records.append(rec.getMessage())
    h = H()
    lg = logging.getLogger("backend.services.mail")
    lg.addHandler(h)
    lg.setLevel(logging.DEBUG)
    try:
        db = FakeMailDB()
        O.enqueue(db, "waitlist_approved", "private@example.com", {"email": "x@example.com"}, dedupe_key="p1")
        db.commit()
        D.dispatch(db.connect, ScriptedProvider(P.SendResult("sent", message_id="<p@x>")))
        E.apply_events(db, [E.parse_event(_event("complained", mid="<p@x>", eid="z",
                                                 recipient="private@example.com"), "x")])
    finally:
        lg.removeHandler(h)
    joined = "\n".join(records)
    check("logs name outbox ids and kinds", "outbox=1" in joined and "waitlist_approved" in joined)
    check("logs carry no address", "private@example.com" not in joined, joined)
    check("logs carry no subject or body", "account is ready" not in joined.lower())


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
