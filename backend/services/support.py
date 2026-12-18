"""Support and feedback: requests, threads, grants, drafts (HUD-68).

What people write to support often contains health data ("my ferritin shows
12 but the lab says 120"), so it is held to the same standard as their
records. The security checklist is docs/plans/hud-68-support.security.md
(S1–S18); the API the app calls is docs/plans/hud-68-support-api.md.

The rules this module carries:

* Every row carries the OWNER's user_id. Every person-side function takes
  the session's user id and filters on it; another person's request,
  message, attachment or grant is the same "not found" as a missing one.
* Text (S10): NFC-normalized, HTML tags removed, Cc/Cf characters removed
  (newline and tab kept), at most 5,000 characters, enforced here.
* Text never reaches a log line, an exception message, analytics, push,
  email or Linear (S11), with one exception: support_reply_thread carries
  the reply and earlier messages, only to the request owner's address and
  only with their recorded opt-in (HUD-118, support_email.py).
  Errors are SupportError(code) with a fixed code.
* Limits are counted in the database (S14), so they hold across web, iOS,
  MCP and a reload: 10 sent requests, 20 drafts and 50 person messages per
  rolling 24 hours; 200 granted reads per request.
* Email (S15) goes through the outbox in the writing transaction: the
  operator alert names the request number, the user id and one of four
  kind labels and has no text; the person's email says there is a reply,
  or, if they opted in, carries the reply and the earlier messages
  (support_reply_thread, HUD-118).
* Grants (S3): 7 days, or until the request is resolved, whichever comes
  first; checked in the read query on every read; at most one live grant
  per request; only the owner grants or revokes; resolving revokes and
  reopening doesn't restore.
* Operator reads (S6, the mechanism in the checklist): `granted_read` takes
  the request id alone. In one transaction it loads the grant's stored
  reference, checks the grant is live in SQL, runs the fixed resolver, gates
  APOE by the owner's preference, writes the access-log row, commits, and
  only then returns the rows. No log row, no data.
* Drafts (S12): what `send_feedback` saves. Immutable, 24 hours, invisible
  to operators, no alert. Sent only by `send_draft`, which the router calls
  from a cookie session with a CSRF check, bound to the draft's id and
  content hash.
* Retention (S18): drafts 24 hours; everything else 2 years after the
  request is resolved (`prune`). The person can close a request; one with
  no activity for 90 days resolves itself, so every request reaches the end.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import secrets
import threading
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable, Optional

from . import support_records as REC
from .support_images import ImageRefused, clean_screenshot, write_private

logger = logging.getLogger(__name__)

# ─── Enums and limits ─────────────────────────────────────────────────

KINDS = ("problem", "question", "idea", "other")
ENTRIES = ("menu", "cmdk", "record", "mcp")
PLATFORMS = ("web", "ios")
STATUSES = ("open", "waiting", "resolved")

MAX_CHARS = 5000
REQUESTS_PER_DAY = 10
DRAFTS_PER_DAY = 20
MESSAGES_PER_DAY = 50
READS_PER_REQUEST = 200
ATTACHMENTS_PER_REQUEST = 5
GRANT_DAYS = 7
DRAFT_HOURS = 24
RETENTION_DAYS = 730          # 2 years after resolution (HUD-60's policy names it)
IDLE_RESOLVE_DAYS = 90        # an untouched request resolves itself, so retention always ends
MCP_PAGE = "Your AI"          # route_template of a request sent from a send_feedback draft


class SupportError(Exception):
    """A refusal with a fixed code. Never carries the person's text."""

    STATUS = {
        "not_found": 404, "message_empty": 400, "message_too_long": 400, "bad_kind": 400,
        "bad_entry": 400, "bad_status": 400, "bad_scope": 400, "bad_metadata": 400,
        "no_reference": 400, "no_import": 400, "rate_limited": 429, "no_grant": 403,
        "read_limit": 429, "draft_expired": 410, "draft_changed": 409, "draft_used": 409,
        "too_many_attachments": 409, "resolved": 409,
        "too_large": 413, "unsupported_type": 415, "unreadable": 400, "too_many_pixels": 413,
    }

    def __init__(self, code: str, limit: Optional[str] = None):
        super().__init__(code)
        self.code = code
        # For rate_limited: which limit ('requests', 'messages', 'drafts'),
        # so the copy can say what it is. An enum, never a value.
        self.limit = limit

    @property
    def status(self) -> int:
        return self.STATUS.get(self.code, 400)


# ─── Text ─────────────────────────────────────────────────────────────

_TAG = re.compile(r"<[^<>]*>")
_KEEP = {"\n", "\t"}


def clean_message(text: Any) -> str:
    """The stored form of a message: NFC, line endings to \\n, HTML tags out
    (repeatedly, so `<<b>script>` doesn't reassemble), Cc and Cf characters
    out except newline and tab, trimmed. Refuses empty and over 5,000."""
    if not isinstance(text, str):
        raise SupportError("message_empty")
    s = unicodedata.normalize("NFC", text).replace("\r\n", "\n").replace("\r", "\n")
    for _ in range(10):
        stripped = _TAG.sub("", s)
        if stripped == s:
            break
        s = stripped
    s = "".join(ch for ch in s if ch in _KEEP or unicodedata.category(ch) not in ("Cc", "Cf", "Cs"))
    s = re.sub(r"\n{4,}", "\n\n\n", s).strip()
    if not s:
        raise SupportError("message_empty")
    if len(s) > MAX_CHARS:
        raise SupportError("message_too_long")
    return s


# ─── Metadata ─────────────────────────────────────────────────────────

