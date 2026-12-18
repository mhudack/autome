"""Keep database credentials out of logs and Sentry (HUD-108).

Two ways a connection string used to leave the process:

  * a log record with a traceback around a failed `psycopg2.connect`. With
    Sentry's logging integration an ERROR record becomes an event, and with
    local-variable capture each frame ships its locals: `psycopg2.connect`'s
    frame holds `dsn`, password and all;
  * the exception message itself. libpq names the host, address, port and
    user ("connection to server at "db.internal" (10.0.0.9), port 5432
    failed"), and some errors echo the connection string back
    ('missing "=" after "postgres://…" in connection info string').

So connection failures are logged as `describe_db_error(e)` (type and a
scrubbed message, no exc_info), and Sentry runs with local variables off and
`before_send` / `before_send_transaction` walking every string in the event
through `scrub_text`.

A third way (HUD-111): plain stdout/stderr, which is what `fly logs` shows.
uvicorn's traceback for an unhandled pool error, a `logger.exception` in a
background job, an uncaught exception in a thread or a cron script. So
`install_log_scrubbing()` puts `SecretScrubFilter` on every logging handler
(a filter on a logger doesn't see records propagated from its children; one
on a handler sees everything that handler writes) and replaces sys.excepthook
and threading.excepthook with ones that scrub what they print.

HUD-443: the same pass masks email addresses. Internal tools, logs and
Sentry included, refer to people by user id; the call sites were swept to
log ids, and `mask_addresses` is the safety net for the line nobody swept
(an exception message that quotes an address, a third-party library, an
access-log path). Anything address-shaped becomes `[email]`.

Pure: no database, no network, no sentry_sdk import at module level, so it
can be tested anywhere and imported first thing in backend/main.py.
"""

from __future__ import annotations

import copy
import logging
import os
import re
import sys
import threading
import traceback
from urllib.parse import urlsplit

REDACTED = "[redacted]"

# Any URI that carries userinfo (scheme://user:pass@host; the password may
# hold quotes or slashes), and any Postgres URI at all (a scheme containing
# "postgres": postgresql+psycopg too): even without a password, it names
# the host. Both become `scheme://[redacted]`, to the next space, quote or
# angle bracket. Done by _scrub_uris, a scan from each "://", not a regex:
# `\b[a-zA-Z][a-zA-Z0-9+.\-]*://` retried its scheme run from every word
# start, which is quadratic on a long dotted word (33 s at 80 KB, HUD-447),
# and an unauthenticated request path reaches the access-log scrubber.
_SCHEME_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789+.-")
_SCHEME_FIRST = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ")
_USERINFO_STOP = re.compile(r"[\s@]")
_URI_REST = re.compile(r"[^\s'\"<>]*")


def _scrub_uris(text: str) -> str:
    """Every userinfo-carrying or Postgres URI in `text` as
    `scheme://[redacted]`. Linear: each "://" walks back over its scheme no
    further than the previous one's end, the userinfo check reuses where
    the next space or `@` is, and each redaction consumes what it covers."""
    if "://" not in text:
        return text
    out = []
    last = 0
    pos = 0
    stop = -1  # where the next space or "@" at or after `stop` is
    n = len(text)
    while True:
        k = text.find("://", pos)
        if k < 0:
            break
        after = k + 3
        s = k
        while s > last and text[s - 1] in _SCHEME_CHARS:
            s -= 1
        while s < k and text[s] not in _SCHEME_FIRST:
            s += 1
        if s == k:
            pos = after
            continue
        scheme = text[s:k]
        # Userinfo runs to the "@" whatever it holds (a quote in a password
        # included), so with one, the redaction reaches past it even for a
        # Postgres URI, whose own run stops at the first quote.
        if stop < after:
            m = _USERINFO_STOP.search(text, after)
            stop = m.start() if m else n
        end = -1
        if stop < n and text[stop] == "@":
            end = _URI_REST.match(text, stop + 1).end()
        if "postgres" in scheme.lower():
            end = max(end, _URI_REST.match(text, after).end())
        if end < 0:
            pos = after
            continue
        # A quote can end the run with userinfo still to come (`:pa'ss@host`):
        # while the next space-or-"@" is an "@", the redaction goes on to it.
        while end < n:
            m = _USERINFO_STOP.search(text, end)
            if not m or text[m.start()] != "@":
                break
            end = max(end + 1, _URI_REST.match(text, m.start() + 1).end())
        out.append(text[last:s])
        out.append(f"{scheme}://{REDACTED}")
        last = end
        pos = max(end, after)
    if not out:
        return text
    out.append(text[last:])
    return "".join(out)

