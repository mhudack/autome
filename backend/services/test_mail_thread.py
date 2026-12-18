#!/usr/bin/env python3
"""The support reply email with the thread in it (HUD-118).

`python backend/services/test_mail_thread.py`. No database.

* The reply comes first, then the earlier messages oldest first, each
  attributed ("You" / "Autome") and dated en-US in UTC.
* Every character of what people wrote is escaped in the HTML part, once:
  no markup gets through, and nothing is escaped twice.
* The kind takes only request_id, reply and thread; a message is exactly
  {author, created_at, body}; anything else is refused at render.
* The subject never carries the text; the link to the thread stays.
* The operator preview renders it from its sample.
"""

import os
import sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.pop("FRONTEND_URL", None)
os.environ.pop("EMAIL_SITE_URL", None)

from backend.services.mail import kinds as K  # noqa: E402
from backend.services.mail import render as R  # noqa: E402
from backend.services.mail import thread as T  # noqa: E402

failures: list[str] = []
KIND = "support_reply_thread"


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


def refused(ctx) -> bool:
    try:
        R.render(KIND, ctx)
    except ValueError:
        return True
    return False


def _msg(author, when, body):
    return {"author": author, "created_at": when, "body": body}


THREAD = [
    _msg("person", "2026-10-01T09:00:00+00:00", "first: the page is blank"),
    _msg("operator", datetime(2026, 10, 2, 13, 30, tzinfo=timezone.utc), "second: which page?"),
    _msg("person", "2026-10-03T00:05:00+00:00", "third: Settings"),
]


def test_thread_in_order_attributed_and_dated():
    r = R.render(KIND, {"request_id": 42, "reply": "fourth: fixed now", "thread": THREAD})
    t = r.text
    pos = [t.find(s) for s in ("fourth: fixed now", "Earlier in this thread", "first:", "second:", "third:")]
    check("text: reply, then earlier messages oldest first", all(p >= 0 for p in pos) and pos == sorted(pos), pos)
    check("text: each message attributed and dated en-US in UTC",
          "You, Oct 1, 2026, 9:00 AM UTC:\n> first: the page is blank" in t
          and "Autome, Oct 2, 2026, 1:30 PM UTC:\n> second: which page?" in t
          and "You, Oct 3, 2026, 12:05 AM UTC:\n> third: Settings" in t, t)
    h = r.html
    hpos = [h.find(s) for s in ("fourth: fixed now", "first:", "second:", "third:")]
    check("HTML: same order", all(p >= 0 for p in hpos) and hpos == sorted(hpos), hpos)
    check("HTML: attributed and dated", "You, Oct 1, 2026, 9:00 AM UTC</p>" in h
          and "Autome, Oct 2, 2026, 1:30 PM UTC</p>" in h)
    check("link to the thread in both parts",
          "https://example.com/support/42" in t and 'href="https://example.com/support/42"' in h)
    check("no thread, no 'Earlier' heading",
          "Earlier" not in R.render(KIND, {"request_id": 1, "reply": "x", "thread": []}).text)


def test_dates():
    check("noon is PM", T.format_when("2026-08-16T12:00:00+00:00") == "Aug 16, 2026, 12:00 PM UTC")
    check("midnight is 12 AM", T.format_when("2026-08-16T00:07:00+00:00") == "Aug 16, 2026, 12:07 AM UTC")
    check("another zone is shown in UTC",
          T.format_when("2026-08-16T10:00:00+01:00") == "Aug 16, 2026, 9:00 AM UTC")
    check("a naive time is taken as UTC", T.format_when(datetime(2026, 1, 2, 3, 4)) == "Jan 2, 2026, 3:04 AM UTC")


def test_html_is_escaped_once():
    nasty = '<script>alert(1)</script> & "quotes" \'single\' <a href="https://evil.test">x</a>'
    r = R.render(KIND, {"request_id": 7, "reply": nasty,
                        "thread": [_msg("person", "2026-10-01T09:00:00+00:00", nasty + "\nline two")]})
    h = r.html
    check("no markup from the text survives", "<script" not in h and "evil.test\">" not in h
          and 'href="https://evil.test"' not in h)
    check("escaped exactly once", h.count("&lt;script&gt;") == 2 and "&amp;lt;" not in h
          and "&amp; &quot;quotes&quot; &#x27;single&#x27;" in h, h)
    check("line breaks kept as <br>", "&lt;/a&gt;<br>\nline two" in h)
    check("the text part has the text as written", nasty in r.text and "> line two" in r.text)
    check("the subject never has the text", r.subject == "Support request #7: new reply", r.subject)