_VERSION = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.+_-]{0,39}$")
_COMMIT = re.compile(r"^[0-9a-f]{7,40}$")
_PLATFORM_VERSION = re.compile(r"^[0-9A-Za-z][0-9A-Za-z. _()+-]{0,39}$")
_SEGMENT = re.compile(r"^(:[a-z][a-z_]{0,30}|[a-z][a-z0-9-]{0,40})$")
# The literal path words of the app's routes (frontend/src/AppRoutes.tsx).
# A route template keeps only these and `:param`s; every other segment —
# an id, an rsID, a gene or biomarker name (`/dna/gene/apoe`,
# `/biomarkers/ferritin`) — becomes `:id`. A word missing here is only
# masked, never leaked; test_support.py names any route word not listed.
ROUTE_WORDS = frozenset("""
actions add admin agent biological-age biomarkers blood blood-pressure blood-tests books browser chat clingen
clinical claude connect correlations costs daily diagnostics diary dna doctor drafts exercise food food-goals gene genes genome goals
glp1 graph gratitude gwas habits health-history imaging important insights jobs lab-tests links location log mood
narrative newtab operator other-tests oura pharmacogenomics polygenic-risk privacy profile recommendations return scales
screen-time search settings summary supplements support team team-goals terms tooling traits transcripts upload variant variants
waitlist wallets welcome wiki withings workouts
""".split())


def route_template(v: Any) -> Optional[str]:
    """A route template (`/biomarkers/:id`), never a URL: no query, no
    fragment, and only the app's own route words (ROUTE_WORDS) and `:param`s
    kept: every other segment becomes `:id`, so `/variants/rs429358`,
    `/dna/gene/apoe` and `/biomarkers/ferritin` arrive as `/variants/:id`,
    `/dna/gene/:id` and `/biomarkers/:id`."""
    if v in (None, ""):
        return None
    if not isinstance(v, str) or len(v) > 200 or not v.startswith("/"):
        raise SupportError("bad_metadata")
    path = v.split("?", 1)[0].split("#", 1)[0]
    out = []
    for seg in path.split("/")[1:]:
        if seg == "":
            continue
        keep = (seg.startswith(":") and _SEGMENT.match(seg)) or seg in ROUTE_WORDS
        out.append(seg if keep else ":id")
    if len(out) > 8:
        raise SupportError("bad_metadata")
    return "/" + "/".join(out)


def clean_metadata(meta: Optional[dict]) -> dict:
    """The auto-attached fields, exactly these and nothing else: app version
    and commit, platform and its version, route template."""
    meta = meta or {}
    if not isinstance(meta, dict):
        raise SupportError("bad_metadata")
    out = {"app_version": None, "app_commit": None, "platform": None,
           "platform_version": None, "route_template": None}
    v = meta.get("app_version")
    if v not in (None, ""):
        if not isinstance(v, str) or not _VERSION.match(v):
            raise SupportError("bad_metadata")
        out["app_version"] = v
    v = meta.get("app_commit")
    if v not in (None, ""):
        if not isinstance(v, str) or not _COMMIT.match(v.lower()):
            raise SupportError("bad_metadata")
        out["app_commit"] = v.lower()
    v = meta.get("platform")
    if v not in (None, ""):
        if v not in PLATFORMS:
            raise SupportError("bad_metadata")
        out["platform"] = v
    v = meta.get("platform_version")
    if v not in (None, ""):
        if not isinstance(v, str) or not _PLATFORM_VERSION.match(v):
            raise SupportError("bad_metadata")
        out["platform_version"] = v
    out["route_template"] = route_template(meta.get("route_template"))
    return out


# ─── Small helpers ────────────────────────────────────────────────────


def _plain(v):
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    return v


def _d(r) -> dict:
    return {k: _plain(v) for k, v in dict(r).items()}


def _lock(conn, user_id: int) -> None:
    """Serialize one person's writes so a count-then-insert limit holds."""
    conn.execute("SELECT pg_advisory_xact_lock(%s, %s)", (6800, int(user_id)))


def _count(conn, sql: str, params) -> int:
    r = conn.execute(sql, params).fetchone()
    return int((dict(r) if r else {}).get("n") or 0)


def _owner_email(conn, user_id: int) -> Optional[str]:
    r = conn.execute("SELECT email FROM users WHERE id = %s", (user_id,)).fetchone()
    return (r["email"] or None) if r else None


def operator_addresses() -> list[str]:
    from ..auth.config import auth_config
    return [a.strip().lower() for a in (auth_config.operators or []) if a and a.strip()]


def _operator_user_ids(conn) -> list[int]:
    addrs = operator_addresses()
    if not addrs:
        return []
    rows = conn.execute("SELECT DISTINCT user_id FROM user_identities WHERE lower(email) = ANY(%s) "
                        "UNION SELECT id FROM users WHERE lower(email) = ANY(%s)",
                        (addrs, addrs)).fetchall()
    return sorted({int(dict(r)["user_id"]) for r in rows if dict(r).get("user_id") is not None})


# ─── After commit: analytics and push ─────────────────────────────────
#
# Both are fixed strings and enums. The functions are module attributes so
# the tests can swap them out.


def _capture(user_id: Optional[int], event: str, props: dict) -> None:
    try:
        from . import analytics
        if user_id:
            analytics.capture_user(user_id, event, props)
    except Exception:  # noqa: BLE001
        logger.debug("support: analytics capture failed")


def _push(user_id: int, title: str, body: str, url: str) -> None:
    def run():
        try:
            from .push import send_push
            send_push(user_id, title, body, {"url": url})
        except Exception:  # noqa: BLE001
            logger.warning("support: push failed for user %s", user_id)
    from . import db_context
    db_context.spawn(run, as_user_id=user_id, name="support-push")


def _kick() -> None:
    try:
        from .mail import kick_after_commit
        kick_after_commit()
    except Exception:  # noqa: BLE001
        logger.warning("support: mail kick failed; cron will send")


# ─── Creating a request ──────────────────────────────────────────────


@dataclass
class Created:
    id: int
    kind: str
    entry: str
    operator_user_ids: list
    owner_email: Optional[str]


def _check_kind(kind: Any) -> str:
    if kind not in KINDS:
        raise SupportError("bad_kind")
    return kind


