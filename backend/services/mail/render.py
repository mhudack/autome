"""Templates: HTML and plain text, rendered with string.Template.

Not Jinja2: it isn't a dependency here, and adding one needs a security
review for what amounts to substituting a handful of values. The templates
have no logic; a kind that needs some gets it in Python before rendering.

Values are HTML-escaped into the HTML part and pasted into the text part.
The one exception is a kind's `blocks` (support_reply_thread, HUD-118):
structured values its own function turns into a text form and an HTML form,
escaping every character it was given; render inserts those HTML forms as
they are, and never escapes a caller's value any other way.
A missing variable is an error (Template.substitute), never a blank. Nothing
loads remotely: no images, no tracking pixels, no rewritten links. A link
goes straight to our own page.
"""

from __future__ import annotations

import html
import os
from dataclasses import dataclass
from pathlib import Path
from string import Template
from urllib.parse import urlsplit

from .kinds import get_kind

TEMPLATE_DIR = Path(__file__).resolve().parent / "templates"

DEFAULT_FROM = "Autome <noreply@example.com>"
DEFAULT_REPLY_TO = "support@example.com"
DEFAULT_SITE_URL = "https://example.com"


def from_address() -> str:
    return os.environ.get("EMAIL_FROM") or DEFAULT_FROM


def reply_to_address() -> str:
    return os.environ.get("EMAIL_REPLY_TO") or DEFAULT_REPLY_TO


def site_url() -> str:
    """Our own public origin. FRONTEND_URL in production; the default
    elsewhere, so a local render never links to localhost in a real send."""
    url = (os.environ.get("EMAIL_SITE_URL") or os.environ.get("FRONTEND_URL") or "").rstrip("/")
    if not url.startswith("https://"):
        url = DEFAULT_SITE_URL
    return url


@dataclass(frozen=True)
class Rendered:
    subject: str
    html: str
    text: str


def base_context() -> dict:
    url = site_url()
    return {
        "site_url": url,
        "site_host": urlsplit(url).netloc,
        "sign_in_url": f"{url}/login",
    }


def _read(name: str) -> str:
    return (TEMPLATE_DIR / name).read_text(encoding="utf-8")


def template_names(kind: str) -> list[str]:
    return [f"{kind}.subject.txt", f"{kind}.txt", f"{kind}.html"]


# The only kinds whose `blocks` render inserts as HTML without escaping it
# again. Anything else carrying a blocks function is refused: a second kind
# with free text needs its own review, not just a Kind entry.
BLOCKS_KINDS = frozenset({"support_reply_thread", "weekly_digest"})


def render(kind: str, context: dict | None = None, unsubscribe_url: str | None = None) -> Rendered:
    """`unsubscribe_url` is the recipient's own link (mail/unsubscribe.py),
    which enqueue builds for a kind with a category; it is never a caller's
    context key. Without one (the operator preview), a category kind links
    to the unsubscribe page with no token, which unsubscribes no one."""
    k = get_kind(kind)
    if k.blocks is not None and k.name not in BLOCKS_KINDS:
        raise ValueError(f"{kind}: only {sorted(BLOCKS_KINDS)} may use blocks")
    context = dict(context or {})
    extra = set(context) - set(k.context_keys)
    if extra:
        raise ValueError(f"{kind}: context keys not allowed: {sorted(extra)}")
    for key, rule in k.values.items():
        if key not in context:
            continue
        v = context[key]
        if callable(rule):
            try:
                rule(v)
            except ValueError:
                raise ValueError(f"{kind}: {key} is not allowed") from None
        elif rule == "int":
            if isinstance(v, bool) or not str(v).isdigit() or int(v) <= 0:
                raise ValueError(f"{kind}: {key} must be a positive integer")
        elif v not in rule:
            raise ValueError(f"{kind}: {key} is not one of its allowed values")
    built = k.blocks(context) if k.blocks else {}
    values = {**base_context(), **{key: str(v) for key, v in context.items() if key not in built}}
    if k.category:
        values["unsubscribe_url"] = unsubscribe_url or f"{values['site_url']}/api/mail/unsubscribe"
    text_values = {**values, **{key: t for key, (t, _h) in built.items()}}

    subject = Template(_read(f"{kind}.subject.txt")).substitute(values)
    # One line, always: a newline in a subject is a header injection.
    subject = " ".join(subject.split())
    text = Template(_read(f"{kind}.txt")).substitute(text_values)
    escaped = {key: html.escape(v, quote=True) for key, v in values.items()}
    # Already escaped by the kind's own blocks function (mail/thread.py).
    escaped.update({key: h for key, (_t, h) in built.items()})
    body = Template(_read(f"{kind}.html")).substitute(escaped)
    page = Template(_read("layout.html")).substitute(
        {**escaped, "subject": html.escape(subject), "body": body})
    return Rendered(subject=subject, html=page, text=text)