# A value after `key=` or `key: `: quoted (possibly cut off before its
# closing quote) or a run of non-space.
_VALUE = r"""('[^']*'?|"[^"]*"?|[^\s'"]+)"""
# SQL's PASSWORD 'x' (CREATE/ALTER ROLE statement text).
_SQL_PASSWORD = re.compile(r"\bPASSWORD\s+'[^']*'?", re.IGNORECASE)
# Password-shaped keys are redacted wherever they appear: password=x,
# PGPASSWORD=x, {'password': 'x'}, {"password": "x"}.
_SECRET_KV = re.compile(
    r"""(?<![A-Za-z0-9])(['"]?)((?:PG)?(?:password|passwd|pwd|sslpassword|passfile)|(?:(?:alphagenome|gemini)_)?api_?key)\1(\s*[:=]\s*)""" + _VALUE,
    re.IGNORECASE,
)
# The other libpq connection keywords name the server and account, but
# host=/user=/port= are ordinary words too; they're redacted only in a
# string that reads as a connection string or its parsed dict (two or more
# of them, as key=value or 'key': value).
_CONNINFO_KEYS = r"(?:host|hostaddr|user|dbname|port|service|sslmode|password)"
_CONNINFO_KV = re.compile(
    r"""(?<![A-Za-z0-9])(['"]?)((?:PG)?(?:host|hostaddr|user|dbname|port|service))\1(\s*[:=]\s*)""" + _VALUE,
    re.IGNORECASE,
)
_CONNINFO_KEY_SEEN = re.compile(r"""(?<![A-Za-z0-9])['"]?(?:PG)?""" + _CONNINFO_KEYS + r"""['"]?\s*[:=]""",
                                re.IGNORECASE)

# A psycopg2/libpq connection error. Its quoted parts name the server, the
# account or echo the connection string, so in such a message every quoted
# string goes, along with the resolved address and the port:
#   connection to server at "HOST" (ADDR), port N failed
#   connection to server on socket "PATH" failed
#   could not translate host name "HOST" to address
#   password authentication failed for user "USER"
#   no pg_hba.conf entry for host "ADDR", user "USER", database "DB"
#   missing "=" after "CONNINFO" in connection info string
#   invalid dsn: invalid percent-encoded token: "PASSWORD-FRAGMENT"
# Anywhere else (an ordinary SQL error's `relation "x"`) they are kept.
_CONN_ERROR = re.compile(
    r"connection to server|could not translate host|password authentication|pg_hba|"
    r"invalid dsn|connection info string|connection option|could not connect|"
    r"server closed the connection|FATAL:|role \"[^\"]*\" does not exist|"
    r"database \"[^\"]*\" does not exist",
    re.IGNORECASE,
)
_QUOTED = re.compile(r"\"[^\"]*\"?|'[^']*'?")
_PAREN_ADDR = re.compile(r"\(\s*[0-9A-Fa-f:.%a-z]*[:.][0-9A-Fa-f:.%a-z]*\s*\)")
_PORT_PHRASE = re.compile(r"\bport\s+\d+\b", re.IGNORECASE)