def _insert_request(conn, user_id: int, kind: str, body: str, entry: str, meta: dict,
                    ref: Optional[REC.Reference]) -> int:
    """The request, its first message and the operator alerts, in the
    caller's transaction. The caller holds the person's lock."""
    n = _count(conn, "SELECT count(*) AS n FROM support_requests WHERE user_id = %s "
                     "AND created_at > now() - interval '24 hours'", (user_id,))
    if n >= REQUESTS_PER_DAY:
        raise SupportError("rate_limited", "requests")
    n = _count(conn, "SELECT count(*) AS n FROM support_messages WHERE user_id = %s "
                     "AND author = 'person' AND created_at > now() - interval '24 hours'", (user_id,))
    if n >= MESSAGES_PER_DAY:
        raise SupportError("rate_limited", "messages")
    row = conn.execute(
        "INSERT INTO support_requests (user_id, kind, entry, app_version, app_commit, platform, "
        "platform_version, route_template, ref_table, ref_id, person_seen_at) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now()) RETURNING id",
        (user_id, kind, entry, meta["app_version"], meta["app_commit"], meta["platform"],
         meta["platform_version"], meta["route_template"],
         ref.table if ref else None, ref.id if ref else None)).fetchone()
    rid = int(row["id"])
    conn.execute("INSERT INTO support_messages (user_id, request_id, author, body) "
                 "VALUES (%s, %s, 'person', %s)", (user_id, rid, body))
    from .mail import enqueue
    from .mail.kinds import SUPPORT_KIND_LABELS
    for i, addr in enumerate(operator_addresses()):
        key = f"support:new:{rid}" if i == 0 else f"support:new:{rid}:{i}"
        try:
            enqueue(conn, "support_request_operator", addr,
                    {"request_id": rid, "user_id": user_id, "kind_label": SUPPORT_KIND_LABELS[kind]},
                    dedupe_key=key, user_id=user_id)
        except ValueError:
            # An unusable OPERATORS entry. The request still stands; the
            # inbox shows it.
            logger.error("support: operator alert not queued for request %s (bad address)", rid)
    return rid


def create_request(conn, user_id: int, kind: Any, message: Any, entry: Any,
                   meta: Optional[dict] = None, ref_table: Any = None, ref_id: Any = None) -> Created:
    """A request from the person's own session (web or iOS). Commits."""
    kind = _check_kind(kind)
    if entry not in ("menu", "cmdk", "record"):
        # 'mcp' is reached only through send_draft.
        raise SupportError("bad_entry")
    body = clean_message(message)
    meta = clean_metadata(meta)
    ref = None
    if ref_table is not None or ref_id is not None:
        try:
            ref = REC.check_reference(conn, user_id, ref_table, ref_id)
        except REC.RecordUnavailable:
            raise SupportError("not_found") from None
    elif entry == "record":
        raise SupportError("no_reference")
    try:
        _lock(conn, user_id)
        rid = _insert_request(conn, user_id, kind, body, entry, meta, ref)
        ops = _operator_user_ids(conn)
        email = _owner_email(conn, user_id)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    _after_create(rid, user_id, kind, entry, ops, email)
    return Created(rid, kind, entry, ops, email)


def _after_create(rid: int, user_id: int, kind: str, entry: str, ops: list, email: Optional[str]):
    from .mail.kinds import SUPPORT_KIND_LABELS
    _kick()
    _capture(user_id, "support_request_sent", {"kind": kind, "entry": entry})
    for op in ops:
        _push(op, "New support request",
              f"New support request #{rid} from user {user_id} ({SUPPORT_KIND_LABELS[kind]})",
              f"/operator/support/{rid}")


# ─── Reading: the person ──────────────────────────────────────────────

_REQUEST_COLUMNS = ("id, user_id, kind, status, entry, app_version, app_commit, platform, "
                    "platform_version, route_template, ref_table, ref_id, created_at, updated_at, "
                    "resolved_at, person_seen_at")


def _own_request(conn, user_id: int, rid: Any, lock: bool = False) -> dict:
    try:
        n = REC.parse_id(rid)
    except REC.RecordUnavailable:
        raise SupportError("not_found") from None
    r = conn.execute(f"SELECT {_REQUEST_COLUMNS} FROM support_requests WHERE id = %s AND user_id = %s"
                     + (" FOR UPDATE" if lock else ""), (n, user_id)).fetchone()
    if not r:
        raise SupportError("not_found")
    return dict(r)


def _any_request(conn, rid: Any, lock: bool = False) -> dict:
    try:
        n = REC.parse_id(rid)
    except REC.RecordUnavailable:
        raise SupportError("not_found") from None
    r = conn.execute(f"SELECT {_REQUEST_COLUMNS} FROM support_requests WHERE id = %s"
                     + (" FOR UPDATE" if lock else ""), (n,)).fetchone()
    if not r:
        raise SupportError("not_found")
    return dict(r)


def list_requests(conn, user_id: int) -> list[dict]:
    rows = conn.execute(
        "SELECT r.id, r.kind, r.status, r.entry, r.ref_table, r.ref_id, r.created_at, r.updated_at, "
        "r.resolved_at, "
        "(SELECT count(*) FROM support_messages m WHERE m.request_id = r.id AND m.user_id = r.user_id "
        " AND m.author = 'operator' AND m.created_at > COALESCE(r.person_seen_at, r.created_at)) AS unread, "
        "(SELECT count(*) FROM support_messages m WHERE m.request_id = r.id AND m.user_id = r.user_id) "
        " AS message_count, "
        "(SELECT m.body FROM support_messages m WHERE m.request_id = r.id AND m.user_id = r.user_id "
        " ORDER BY m.id LIMIT 1) AS first_body "
        "FROM support_requests r WHERE r.user_id = %s ORDER BY r.updated_at DESC, r.id DESC LIMIT 200",
        (user_id,)).fetchall()
    return [_with_preview(_d(r)) for r in rows]


PREVIEW_CHARS = 120


def preview(text: Any, limit: int = PREVIEW_CHARS) -> Optional[str]:
    """The start of a stored message for a list row: plain text (bodies are
    stored stripped), whitespace collapsed, cut on a word boundary with an
    ellipsis. Health data like the body itself: it goes only to the lists'
    JSON, never into a log, an email or a push."""
    if not isinstance(text, str):
        return None
    t = " ".join(text.split())
    if len(t) <= limit:
        return t or None
    cut = t[:limit + 1]
    space = cut.rfind(" ")
    cut = cut[:space] if space > limit // 2 else t[:limit]
    return cut.rstrip(" ,.;:-") + "…"