def test_text_part_is_never_html_escaped():
    """Only the HTML part is escaped. The plain-text part carries the text
    as written, and its quote marks are a literal '> ', not '&gt; '."""
    raw = "a < b > c & d"
    ctx = {"request_id": 5, "reply": f"reply: {raw}",
           "thread": [_msg("person", "2026-10-01T09:00:00+00:00", f"earlier: {raw}")]}
    r = R.render(KIND, ctx)
    check("text: the reply is raw", f"reply: {raw}" in r.text, r.text)
    check("text: earlier lines are quoted with a literal '> '", f"\n> earlier: {raw}\n" in r.text, r.text)
    check("text: no HTML entities", "&gt;" not in r.text and "&lt;" not in r.text and "&amp;" not in r.text, r.text)
    check("HTML: the same text is escaped", "a &lt; b &gt; c &amp; d" in r.html and raw not in r.html)
    from backend.routers import email_admin as A
    sample = A.preview(KIND, "text", user=None)
    body = sample.body.decode()
    check("text preview is text/plain", sample.media_type == "text/plain")
    check("text preview: literal '> ', no entities",
          "\n> The export button" in body and "&gt;" not in body and "&amp;" not in body and "&#x27;" not in body,
          body)


def test_allowed_keys_enforced():
    k = K.KINDS[KIND]
    check("context keys are exactly request_id, reply, thread",
          k.context_keys == frozenset({"request_id", "reply", "thread"}))
    check("no category (account notice, no unsubscribe)", k.category is None)
    check("not retried after an unknown outcome", k.retry_unknown is False)
    ok = {"request_id": 1, "reply": "x", "thread": []}
    check("a valid context renders", not refused(ok))
    cases = {
        "an extra key": {**ok, "email": "a@example.com"},
        "a request_id that isn't a number": {**ok, "request_id": "one"},
        "an empty reply": {**ok, "reply": "   "},
        "a reply over 5,000 characters": {**ok, "reply": "x" * 5001},
        "a reply that isn't text": {**ok, "reply": 5},
        "a thread that is a string": {**ok, "thread": "earlier"},
        "a message with an extra field": {**ok, "thread": [{**THREAD[0], "user_id": 3}]},
        "a message missing a field": {**ok, "thread": [{"author": "person", "body": "x"}]},
        "an unknown author": {**ok, "thread": [{**THREAD[0], "author": "system"}]},
        "an unparseable date": {**ok, "thread": [{**THREAD[0], "created_at": "yesterday"}]},
        "an empty message": {**ok, "thread": [{**THREAD[0], "body": ""}]},
    }
    for label, ctx in cases.items():
        check(f"refuses {label}", refused(ctx))
    try:
        R.render(KIND, {"request_id": 1, "thread": []})
        check("a missing reply refuses to render", False)
    except (KeyError, ValueError):
        check("a missing reply refuses to render", True)


def test_long_thread_keeps_the_most_recent():
    n = T.MAX_EARLIER + 3
    thread = [_msg("person", f"2026-10-01T09:{i % 60:02d}:00+00:00", f"message number {i:03d}") for i in range(n)]
    r = R.render(KIND, {"request_id": 1, "reply": "x", "thread": thread})
    check("the oldest beyond the cap are left out, and counted",
          "message number 002" not in r.text and "message number 003" in r.text
          and f"message number {n - 1:03d}" in r.text and "3 earlier messages not shown" in r.text)


def test_preview_renders_the_sample():
    from backend.routers import email_admin as A
    txt = A.preview(KIND, "text", user=None).body.decode()
    check("text preview has subject, reply and thread",
          txt.startswith("Subject: Support request #123: new reply\n\n")
          and "Replies to this email don't reach this thread.\n\nReply in Autome:" in txt
          and "export button" in txt and "Earlier in this thread" in txt, txt)
    page = A.preview(KIND, "html", user=None)
    check("HTML preview renders under the no-load CSP",
          b"Earlier in this thread" in page.body and "default-src 'none'" in page.headers["content-security-policy"])
    print("\n--- preview (text) ---\n" + txt + "--- end ---")


def test_support_queues_the_thread_kind():
    import inspect
    from backend.services import support as S
    src = inspect.getsource(S.add_operator_message)
    check("operator replies queue the thread kind only with the opt-in",
          "kind_for(conn, owner_id)" in src and '"support_reply_thread"' in src and '"support_reply"' in src)
    check("earlier messages are the owner's, from _messages", "_messages(conn, owner_id" in src)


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