# An email address, conservatively (HUD-443): a local part, `@` or its URL
# encoding (`%40`, or `%2540` encoded twice), then a domain of dotted labels
# ending in a TLD of two or more letters, or an IDNA `xn--` one.
#
# Masked: anything after the TLD that isn't a letter stays outside the mask
# but doesn't stop it: an address followed by `1` or by `-2026-11-07` becomes
# `[email]1` and `[email]-2026-11-07` (an address glued to a date or a
# counter is still an address). Deliberately not masked: `foo@bar` with no
# dot (a shell user@host, a container name), `pkg@1.2.10` (a version pin:
# the TLD must be letters), a decorator (`@router.get`: nothing before the
# `@`), `x@y.c` (one-letter TLD), and Unicode domains or local parts other
# than `xn--` (left alone, accepted).
#
# The local part is RFC 5322's atom characters (`'` and `{|}~` included, so
# `o'brien` goes whole) and `%` (a percent-encoded `+`), stopping at `=`,
# `&`, `/`, `"` and anything else, so an `email=` key stays outside the
# mask. It runs back with no length cap to the previous separator or
# trigger, so nothing of a long local part is left in front; a leading `'`
# is a quote around the address, and stays. Each trigger's walk-back stops
# at the previous trigger, so a long line costs what its length costs.
EMAIL_MASK = "[email]"
_EMAIL_AT = re.compile(r"@|%40|%2540")
_LOCAL_CHARS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._%+-!#$*^{|}~'"
_EMAIL_LOCAL = frozenset(_LOCAL_CHARS)
_EMAIL_DOMAIN = re.compile(
    r"(?:[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?\.)+"
    r"(?:xn--[A-Za-z0-9\-]{1,59}(?![A-Za-z0-9\-])|[A-Za-z]{2,24}(?![A-Za-z]))")
# The same address as one pattern, for tests to compare against: a local part
# that doesn't start with a quote, then the rest.
_EMAIL = re.compile(r"[" + re.escape(_LOCAL_CHARS.replace("'", "")) + r"][" + re.escape(_LOCAL_CHARS)
                    + r"]*(?:@|%40|%2540)" + _EMAIL_DOMAIN.pattern)


def mask_addresses(text: str) -> str:
    """`text` with every address-shaped substring replaced by `[email]`.
    Safe on any value: a non-string, or a string without `@` or `%40`
    (which `%2540` contains no copy of, so it's checked too), comes back
    unchanged. Linear: each trigger looks back no further than the one
    before it, and forward for the domain."""
    if not isinstance(text, str) or ("@" not in text and "%40" not in text and "%2540" not in text):
        return text
    out = []
    last = 0
    prev = 0  # end of the previous trigger
    for at in _EMAIL_AT.finditer(text):
        i = at.start()
        floor = max(last, prev)
        prev = at.end()
        if i < last:
            continue
        j = i
        while j > floor and text[j - 1] in _EMAIL_LOCAL:
            j -= 1
        while j < i and text[j] == "'":
            j += 1
        if j == i:
            continue
        dom = _EMAIL_DOMAIN.match(text, at.end())
        if not dom:
            continue
        out.append(text[last:j])
        out.append(EMAIL_MASK)
        last = dom.end()
    if not out:
        return text
    out.append(text[last:])
    return "".join(out)


# A substring of anything any rule in scrub_text could act on, lowercased. A
# string holding none of these (and none of _env_secrets) comes back from the
# rules unchanged, so scrub_text returns it without running them: most log
# lines, which is what keeps the logging filter cheap (HUD-111). Each rule's
# trigger is covered: "://" for both URI patterns; "pass" and "pwd" for the
# password keys and SQL's PASSWORD; host/user/dbname/port/service/sslmode
# (and pass) for the conninfo keys; "connect", "host", "pass", "pg_hba",
# "dsn", "fatal:", "role" and "database" for each alternative of _CONN_ERROR.
# "@", "%40" and "%2540" for an email address (HUD-443).
# test_log_scrubbing.py checks the fast path against the rules.
_TRIGGERS = ("://", "pass", "pwd", "api_key", "apikey", "host", "user", "dbname", "port", "service", "sslmode",
             "connect", "pg_hba", "dsn", "fatal:", "role", "database", "@", "%40", "%2540")


def _maybe_secret(text: str, env: list[str]) -> bool:
    # Only ASCII takes the fast path: under IGNORECASE the rules match a few
    # non-ASCII letters (the long s, the Kelvin sign) that lower() keeps.
    if not text.isascii():
        return True
    low = text.lower()
    return any(t in low for t in _TRIGGERS) or any(secret in text for secret in env)