def _with_preview(d: dict) -> dict:
    d["preview"] = preview(d.pop("first_body", None))
    return d


def unread_count(conn, user_id: int) -> int:
    return _count(conn,
                  "SELECT count(*) AS n FROM support_messages m JOIN support_requests r "
                  "ON r.id = m.request_id AND r.user_id = m.user_id "
                  "WHERE m.user_id = %s AND m.author = 'operator' "
                  "AND m.created_at > COALESCE(r.person_seen_at, r.created_at)", (user_id,))


def _messages(conn, owner_id: int, rid: int) -> list[dict]:
    return [_d(r) for r in conn.execute(
        "SELECT id, author, body, created_at FROM support_messages "
        "WHERE request_id = %s AND user_id = %s ORDER BY id", (rid, owner_id)).fetchall()]


def _attachments(conn, owner_id: int, rid: int) -> list[dict]:
    return [_d(r) for r in conn.execute(
        "SELECT id, content_type, size_bytes, width, height, created_at FROM support_attachments "
        "WHERE request_id = %s AND user_id = %s ORDER BY id", (rid, owner_id)).fetchall()]


def _access_log(conn, owner_id: int, rid: int) -> list[dict]:
    return [_d(r) for r in conn.execute(
        "SELECT id, grant_id, author_operator_id AS operator_id, table_name, record_id, row_count, "
        "outcome, created_at FROM support_access_log WHERE request_id = %s AND user_id = %s "
        "ORDER BY id", (rid, owner_id)).fetchall()]


def _live_grant(conn, owner_id: int, rid: int) -> Optional[dict]:
    r = conn.execute(
        "SELECT g.id, g.scope, g.ref_table, g.ref_id, g.import_table, g.import_id, g.created_at, "
        "g.expires_at FROM support_grants g JOIN support_requests r ON r.id = g.request_id "
        "AND r.user_id = g.user_id WHERE g.request_id = %s AND g.user_id = %s "
        "AND g.revoked_at IS NULL AND g.expires_at > now() AND r.status <> 'resolved'",
        (rid, owner_id)).fetchone()
    return _d(r) if r else None


def _grants(conn, owner_id: int, rid: int) -> list[dict]:
    return [_d(r) for r in conn.execute(
        "SELECT id, scope, ref_table, ref_id, import_table, import_id, created_at, expires_at, "
        "revoked_at, revoked_reason FROM support_grants WHERE request_id = %s AND user_id = %s "
        "ORDER BY id", (rid, owner_id)).fetchall()]


def _reference_for_person(conn, owner_id: int, req: dict) -> Optional[dict]:
    if not req.get("ref_table"):
        return None
    try:
        return REC.check_reference(conn, owner_id, req["ref_table"], req["ref_id"]).public()
    except REC.RecordUnavailable:
        return {"table": req["ref_table"], "id": req["ref_id"], "available": False,
                "noun": REC.REFERENCEABLE.get(req["ref_table"], REC.Spec("", "record", ())).noun}


def get_thread(conn, user_id: int, rid: Any) -> dict:
    """The person's own thread. Marks operator replies as seen. Commits."""
    req = _own_request(conn, user_id, rid)
    out = {
        "request": _d(req),
        "messages": _messages(conn, user_id, req["id"]),
        "attachments": _attachments(conn, user_id, req["id"]),
        "reference": _reference_for_person(conn, user_id, req),
        "grant": _live_grant(conn, user_id, req["id"]),
        "grants": _grants(conn, user_id, req["id"]),
        "access_log": _access_log(conn, user_id, req["id"]),
    }
    out["request"].pop("person_seen_at", None)
    out["request"].pop("user_id", None)
    conn.execute("UPDATE support_requests SET person_seen_at = now() WHERE id = %s AND user_id = %s",
                 (req["id"], user_id))
    conn.commit()
    return out


def reference_preview(conn, user_id: int, table: Any, rid: Any) -> dict:
    """What the send screen lists before sending, and the grant labels."""
    try:
        return REC.check_reference(conn, user_id, table, rid).public()
    except REC.RecordUnavailable:
        raise SupportError("not_found") from None


# ─── Messages ─────────────────────────────────────────────────────────


def add_person_message(conn, user_id: int, rid: Any, message: Any) -> dict:
    """The person replies. A reply to a request waiting on them, or one
    that was resolved, reopens it (a resolved request's grant stays
    revoked). Commits."""
    body = clean_message(message)
    try:
        _lock(conn, user_id)
        req = _own_request(conn, user_id, rid, lock=True)
        n = _count(conn, "SELECT count(*) AS n FROM support_messages WHERE user_id = %s "
                         "AND author = 'person' AND created_at > now() - interval '24 hours'", (user_id,))
        if n >= MESSAGES_PER_DAY:
            raise SupportError("rate_limited", "messages")
        row = conn.execute("INSERT INTO support_messages (user_id, request_id, author, body) "
                           "VALUES (%s, %s, 'person', %s) RETURNING id, author, body, created_at",
                           (user_id, req["id"], body)).fetchone()
        conn.execute("UPDATE support_requests SET status = 'open', resolved_at = NULL, "
                     "updated_at = now(), person_seen_at = now() WHERE id = %s AND user_id = %s",
                     (req["id"], user_id))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return _d(row)


