"""The support reply email's free text: the reply and the thread (HUD-118).

This is the one place an email carries what someone wrote. Every other kind
carries ids, fixed labels and links (CLAUDE.md, "Email"). `support_reply_thread`
carries the operator's reply and the earlier messages, and is sent only to a
person who opted in to replies in full: a separate, explicit opt-in with its
own recorded consent (services/support_email.py, HUD-118). Support text often
holds health data. There is deliberately no filter or redaction here; the
opt-in is the control, not a regex.

Pure: no database, no network. `support.add_operator_message` loads the
messages; this validates them and turns them into a plain-text block and an
HTML block in which every character of the person's text is escaped. The
render step inserts the HTML blocks as they are, so the escaping here is the
only escaping they get.
"""

from __future__ import annotations

import html
from datetime import datetime, timezone

# The same cap support.clean_message enforces on every stored message.
MAX_CHARS = 5000
# Earlier messages carried in one email, the most recent ones. A longer
# thread says how many it left out and links to the rest.
MAX_EARLIER = 50
AUTHORS = {"person": "You", "operator": "Autome"}
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_MESSAGE_KEYS = {"author", "created_at", "body"}


def check_text(v) -> None:
    """A Kind.values rule: the reply is a non-empty string within the cap."""
    if not isinstance(v, str) or not v.strip() or len(v) > MAX_CHARS:
        raise ValueError("must be text of 1 to 5,000 characters")


def check_thread(v) -> None:
    """A Kind.values rule: a list of messages, each exactly
    {author, created_at, body}, author 'person' or 'operator'."""
    if not isinstance(v, (list, tuple)):
        raise ValueError("must be a list of messages")
    for m in v:
        if not isinstance(m, dict) or set(m) != _MESSAGE_KEYS:
            raise ValueError("each message is exactly author, created_at and body")
        if m["author"] not in AUTHORS:
            raise ValueError("author must be person or operator")
        check_text(m["body"])
        _when(m["created_at"])


def _when(v) -> datetime:
    if isinstance(v, str):
        v = datetime.fromisoformat(v)
    if not isinstance(v, datetime):
        raise ValueError("created_at must be a timestamp")
    if v.tzinfo is None:
        v = v.replace(tzinfo=timezone.utc)
    return v.astimezone(timezone.utc)


def format_when(v) -> str:
    """en-US, in UTC and saying so: 'Oct 9, 2026, 2:05 PM UTC'. Built by
    hand, not strftime('%b'), so the server's locale can't change it."""
    d = _when(v)
    hour = d.hour % 12 or 12
    return f"{_MONTHS[d.month - 1]} {d.day}, {d.year}, {hour}:{d.minute:02d} {'AM' if d.hour < 12 else 'PM'} UTC"


def _html_text(s: str) -> str:
    """Escaped, with line breaks kept."""
    return html.escape(s, quote=True).replace("\r\n", "\n").replace("\n", "<br>\n")


def _quote(s: str) -> str:
    return "\n".join(f"> {line}" if line else ">" for line in s.replace("\r\n", "\n").split("\n"))


def blocks(context: dict) -> dict:
    """{name: (text, html)} for the template variables `reply` and
    `thread`. Earlier messages are oldest first; a thread longer than
    MAX_EARLIER keeps the most recent and counts the rest."""
    if "reply" not in context:
        raise ValueError("support_reply_thread: reply is required")
    reply = context["reply"]
    earlier = list(context.get("thread") or [])
    left_out = max(0, len(earlier) - MAX_EARLIER)
    earlier = earlier[left_out:]

    text_parts: list[str] = []
    html_parts: list[str] = []
    if earlier:
        text_parts.append("Earlier in this thread")
        html_parts.append('<p style="margin:24px 0 8px 0;font-weight:600;">Earlier in this thread</p>')
    if left_out:
        n = f"{left_out} earlier message{'s' if left_out != 1 else ''} not shown"
        text_parts.append(n)
        html_parts.append(f'<p style="margin:0 0 8px 0;color:#737373;">{n}</p>')
    for m in earlier:
        who = f"{AUTHORS[m['author']]}, {format_when(m['created_at'])}"
        text_parts.append(f"{who}:\n{_quote(m['body'])}")
        html_parts.append(
            f'<p style="margin:16px 0 4px 0;color:#737373;">{html.escape(who)}</p>\n'
            f'<blockquote style="margin:0;padding:0 0 0 12px;border-left:2px solid #e5e5e5;">'
            f'{_html_text(m["body"])}</blockquote>')
    return {
        "reply": (reply, _html_text(reply)),
        # The text form ends in a blank line when there is a thread, so the
        # template reads the same with and without one.
        "thread": ("\n\n".join(text_parts) + "\n\n" if text_parts else "", "\n".join(html_parts)),
    }