_env_cache: tuple[tuple[str, str, str], list[str]] = (("", "", ""), [])


def _env_secrets() -> list[str]:
    """The password and host of this process's DATABASE_URL plus configured
    external API keys (e.g. ALPHAGENOME_API_KEY, GEMINI_API_KEY), redacted
    wherever they appear verbatim: the backstop for a message no pattern above
    recognizes. Short values are skipped so a password like "pg" can't blank
    every word that contains it."""
    global _env_cache
    url = os.environ.get("DATABASE_URL") or ""
    ag_key = (os.environ.get("ALPHAGENOME_API_KEY") or "").strip()
    gemini_key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    cache_key = (url, ag_key, gemini_key)
    if _env_cache[0] == cache_key and (url or ag_key or gemini_key):
        return _env_cache[1]
    out = []
    if "://" in url:
        try:
            parts = urlsplit(url)
            password, host = parts.password, parts.hostname
        except ValueError:
            password, host = None, None
        if password and len(password) >= 6:
            out.append(password)
        if host and len(host) >= 4 and host not in ("localhost",):
            out.append(host)
    if ag_key and len(ag_key) >= 6:
        out.append(ag_key)
    if gemini_key and len(gemini_key) >= 6:
        out.append(gemini_key)
    _env_cache = (cache_key, out)
    return out


def scrub_text(text: str) -> str:
    """`text` without connection strings, passwords, email addresses and,
    in a database connection error or a connection string, the host,
    address, port and user. Safe on any string; ordinary text passes
    through."""
    if not isinstance(text, str) or not text:
        return text
    env = _env_secrets()
    if not _maybe_secret(text, env):
        return text
    return _apply_rules(text, env)


def _apply_rules(text: str, env: list[str], conn_rules: bool = True) -> str:
    """scrub_text without its fast path (tests compare the two). Without
    conn_rules, a connection error's quoted strings, addresses and ports
    are left: the check for a log line whose args were already scrubbed
    as parts of one (the template's own quotes aren't a host)."""
    out = _scrub_uris(text)
    out = _SQL_PASSWORD.sub(f"PASSWORD '{REDACTED}'", out)
    out = _SECRET_KV.sub(lambda m: f"{m.group(1)}{m.group(2)}{m.group(1)}{m.group(3)}{REDACTED}", out)
    if len(_CONNINFO_KEY_SEEN.findall(text)) >= 2:
        out = _CONNINFO_KV.sub(lambda m: f"{m.group(1)}{m.group(2)}{m.group(1)}{m.group(3)}{REDACTED}", out)
    if conn_rules and _CONN_ERROR.search(text):
        out = _QUOTED.sub(f'"{REDACTED}"', out)
        out = _PAREN_ADDR.sub(f"({REDACTED})", out)
        out = _PORT_PHRASE.sub(f"port {REDACTED}", out)
    for secret in env:
        out = out.replace(secret, REDACTED)
    # Last, so a URI rule above sees its userinfo `@` first.
    return mask_addresses(out)


# A traceback's frame header. Its quoted file path isn't a connection
# detail, so scrub_lines keeps it readable in a traceback whose exception
# is a connection error.
_FRAME_LINE = re.compile(r'^\s*File "[^"\n]*", line \d+(?:, in [\w<>.]+)?$')


def _conn_redact(line: str) -> str:
    line = _QUOTED.sub(f'"{REDACTED}"', line)
    line = _PAREN_ADDR.sub(f"({REDACTED})", line)
    return _PORT_PHRASE.sub(f"port {REDACTED}", line)


def scrub_lines(text: str, conn_error: bool | None = None) -> str:
    """scrub_text for a traceback or any multi-line text: each line through
    scrub_text, and, when the text holds a connection error anywhere, each
    line's quoted strings, addresses and ports as well, except a frame
    header's file path. (The whole text through scrub_text would redact
    every file path in a traceback; each line alone would miss a host
    quoted on a line after the one that says what failed.)

    conn_error=True treats `text` as part of a connection error whether or
    not it says so itself: one arg of a log line whose other arg does."""
    if not isinstance(text, str) or not text:
        return text
    if conn_error is None:
        if "\n" not in text:
            return scrub_text(text)
        conn_error = _CONN_ERROR.search(text) is not None
    out = []
    for line in text.split("\n"):
        clean = scrub_text(line)
        if conn_error and not _FRAME_LINE.match(line):
            clean = _conn_redact(clean)
        out.append(clean)
    return "\n".join(out)