def add_operator_message(conn, operator_id: int, rid: Any, message: Any,
                         status: Optional[str] = None) -> dict:
    """An operator replies: the message, an optional status change, and the
    person's notice, in one transaction. Commits."""
    body = clean_message(message)
    if status is not None and status not in STATUSES:
        raise SupportError("bad_status")
    try:
        req = _any_request(conn, rid, lock=True)
        owner_id = int(req["user_id"])
        row = conn.execute(
            "INSERT INTO support_messages (user_id, request_id, author, author_operator_id, body) "
            "VALUES (%s, %s, 'operator', %s, %s) RETURNING id, author, author_operator_id, body, created_at",
            (owner_id, req["id"], operator_id, body)).fetchone()
        conn.execute("UPDATE support_requests SET updated_at = now() WHERE id = %s", (req["id"],))
        if status is not None:
            _set_status(conn, req, status)
        address = _owner_email(conn, owner_id)
        if address:
            from .mail import enqueue
            from .support_email import kind_for
            # The reply and the thread go in the email only if the person
            # opted in to replies in full (HUD-118, support_email.py); the
            # dispatcher checks again before it sends. Otherwise the notice.
            # Earlier messages exclude this one, oldest first.
            if kind_for(conn, owner_id) == "support_reply_thread":
                earlier = [{"author": m["author"], "created_at": m["created_at"], "body": m["body"]}
                           for m in _messages(conn, owner_id, req["id"]) if m["id"] != row["id"]]
                kind, ctx = "support_reply_thread", {"request_id": req["id"], "reply": row["body"],
                                                     "thread": earlier}
            else:
                kind, ctx = "support_reply", {"request_id": req["id"]}
            try:
                enqueue(conn, kind, address, ctx,
                        dedupe_key=f"support:reply:{row['id']}", user_id=owner_id)
            except ValueError:
                # A bad address, or a stored message the kind refuses. The
                # reply stands; the push and the app still show it.
                logger.error("support: reply email not queued for request %s (refused at enqueue)", req["id"])
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    _kick()
    _push(owner_id, "Autome", "You have a reply to your support request", f"/support/{req['id']}")
    return _d(row)


def _set_status(conn, req: dict, status: str) -> None:
    conn.execute("UPDATE support_requests SET status = %s, updated_at = now(), "
                 "resolved_at = CASE WHEN %s = 'resolved' THEN COALESCE(resolved_at, now()) ELSE NULL END "
                 "WHERE id = %s", (status, status, req["id"]))
    if status == "resolved":
        owner_id = int(req["user_id"])
        conn.execute("UPDATE support_grants SET revoked_at = now(), revoked_reason = 'resolved' "
                     "WHERE request_id = %s AND user_id = %s AND revoked_at IS NULL",
                     (req["id"], owner_id))


def operator_update(conn, rid: Any, status: Optional[str] = None, kind: Optional[str] = None) -> dict:
    """Status and kind controls. Resolving revokes the live grant. Commits."""
    if status is not None and status not in STATUSES:
        raise SupportError("bad_status")
    if kind is not None:
        _check_kind(kind)
    try:
        req = _any_request(conn, rid, lock=True)
        if status is not None:
            _set_status(conn, req, status)
        if kind is not None:
            conn.execute("UPDATE support_requests SET kind = %s, updated_at = now() WHERE id = %s",
                         (kind, req["id"]))
        out = _any_request(conn, req["id"])
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    out.pop("person_seen_at", None)
    return _d(out)


def close_request(conn, user_id: int, rid: Any) -> dict:
    """The person closes their own request: resolved, and any live grant
    revoked, the same as an operator resolving it. A later reply reopens
    it without restoring the grant. Commits."""
    try:
        req = _own_request(conn, user_id, rid, lock=True)
        if req["status"] != "resolved":
            _set_status(conn, req, "resolved")
        out = _own_request(conn, user_id, req["id"])
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    out = _d(out)
    out.pop("person_seen_at", None)
    out.pop("user_id", None)
    return out


# ─── Grants ───────────────────────────────────────────────────────────


def grant(conn, user_id: int, rid: Any, scope: Any) -> dict:
    """The owner lets operators read the referenced record ('record') or
    the import it came from ('import'), for 7 days or until resolved. A new
    grant replaces the live one. Commits."""
    if scope not in ("record", "import"):
        raise SupportError("bad_scope")
    try:
        req = _own_request(conn, user_id, rid, lock=True)
        if req["status"] == "resolved":
            raise SupportError("resolved")
        if not req.get("ref_table"):
            raise SupportError("no_reference")
        try:
            ref = REC.check_reference(conn, user_id, req["ref_table"], req["ref_id"])
        except REC.RecordUnavailable:
            raise SupportError("not_found") from None
        if scope == "import" and not ref.import_table:
            raise SupportError("no_import")
        conn.execute("UPDATE support_grants SET revoked_at = now(), revoked_reason = 'replaced' "
                     "WHERE request_id = %s AND user_id = %s AND revoked_at IS NULL", (req["id"], user_id))
        row = conn.execute(
            "INSERT INTO support_grants (user_id, request_id, scope, ref_table, ref_id, import_table, "
            "import_id, expires_at) VALUES (%s, %s, %s, %s, %s, %s, %s, now() + make_interval(days => %s)) "
            "RETURNING id, scope, ref_table, ref_id, import_table, import_id, created_at, expires_at",
            (user_id, req["id"], scope, ref.table, ref.id,
             ref.import_table if scope == "import" else None,
             ref.import_id if scope == "import" else None, GRANT_DAYS)).fetchone()
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    out = _d(row)
    out["label"] = ref.import_label if scope == "import" else ref.record_label
    return out


def revoke(conn, user_id: int, rid: Any) -> int:
    """The owner ends the live grant. Returns how many were revoked. Commits."""
    try:
        req = _own_request(conn, user_id, rid)
        rows = conn.execute("UPDATE support_grants SET revoked_at = now(), revoked_reason = 'person' "
                            "WHERE request_id = %s AND user_id = %s AND revoked_at IS NULL RETURNING id",
                            (req["id"], user_id)).fetchall()
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return len(rows)


def request_owner(conn, rid: Any) -> Optional[int]:
    """Who a request belongs to, or None: what a granted read is held to."""
    try:
        n = REC.parse_id(rid)
    except REC.RecordUnavailable:
        return None
    row = conn.execute("SELECT user_id FROM support_requests WHERE id = %s", (n,)).fetchone()
    return int(row["user_id"]) if row else None


