"""Every kind of email this service sends, and the rules each one carries.

A kind is a template plus three decisions:

* `context_keys` — the only names a caller may pass. Anything else is
  refused at enqueue, so a value can't ride into a message by being passed
  along. Only the kinds below named as exceptions take health data (CLAUDE.md,
  "Email"); the guard test in test_mail_templates.py fails on names that
  look like it elsewhere. One kind, support_reply_thread, carries free text the person and an operator wrote,
  and only to a person who opted in to it (HUD-118); see it below.
  weekly_digest (HUD-43, HUD-394) carries the person's own numbers, from a
  fixed list of metrics, and never a genetic result, a condition or a
  medication.
* `retry_unknown` — whether a message whose outcome is unknown (a timeout
  after the request went out) may be sent again. The REST API has no
  idempotency key, so a retry may deliver twice. Fine for a weekly digest;
  never for a security notice, where a duplicate reads like a second event.
* `before_send` — rare: the dispatcher's last check before the provider
  call. Only support_reply_thread (support_email.py) and weekly_digest
  (services/weekly_digest.py) have one.
* `blocks` — rare: a function that turns structured context (a list of
  messages, a list of facts) into a text form and an already-escaped HTML
  form. Only support_reply_thread (mail/thread.py) and weekly_digest
  (services/weekly_digest.py) have one.
* `category` — the unsubscribe category, or None for transactional and
  account mail, which carries no unsubscribe (CLAUDE.md: security and
  account notices have none). A kind with a category is skipped for
  addresses that opted out of it, and carries one-click List-Unsubscribe
  headers and a visible `${unsubscribe_url}` link in both its templates
  (mail/unsubscribe.py; enqueue adds them, test_mail_templates.py checks
  the templates).

Adding promotional content to a transactional kind makes it marketing: a
"you're in" that also announces a feature, or a confirmation with a "while
you wait, try…", needs an unsubscribe and, for marketing, consent, and it
can't go through Cloudflare Email Service (its terms exclude marketing).
Keep transactional kinds to the one thing that happened.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional

from . import thread as _thread
from .. import weekly_digest as _digest


@dataclass(frozen=True)
class Kind:
    name: str
    context_keys: frozenset = field(default_factory=frozenset)
    retry_unknown: bool = False
    category: Optional[str] = None
    # What the operator preview renders with. Same keys a caller could pass.
    sample: dict = field(default_factory=dict)
    # key -> "int" (a positive integer) or a frozenset of the only values it
    # may take. Checked at render, so a kind that names a request by number
    # can't be handed a sentence instead (HUD-68: no message text, ever).
    values: dict = field(default_factory=dict)
    # context -> {template variable: (text, html)}. See the module docstring.
    blocks: Optional[Callable[[dict], dict]] = None
    # (conn, claimed outbox row) -> None to send as queued, or a change the
    # dispatcher applies first: {"drop": reason} or new {kind, subject,
    # html, text}. Only support_reply_thread has one: the opt-in is checked
    # again at send time.
    before_send: Optional[Callable] = None
    # Goes only to the account's own address: enqueue refuses a kind with this
    # set unless the user id's account has exactly that address, and
    # before_send checks it again (weekly_digest, HUD-43).
    own_address: bool = False


# The four support kinds as the operator alert names them (HUD-68). The
# enum is what's stored; this is the only text that reaches the subject.
def _support_reply_recheck(conn, row):
    # Imported late: the mail package mustn't load the support services at
    # import time.
    from ..support_email import recheck_before_send
    return recheck_before_send(conn, row)


SUPPORT_KIND_LABELS = {
    "problem": "Something's wrong",
    "question": "A question",
    "idea": "An idea",
    "other": "Other",
}


KINDS: dict[str, Kind] = {
    # Someone joined the waitlist (first join only). Transactional: they asked.
    "waitlist_confirmation": Kind("waitlist_confirmation"),
    # An operator approved them: the account notice that finishes HUD-19.
    # `email` is the address they were approved under, the Google account to
    # sign in with.
    "waitlist_approved": Kind("waitlist_approved", context_keys=frozenset({"email"}),
                              sample={"email": "preview@example.com"}),  # rendered, never sent
    # A requested export finished (HUD-34). An account notice: no
    # unsubscribe, and nothing about what is in the archive — a link to the
    # site, where the download is behind sign-in.
    "export_ready": Kind("export_ready"),
    # A DNA upload finished, or failed (HUD-302). Account notices: no
    # unsubscribe, and nothing about the genome: no source, no counts, no
    # findings. One of each per upload (dedupe dna_ready:<job>, dna_failed:<job>);
    # services/dna_notify.py decides when. Not retry_unknown is deliberate.
    "dna_ready": Kind("dna_ready"),
    "dna_failed": Kind("dna_failed"),
    # The account was deleted (HUD-34). A security and account notice: no
    # unsubscribe, no link, nothing about what was deleted. Queued in the
    # transaction that deleted the rows, so it is the one email record left;
    # account_data.prune_deletion_notices deletes it 30 days after it reaches
    # a final status, keeping only sent/failed on the deletion record.
    "account_deleted": Kind("account_deleted"),
    # A new support request, to each address on OPERATORS (HUD-68). An
    # account notice: no unsubscribe. The person is a user id, the request a
    # number, the kind one of four fixed labels; what they wrote is never in
    # it, because support text is health data (CLAUDE.md, "Email").
    "support_request_operator": Kind(
        "support_request_operator",
        context_keys=frozenset({"request_id", "user_id", "kind_label"}),
        sample={"request_id": 123, "user_id": 79, "kind_label": "Something's wrong"},
        values={"request_id": "int", "user_id": "int",
                "kind_label": frozenset(SUPPORT_KIND_LABELS.values())}),
    # An operator replied (HUD-68). An account notice: says there is a reply
    # and links to the thread, never what the reply says. What everyone gets
    # unless they opted in to replies in full; also what a queued
    # support_reply_thread becomes if the opt-in is withdrawn before it goes.
    "support_reply": Kind(
        "support_reply", context_keys=frozenset({"request_id"}),
        sample={"request_id": 123}, values={"request_id": "int"}),
    # An operator replied, to a person who OPTED IN to replies in full
    # (HUD-118; support_email.py). FREE TEXT UNDER A RECORDED OPT-IN: unlike
    # every other kind, this one carries what the person and the operator
    # wrote, which may include health data. CLAUDE.md ("Email") allows that
    # only as a separate, explicit opt-in per person with its own consent;
    # support_email_consents records it (which wording, when given, when
    # withdrawn). Sent only to the request owner's address. No filter or
    # redaction is applied, on purpose. `reply` is the operator's message;
    # `thread` the earlier messages, oldest first, each
    # {author, created_at, body}.
    #
    # The opt-in is checked when the reply is queued and again just before
    # it is sent (before_send): withdrawn in between, the row is rewritten to
    # support_reply and that is what goes.
    #
    # An account notice: no category, no unsubscribe, like support_reply.
    # Not retry_unknown: a duplicate would be a second copy of free text
    # through the provider, and would read as a second reply. A send whose
    # outcome is unknown stays unknown; the reply is in the app, and the
    # push already said so.
    "support_reply_thread": Kind(
        "support_reply_thread", context_keys=frozenset({"request_id", "reply", "thread"}),
        sample={
            "request_id": 123,
            "reply": "Thanks for the report. The export button works again now; "
                     "try it once more and tell us if it still spins.\n\nMike",
            "thread": [
                {"author": "person", "created_at": "2026-10-09T14:05:00+00:00",
                 "body": "The export button on the Settings page spins and never finishes."},
                {"author": "operator", "created_at": "2026-10-09T16:40:00+00:00",
                 "body": "Sorry about that. Which browser were you using?"},
                {"author": "person", "created_at": "2026-10-10T08:12:00+00:00",
                 "body": "Safari on a Mac. It's the same on my iPhone."},
            ]},
        values={"request_id": "int", "reply": _thread.check_text, "thread": _thread.check_thread},
        blocks=_thread.blocks, before_send=_support_reply_recheck),
    # The daily gratitude prompt by email (HUD-320): sent only when the
    # person has no phone or browser that took the push (services/notify.py).
    # A reminder, so it has a category and an unsubscribe. No context: the
    # subject and body are fixed, and say nothing about what anyone wrote.
    # Not retry_unknown: a second copy of a reminder is noise.
    "gratitude_prompt": Kind("gratitude_prompt", category="reminders"),
    # The weekly digest (HUD-43; HUD-394 is the rule that lets it carry the
    # person's own numbers). The second kind, after support_reply_thread,
    # whose body is not fixed text: a list of facts, each a metric id from
    # services/weekly_digest.METRICS and plain numbers, which `blocks` turns
    # into fixed sentences. Never a genetic result, a condition or a
    # medication: a metric id outside the list is refused. Bodies hold health
    # data for 30 days (mail/retention.py); email_outbox is in no reader grant.
    # Sent only to the account's own address (own_address, checked at enqueue
    # and in before_send). A reminder-class kind: category "digest", visible
    # unsubscribe and one-click headers. Not retry_unknown: a duplicate is a
    # second disclosure.
    "weekly_digest": Kind(
        "weekly_digest", context_keys=frozenset({"facts", "period"}), category="digest", own_address=True,
        sample={"facts": [
            {"metric": "sleep_hours", "value": 6.9, "prior": 7.8},
            {"metric": "hrv", "value": 48, "prior": 52},
            {"metric": "steps", "value": 8412, "prior": 7950},
            {"metric": "workouts", "value": 3, "prior": 4},
            {"metric": "calories", "value": 2140, "prior": 2290, "days": 6},
            {"metric": "alcohol_drinks", "value": 7},
            {"metric": "alcohol_sleep", "with": 6.2, "without": 7.4, "nights_with": 3, "nights_without": 3},
            {"metric": "lab", "marker": "ldl_cholesterol", "value": 3.1, "month": 10, "day": 21, "unit": "mmol/L"},
            {"metric": "retest", "value": 1},
        ], "period": "Oct 19 to Oct 25"},
        values={"facts": _digest.check_facts, "period": _digest.check_period}, blocks=_digest.blocks,
        before_send=_digest.recheck_before_send),
}


def get_kind(name: str) -> Kind:
    try:
        return KINDS[name]
    except KeyError:
        raise ValueError(f"unknown email kind {name!r}") from None