def _clean_but_conn_quotes(text: str) -> bool:
    """True when no rule but the connection-error quote/address/port rule
    would change any line of `text`."""
    env = _env_secrets()
    return all(not line or not _maybe_secret(line, env) or _apply_rules(line, env, conn_rules=False) == line
               for line in text.split("\n"))


def describe_db_error(exc: BaseException) -> str:
    """What to log for a failed database connection: the exception type and
    its scrubbed first line. Log it without exc_info: a traceback's frames
    hold the DSN, and Sentry ships them."""
    # Scrub, then cut: cutting first can leave a quote unterminated.
    first = (str(exc).strip().splitlines() or [""])[0]
    msg = scrub_text(first)[:300]
    return f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__


# What a log line says when its record couldn't be formatted or scrubbed.
# Fixed text, so nothing from the record can ride along.
WITHHELD = "[log message withheld: it could not be formatted and scrubbed]"
_FORMATTER = logging.Formatter()


def _has_exc(exc_info) -> bool:
    return isinstance(exc_info, tuple) and len(exc_info) == 3 and exc_info[0] is not None


def _scrub_record(record: logging.LogRecord):
    """True when the record is clean as it is (the common case: nothing is
    copied), else a scrubbed copy for the handler to write instead (Python
    3.12+: a filter may return a replacement record). The original is left
    alone: other handlers, and Sentry's logging integration, which reads it
    after the handlers have run, still see its exc_info; Sentry scrubs
    through before_send."""
    try:
        message = record.getMessage()
    except Exception:
        message = None  # bad args: the handler would print them raw via handleError
    clean_message = scrub_lines(message) if message is not None else None

    exc_text = record.exc_text if isinstance(record.exc_text, str) else None
    has_exc = _has_exc(record.exc_info)
    formatted_exc = None
    if has_exc:
        formatted_exc = _FORMATTER.formatException(record.exc_info)
    stack = record.stack_info if isinstance(record.stack_info, str) else None

    if (message is not None and clean_message == message
            and (exc_text is None or scrub_lines(exc_text) == exc_text)
            and (formatted_exc is None or scrub_lines(formatted_exc) == formatted_exc)
            and (stack is None or scrub_lines(stack) == stack)):
        return True

    out = copy.copy(record)
    if message is None:
        out.msg, out.args = WITHHELD, None
    elif clean_message != message:
        _rewrite_message(out, record, message, clean_message)
    out.message = out.getMessage()
    if has_exc:
        # The formatter renders exc_text when it's set; exc_info goes, so a
        # handler that renders it itself (rich's RichHandler) can't.
        out.exc_text = scrub_lines(exc_text or formatted_exc)
        out.exc_info = None
    elif exc_text is not None:
        out.exc_text = scrub_lines(exc_text)
    if stack is not None:
        out.stack_info = scrub_lines(stack)
    return out