def granted_read(conn, operator_id: int, rid: Any) -> dict:
    """The one way an operator reads a person's record. Takes the request id
    and nothing else: the table and id come from the grant, which must match
    the request's stored reference. Commits the access-log row before it
    returns a single value."""
    try:
        n = REC.parse_id(rid)
    except REC.RecordUnavailable:
        raise SupportError("not_found") from None
    try:
        g = conn.execute(
            "SELECT g.id, g.user_id, g.scope, g.ref_table, g.ref_id, g.import_table, g.import_id, "
            "g.expires_at FROM support_grants g JOIN support_requests r ON r.id = g.request_id "
            "AND r.user_id = g.user_id AND r.ref_table = g.ref_table AND r.ref_id = g.ref_id "
            "WHERE g.request_id = %s AND g.revoked_at IS NULL AND g.expires_at > now() "
            "AND r.status <> 'resolved' FOR SHARE OF g", (n,)).fetchone()
        if not g:
            if not conn.execute("SELECT 1 FROM support_requests WHERE id = %s", (n,)).fetchone():
                raise SupportError("not_found")
            raise SupportError("no_grant")
        g = dict(g)
        owner_id = int(g["user_id"])
        reads = _count(conn, "SELECT count(*) AS n FROM support_access_log WHERE request_id = %s", (n,))
        if reads >= READS_PER_REQUEST:
            raise SupportError("read_limit")
        if g["scope"] == "import":
            res = REC.read_import(conn, owner_id, g["ref_table"], g["ref_id"], g["import_table"],
                                  g["import_id"])
        else:
            res = REC.read_record(conn, owner_id, g["ref_table"], g["ref_id"])
        log = conn.execute(
            "INSERT INTO support_access_log (user_id, request_id, grant_id, author_operator_id, "
            "table_name, record_id, row_count, outcome) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
            "RETURNING id, created_at",
            (owner_id, n, g["id"], operator_id, res.table, res.record_id, res.row_count,
             res.outcome)).fetchone()
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    # The log keeps the true outcome for the person. The operator gets
    # `gone` for both a deleted record and one APOE now hides, with nothing
    # naming either: a different answer would say the record is about APOE
    # (security review).
    if res.outcome != "read":
        return {"request_id": n, "grant": {"id": g["id"], "scope": g["scope"],
                                           "expires_at": _plain(g["expires_at"])},
                "outcome": "gone", "table": None, "record_id": None, "row_count": 0, "data": {},
                "access_log_id": int(log["id"])}
    return {"request_id": n, "grant": {"id": g["id"], "scope": g["scope"], "expires_at": _plain(g["expires_at"])},
            "outcome": res.outcome, "table": res.table, "record_id": res.record_id,
            "row_count": res.row_count, "data": res.data,
            "access_log_id": int(log["id"])}


# ─── Operators: the inbox ────────────────────────────────────────────


def inbox(conn, status: Optional[str] = None, limit: int = 200) -> list[dict]:
    if status is not None and status not in STATUSES:
        raise SupportError("bad_status")
    rows = conn.execute(
        "SELECT r.id, r.user_id, r.kind, r.status, r.entry, r.platform, r.ref_table, r.ref_id, "
        "r.created_at, r.updated_at, r.resolved_at, "
        "(SELECT count(*) FROM support_messages m WHERE m.request_id = r.id) AS message_count, "
        "(SELECT m.author FROM support_messages m WHERE m.request_id = r.id ORDER BY m.id DESC LIMIT 1) "
        " AS last_author, "
        "EXISTS (SELECT 1 FROM support_grants g WHERE g.request_id = r.id AND g.revoked_at IS NULL "
        " AND g.expires_at > now() AND r.status <> 'resolved') AS has_live_grant, "
        "(SELECT m.body FROM support_messages m WHERE m.request_id = r.id AND m.user_id = r.user_id "
        " ORDER BY m.id LIMIT 1) AS first_body "
        "FROM support_requests r WHERE (%s::text IS NULL OR r.status = %s::text) "
        "ORDER BY r.updated_at DESC, r.id DESC LIMIT %s",
        (status, status, max(1, min(int(limit), 500)))).fetchall()
    out = []
    for r in rows:
        d = _with_preview(_d(r))
        d["ref_noun"], masked = _operator_ref(conn, int(d["user_id"]), d.get("ref_table"), d.get("ref_id"))
        if masked:
            d["ref_table"] = d["ref_id"] = None
        d["ref_masked"] = masked
        out.append(d)
    return out


def _operator_ref(conn, owner_id: int, table, rid) -> tuple[Optional[str], bool]:
    """(noun, masked) for an operator screen. A reference into any table
    with an APOE gate (variants, gene results, insights) is masked to its
    noun ("a variant"), with no table or id, for every record in it — so
    neither the reference nor the mask says what it's about."""
    if not table:
        return None, False
    spec = REC.REFERENCEABLE.get(table)
    noun = spec.noun if spec else "record"
    return noun, REC.reference_is_gated(table)


def _operator_log(entries: list[dict], masked: bool) -> list[dict]:
    out = []
    for e in entries:
        e = dict(e)
        if e.get("outcome") == "hidden_by_preference":
            e["outcome"] = "gone"
        if masked or e["outcome"] != "read":
            e["table_name"] = e["record_id"] = None
        out.append(e)
    return out


def operator_thread(conn, rid: Any) -> dict:
    """The message, the metadata and the reference (table, id, noun) — never
    the record. Drafts aren't here: they aren't requests until sent."""
    req = _any_request(conn, rid)
    owner_id = int(req["user_id"])
    out = _d(req)
    out.pop("person_seen_at", None)
    ref, masked = None, False
    if req.get("ref_table"):
        noun, masked = _operator_ref(conn, owner_id, req["ref_table"], req["ref_id"])
        ref = ({"table": None, "id": None, "noun": noun, "masked": True} if masked else
               {"table": req["ref_table"], "id": req["ref_id"], "noun": noun, "masked": False})
        if masked:
            out["ref_table"] = out["ref_id"] = None
    grant_row = _live_grant(conn, owner_id, req["id"])
    if grant_row:
        grant_row = {k: grant_row[k] for k in ("id", "scope", "ref_table", "ref_id", "import_table",
                                               "import_id", "created_at", "expires_at")}
        if masked:
            for k in ("ref_table", "ref_id", "import_table", "import_id"):
                grant_row[k] = None
    messages = [_d(r) for r in conn.execute(
        "SELECT id, author, author_operator_id, body, created_at FROM support_messages "
        "WHERE request_id = %s AND user_id = %s ORDER BY id", (req["id"], owner_id)).fetchall()]
    from .support_email import enabled as email_in_full
    return {"request": out, "messages": messages,
            # HUD-118: the reply about to be written will be emailed in full.
            "email_in_full": email_in_full(conn, owner_id),
            "attachments": _attachments(conn, owner_id, req["id"]),
            "reference": ref, "grant": grant_row,
            "access_log": _operator_log(_access_log(conn, owner_id, req["id"]), masked)}


# ─── Screenshots ──────────────────────────────────────────────────────


def _support_dir(conn, owner_id: int) -> Path:
    from .account_data import upload_root, user_hash
    email = _owner_email(conn, owner_id)
    if not email:
        raise SupportError("not_found")
    return upload_root() / user_hash(email) / "support"


def add_attachment(conn, user_id: int, rid: Any, data: bytes) -> dict:
    """A screenshot the person chose to attach, re-encoded. Commits."""
    try:
        clean = clean_screenshot(data)
    except ImageRefused as e:
        raise SupportError(e.code) from None
    path = None
    try:
        _lock(conn, user_id)
        req = _own_request(conn, user_id, rid, lock=True)
        n = _count(conn, "SELECT count(*) AS n FROM support_attachments WHERE request_id = %s "
                         "AND user_id = %s", (req["id"], user_id))
        if n >= ATTACHMENTS_PER_REQUEST:
            raise SupportError("too_many_attachments")
        ext = "png" if clean.content_type == "image/png" else "jpg"
        from . import blob_store, r2_storage
        from .account_data import upload_root
        if r2_storage.is_uploads_configured():
            path = _support_dir(conn, user_id) / f"{uuid.uuid4().hex}.{ext}"
            blob_store.put_upload_bytes(
                path, clean.data, content_type=clean.content_type, root=upload_root(),
            )
        else:
            path = write_private(_support_dir(conn, user_id), f"{uuid.uuid4().hex}.{ext}", clean.data)
        row = conn.execute(
            "INSERT INTO support_attachments (user_id, request_id, file_path, content_type, size_bytes, "
            "width, height) VALUES (%s, %s, %s, %s, %s, %s, %s) "
            "RETURNING id, content_type, size_bytes, width, height, created_at",
            (user_id, req["id"], str(path), clean.content_type, len(clean.data), clean.width,
             clean.height)).fetchone()
        conn.execute("UPDATE support_requests SET updated_at = now() WHERE id = %s", (req["id"],))
        conn.commit()
    except Exception:
        conn.rollback()
        if path is not None:
            try:
                from . import blob_store
                from .account_data import upload_root
                blob_store.delete_upload(path, root=upload_root())
            except Exception:  # noqa: BLE001
                pass
        raise
    return _d(row)


def attachment_file(conn, rid: Any, aid: Any, owner_id: Optional[int]) -> tuple[Path, str]:
    """(path, content type) for the owner (owner_id=their id) or an operator
    (owner_id=None). Anything else, or a path outside the upload root, is
    not_found."""
    from . import blob_store
    from .account_data import upload_root
    try:
        r_id, a_id = REC.parse_id(rid), REC.parse_id(aid)
    except REC.RecordUnavailable:
        raise SupportError("not_found") from None
    if owner_id is None:
        row = conn.execute("SELECT file_path, content_type FROM support_attachments "
                           "WHERE id = %s AND request_id = %s", (a_id, r_id)).fetchone()
    else:
        row = conn.execute("SELECT file_path, content_type FROM support_attachments "
                           "WHERE id = %s AND request_id = %s AND user_id = %s", (a_id, r_id, owner_id)).fetchone()
    if not row:
        raise SupportError("not_found")
    p = Path(row["file_path"])
    if not blob_store.upload_exists(p, root=upload_root()):
        raise SupportError("not_found")
    ctype = row["content_type"] if row["content_type"] in ("image/png", "image/jpeg") else None
    if not ctype:
        raise SupportError("not_found")
    return p, ctype


# ─── Drafts (send_feedback) ───────────────────────────────────────────