def _rewrite_message(out: logging.LogRecord, record: logging.LogRecord, message: str,
                     clean_message: str) -> None:
    """Keep the record's shape where possible (uvicorn's access formatter
    unpacks its five args): whether this is a connection error is decided
    from the whole rendered message, then each string arg is scrubbed as
    part of one (so a host in one arg goes when another arg holds the
    error), and the template, a constant in code, is kept unless it is
    itself unclean. The result is accepted when only the connection-error
    quote rule would still change it: the template's own quotes aren't a
    host. Otherwise the scrubbed whole message with no args; never that for
    an access record, whose formatter would crash on it: every string arg
    is redacted instead."""
    args = record.args
    conn_error = _CONN_ERROR.search(message) is not None
    # A template with its own quoted, parenthesized or "port N" span can put
    # an arg inside it ('at "%s" (%s), port %d'), where the arg alone has no
    # quotes to redact: then only the whole message scrubbed will do. The
    # access log's template is known (method, path, version in its quotes).
    template_wraps = (conn_error and isinstance(record.msg, str) and record.name != "uvicorn.access"
                      and _conn_redact(record.msg) != record.msg)
    if isinstance(record.msg, str) and isinstance(args, tuple) and args and not template_wraps:
        out.msg = record.msg if _clean_but_conn_quotes(record.msg) else scrub_lines(record.msg)
        # An exception or other object renders through str(): scrubbed as
        # that string. Numbers stay numbers, for %d.
        out.args = tuple(a if isinstance(a, (int, float)) and not isinstance(a, bool) or a is None
                         else scrub_lines(a if isinstance(a, str) else str(a), conn_error=conn_error)
                         for a in args)
        try:
            if _clean_but_conn_quotes(out.getMessage()):
                return
        except Exception:
            pass
        if record.name == "uvicorn.access":
            out.msg = record.msg
            out.args = tuple(REDACTED if isinstance(a, str) else a for a in args)
            return
    out.msg, out.args = clean_message, None


class SecretScrubFilter(logging.Filter):
    """On a handler: what it writes has no connection strings, passwords,
    or database hosts and users (scrub_text over the message, the exception
    text, the traceback and stack_info). Never raises, never drops a record:
    if scrubbing fails the line says WITHHELD."""

    def filter(self, record):
        try:
            rv = _scrub_record(record)
            if rv is not True and sys.version_info < (3, 12):
                # Before 3.12 a returned record is only "yes": scrub in place.
                record.__dict__.update(rv.__dict__)
                return True
            return rv
        except Exception:
            try:
                return logging.makeLogRecord({
                    "name": getattr(record, "name", "root"),
                    "levelno": getattr(record, "levelno", logging.ERROR),
                    "levelname": getattr(record, "levelname", "ERROR"),
                    "created": getattr(record, "created", 0),
                    "msecs": getattr(record, "msecs", 0),
                    "msg": WITHHELD,
                })
            except Exception:
                return logging.makeLogRecord({"msg": WITHHELD})


_FILTER = SecretScrubFilter()


def _all_handlers() -> list[logging.Handler]:
    handlers: list[logging.Handler] = list(logging.getLogger().handlers)
    for _ in range(3):  # another thread may add a logger mid-walk
        try:
            loggers = list(logging.Logger.manager.loggerDict.values())
            break
        except RuntimeError:
            loggers = []
    for lg in loggers:
        if isinstance(lg, logging.Logger):
            handlers.extend(lg.handlers)
    if logging.lastResort is not None:
        handlers.append(logging.lastResort)
    return handlers


def _scrubbed_traceback(exc_type, exc, tb) -> str:
    return scrub_lines("".join(traceback.format_exception(exc_type, exc, tb)))


def _excepthook(exc_type, exc, tb):
    try:
        sys.stderr.write(_scrubbed_traceback(exc_type, exc, tb))
    except Exception:
        try:
            sys.stderr.write(f"{WITHHELD} ({getattr(exc_type, '__name__', 'exception')})\n")
        except Exception:
            pass


def _threading_excepthook(args):
    if args.exc_type is SystemExit:
        return  # what the default hook does
    try:
        name = args.thread.name if args.thread is not None else threading.get_ident()
        sys.stderr.write(f"Exception in thread {name}:\n"
                         + _scrubbed_traceback(args.exc_type, args.exc_value, args.exc_traceback))
    except Exception:
        try:
            sys.stderr.write(f"{WITHHELD} ({getattr(args.exc_type, '__name__', 'exception')})\n")
        except Exception:
            pass