def content_hash(kind: str, body: str, ref_table: Optional[str], ref_id: Optional[int]) -> str:
    canon = json.dumps({"kind": kind, "body": body, "ref_table": ref_table,
                        "ref_id": int(ref_id) if ref_id is not None else None},
                       sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


def create_draft(conn, user_id: int, kind: Any, message: Any, ref_table: Any = None,
                 ref_id: Any = None) -> dict:
    """What the person's AI drafted. Not a request: no operator sees it, no
    alert goes out. Commits."""
    kind = _check_kind(kind)
    body = clean_message(message)
    ref = None
    if ref_table not in (None, "") or ref_id not in (None, ""):
        try:
            ref = REC.check_reference(conn, user_id, ref_table, ref_id)
        except REC.RecordUnavailable:
            raise SupportError("not_found") from None
    did = secrets.token_urlsafe(18)
    h = content_hash(kind, body, ref.table if ref else None, ref.id if ref else None)
    try:
        _lock(conn, user_id)
        n = _count(conn, "SELECT count(*) AS n FROM support_drafts WHERE user_id = %s "
                         "AND created_at > now() - interval '24 hours'", (user_id,))
        if n >= DRAFTS_PER_DAY:
            raise SupportError("rate_limited", "drafts")
        row = conn.execute(
            "INSERT INTO support_drafts (id, user_id, kind, body, ref_table, ref_id, content_hash, "
            "expires_at) VALUES (%s, %s, %s, %s, %s, %s, %s, now() + make_interval(hours => %s)) "
            "RETURNING id, kind, body, ref_table, ref_id, content_hash, created_at, expires_at",
            (did, user_id, kind, body, ref.table if ref else None, ref.id if ref else None, h,
             DRAFT_HOURS)).fetchone()
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return _d(row)


def _own_draft(conn, user_id: int, did: Any, lock: bool = False) -> dict:
    if not isinstance(did, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", did):
        raise SupportError("not_found")
    r = conn.execute("SELECT id, kind, body, ref_table, ref_id, content_hash, created_at, expires_at, "
                     "sent_request_id, discarded_at, (expires_at <= now()) AS expired "
                     "FROM support_drafts WHERE id = %s AND user_id = %s" + (" FOR UPDATE" if lock else ""),
                     (did, user_id)).fetchone()
    if not r:
        raise SupportError("not_found")
    return dict(r)


def get_draft(conn, user_id: int, did: Any) -> dict:
    d = _own_draft(conn, user_id, did)
    out = _d(d)
    out["status"] = ("sent" if d["sent_request_id"] else "discarded" if d["discarded_at"]
                     else "expired" if d["expired"] else "pending")
    out.pop("discarded_at", None)
    out.pop("expired", None)
    if d.get("ref_table"):
        out["reference"] = _reference_for_person(conn, user_id, d)
    return out


def send_draft(conn, user_id: int, did: Any, presented_hash: Any, meta: Optional[dict] = None) -> Created:
    """Turn a draft into a request. The router calls this only from a
    cookie session that passed the CSRF check; the hash the page shows must
    match the stored one, and the stored one must still match the stored
    text (nothing can edit a draft). Commits."""
    meta = clean_metadata(meta)
    try:
        _lock(conn, user_id)
        d = _own_draft(conn, user_id, did, lock=True)
        if d["sent_request_id"] or d["discarded_at"]:
            raise SupportError("draft_used")
        if d["expired"]:
            raise SupportError("draft_expired")
        recomputed = content_hash(d["kind"], d["body"], d["ref_table"], d["ref_id"])
        if not isinstance(presented_hash, str) or not secrets.compare_digest(presented_hash, d["content_hash"]) \
                or not secrets.compare_digest(recomputed, d["content_hash"]):
            raise SupportError("draft_changed")
        ref = None
        if d["ref_table"]:
            try:
                ref = REC.check_reference(conn, user_id, d["ref_table"], d["ref_id"])
            except REC.RecordUnavailable:
                raise SupportError("not_found") from None
        # Written by the person's AI, not on an app page: the page is "Your
        # AI", not the confirm screen's route (PM review).
        meta["route_template"] = MCP_PAGE
        rid = _insert_request(conn, user_id, d["kind"], clean_message(d["body"]), "mcp", meta, ref)
        conn.execute("UPDATE support_drafts SET sent_request_id = %s WHERE id = %s AND user_id = %s",
                     (rid, d["id"], user_id))
        ops = _operator_user_ids(conn)
        email = _owner_email(conn, user_id)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    _after_create(rid, user_id, d["kind"], "mcp", ops, email)
    return Created(rid, d["kind"], "mcp", ops, email)


def discard_draft(conn, user_id: int, did: Any) -> None:
    try:
        d = _own_draft(conn, user_id, did, lock=True)
        if not d["sent_request_id"] and not d["discarded_at"]:
            conn.execute("UPDATE support_drafts SET discarded_at = now() WHERE id = %s AND user_id = %s",
                         (d["id"], user_id))
        conn.commit()
    except Exception:
        conn.rollback()
        raise


# ─── Retention (S18) ──────────────────────────────────────────────────


def prune_sweep() -> dict:
    """prune() on its own connection, under its reason."""
    from ..database import get_db_context
    from . import db_context
    with db_context.cross_user("sweep.support_prune"), get_db_context() as conn:
        return prune(conn)


def prune(conn) -> dict:
    """Requests with no activity for 90 days are resolved (so a request the
    person never closes still reaches the end of its retention). Drafts go
    once they expire (they live 24 hours). Requests resolved more than 2
    years ago go with their messages, screenshots (the files too), grants
    and access log. Commits."""
    from .account_data import _inside, upload_root
    out = {"drafts": 0, "auto_resolved": 0, "requests": 0, "files": 0}
    try:
        idle = [int(dict(r)["id"]) for r in conn.execute(
            "UPDATE support_requests SET status = 'resolved', resolved_at = now(), updated_at = now() "
            "WHERE status <> 'resolved' AND updated_at < now() - make_interval(days => %s) RETURNING id",
            (IDLE_RESOLVE_DAYS,)).fetchall()]
        if idle:
            conn.execute("UPDATE support_grants SET revoked_at = now(), revoked_reason = 'resolved' "
                         "WHERE request_id = ANY(%s) AND revoked_at IS NULL", (idle,))
        out["auto_resolved"] = len(idle)
        out["drafts"] = len(conn.execute(
            "DELETE FROM support_drafts WHERE expires_at <= now() RETURNING id").fetchall())
        old = [int(dict(r)["id"]) for r in conn.execute(
            "SELECT id FROM support_requests WHERE status = 'resolved' AND resolved_at IS NOT NULL "
            "AND resolved_at < now() - make_interval(days => %s)", (RETENTION_DAYS,)).fetchall()]
        paths = []
        if old:
            paths = [dict(r)["file_path"] for r in conn.execute(
                "SELECT file_path FROM support_attachments WHERE request_id = ANY(%s)", (old,)).fetchall()]
            conn.execute("UPDATE support_drafts SET sent_request_id = NULL WHERE sent_request_id = ANY(%s)",
                         (old,))
            conn.execute("DELETE FROM support_access_log WHERE request_id = ANY(%s)", (old,))
            conn.execute("DELETE FROM support_grants WHERE request_id = ANY(%s)", (old,))
            conn.execute("DELETE FROM support_attachments WHERE request_id = ANY(%s)", (old,))
            conn.execute("DELETE FROM support_messages WHERE request_id = ANY(%s)", (old,))
            conn.execute("DELETE FROM support_requests WHERE id = ANY(%s)", (old,))
        out["requests"] = len(old)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    root = upload_root()
    from . import blob_store
    for p in paths:
        try:
            ok, _failed = blob_store.delete_upload(p, root=root)
            if ok:
                out["files"] += 1
        except Exception:  # noqa: BLE001
            pass
    logger.info("support retention: %s", out)
    return out