def install_log_scrubbing() -> None:
    """Put SecretScrubFilter on every handler that exists now (the root's,
    uvicorn's, FastMCP's, logging's last resort) and scrub what uncaught
    exceptions print. Idempotent; call it again after anything adds a
    handler (logging.basicConfig). A handler added later and never followed
    by a call isn't covered.

    Call it before sentry_sdk.init: Sentry's excepthook integration wraps
    whatever sys.excepthook is at init, so it still captures and then hands
    over to this one. Installed after, this hook would replace Sentry's.

    Not covered: print() (scrub what's printed: scrub_text); a handler added
    after the last call; a non-default excepthook someone else installed
    first (left alone, so Sentry's isn't replaced); a crash in uvicorn's
    --reload worker before logging is set up, which multiprocessing prints
    itself; and logging's own "--- Logging error ---" dump when a stream
    or formatter fails, which prints the args' repr."""
    for handler in _all_handlers():
        if not any(isinstance(f, SecretScrubFilter) for f in handler.filters):
            handler.addFilter(_FILTER)
    if sys.excepthook is sys.__excepthook__:
        sys.excepthook = _excepthook
    if threading.excepthook is threading.__excepthook__:
        threading.excepthook = _threading_excepthook


# Keys whose value is dropped whole, wherever they appear in an event
# (frame vars, extra, contexts, span data).
# An email-named key's value goes too (HUD-443): set_user/extra/a
# breadcrumb's data with {"email": ...}, whatever its value looks like.
_SENSITIVE_KEYS = re.compile(
    r"^(dsn|database_url|db_url|conninfo|connection_string|password|passwd|pwd|secret"
    r"|api_?key|alphagenome_api_key|gemini_api_key"
    r"|e_?mail|user_e_?mail|owner_e_?mail|e_?mail_address|recipient|to_addr(?:ess)?)$",
    re.IGNORECASE,
)


def _scrub(value, depth: int = 0):
    if depth > 40:
        return REDACTED  # fail closed; Sentry trims well before this
    if isinstance(value, str):
        return scrub_text(value)
    if isinstance(value, dict):
        return {
            k: ("[Filtered]" if isinstance(k, str) and _SENSITIVE_KEYS.match(k)
                else _scrub(v, depth + 1))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_scrub(v, depth + 1) for v in value]
    if isinstance(value, tuple):
        return tuple(_scrub(v, depth + 1) for v in value)
    return value


def scrub_event(event, hint=None):
    """Sentry's before_send, before_send_transaction and before_breadcrumb
    (an event or a breadcrumb, both dicts): every string in the
    event (exception values, log messages and their params, breadcrumbs,
    frame vars if any, request data, span data) through `scrub_text`, and
    the value of any dsn/password-named key dropped. The client keeps the
    DSN Sentry itself sends to; this never touches it."""
    try:
        return _scrub(event)
    except Exception:
        # Failing to scrub must not send the unscrubbed event (or crumb).
        return None


def sentry_options(dsn: str, environment: str) -> dict:
    """The keyword arguments for sentry_sdk.init in backend/main.py.

    include_local_variables is off: a frame's locals are where a DSN lives
    (`psycopg2.connect(dsn, ...)`), and nothing here reads them in Sentry.
    max_request_body_size is "never": the Starlette integration attaches
    JSON and form bodies (a food log, a note, a lab value) up to ~10 KB
    whatever send_default_pii says. send_default_pii stays off, so cookies,
    headers with credentials and user IPs aren't attached.

    before_send_log scrubs Sentry's logs product (off unless enable_logs is
    set) where the installed sentry_sdk has the option; 2.0 raises on it as
    an unknown option, so it's passed only when ClientConstructor takes it."""
    options = {
        "dsn": dsn,
        "traces_sample_rate": 0.1,  # 10% of transactions for performance monitoring
        "profiles_sample_rate": 0.1,
        "environment": environment,
        "include_local_variables": False,
        "send_default_pii": False,
        "max_request_body_size": "never",
        "before_send": scrub_event,
        "before_send_transaction": scrub_event,
        "before_breadcrumb": scrub_event,
    }
    if _sentry_accepts("before_send_log"):
        options["before_send_log"] = scrub_event
    return options


def _sentry_accepts(option: str) -> bool:
    try:
        import inspect

        from sentry_sdk.consts import ClientConstructor
        return option in inspect.signature(ClientConstructor.__init__).parameters
    except Exception:
        return False
