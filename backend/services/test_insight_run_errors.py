#!/usr/bin/env python3
"""HUD-367: an insights run's failure reaches the page as a code, never text.

  - run_error_code maps the stored message to cancelled /
    claude_signin_expired / failed, exactly
  - signin_expired finds the person's expired login through the channel's
    re-raise, and not the operator's server login or "never connected"
  - claude_tenants raises ClaudeSigninExpired for the broker's "auth",
    still a ClaudeNotConnected for every existing handler
  - both runners write the strings the mapping keys on, and the routers
    return the code and not the stored text

`python backend/services/test_insight_run_errors.py`.
"""

import os
import sys
import types
from pathlib import Path

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
ROOT = Path(_HERE).parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
try:
    import sentry_sdk  # noqa: F401
except ImportError:  # pragma: no cover
    sys.modules["sentry_sdk"] = types.ModuleType("sentry_sdk")

from backend.services import insight_run_errors as RE  # noqa: E402
from backend.services import claude_tenants as CT  # noqa: E402
from backend.services import claude_channel as CH  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}{'' if cond else f'  {str(detail)[:200]}'}")
    if not cond:
        failures.append(name)


def test_run_error_code():
    dna_cancel = "Cancelled. The previous insights were kept; press Regenerate to start again."
    life_cancel = "Cancelled. Anything already written was kept; press Regenerate to start again."
    stale = ("Generation stopped without finishing — usually a deploy restarting the machine "
             "mid-run. Nothing was saved; press Regenerate to start again.")
    cases = [
        (("complete", None), None),
        (("generating", "x"), None),
        ((None, None), None),
        (("failed", dna_cancel), RE.CANCELLED),
        (("failed", life_cancel), RE.CANCELLED),
        (("failed", RE.SIGNIN_EXPIRED_MESSAGE), RE.CLAUDE_SIGNIN_EXPIRED),
        (("failed", stale), RE.FAILED),
        (("failed", "RuntimeError: no reply from the channel after 2 attempt(s): boom"), RE.FAILED),
        (("failed", "Your Claude sign-in has expired. Reconnect Claude in Settings."), RE.FAILED),
        (("failed", None), RE.FAILED),
        (("failed", ""), RE.FAILED),
    ]
    for (status, msg), want in cases:
        got = RE.run_error_code(status, msg)
        check(f"run_error_code({status!r}, {str(msg)[:30]!r}) == {want!r}", got == want, got)
    check("codes are the three PM named", (RE.CANCELLED, RE.CLAUDE_SIGNIN_EXPIRED, RE.FAILED)
          == ("cancelled", "claude_signin_expired", "failed"))


def _chained(*layers):
    """Raise layers[0], then each next one `from` the last; return the top."""
    exc = None
    for make in layers:
        try:
            if exc is None:
                raise make()
            raise make() from exc
        except Exception as e:  # noqa: BLE001
            exc = e
    return exc


def test_signin_expired():
    expired = lambda: CT.ClaudeSigninExpired("expired")  # noqa: E731
    check("the tenant's expired login", RE.signin_expired(expired()))
    check("through the channel's ClaudeNotConnected",
          RE.signin_expired(_chained(expired, lambda: CH.ClaudeNotConnected("x"))))
    check("through a RuntimeError the runner raises from it",
          RE.signin_expired(_chained(expired, lambda: CH.ClaudeNotConnected("x"), lambda: RuntimeError("no reply"))))
    check("as an implicit __context__", RE.signin_expired(_context(expired)))
    check("never connected is not expired", not RE.signin_expired(CT.ClaudeNotConnected("Connect Claude")))
    check("the operator's server login is not this", not RE.signin_expired(CH.ClaudeLoginExpired("login")))
    # claude_extract._extract: an operator's dead shared token is raised as
    # ClaudeChannelUnavailable from the tenant's ClaudeSigninExpired.
    check("an operator's dead shared token is not this",
          not RE.signin_expired(_chained(expired, lambda: CH.ClaudeChannelUnavailable("shared token expired"))))
    check("nor when a runner wraps it",
          not RE.signin_expired(_chained(expired, lambda: CH.ClaudeChannelUnavailable("x"),
                                         lambda: RuntimeError("no reply"))))
    check("a plain error is not", not RE.signin_expired(RuntimeError("boom")))
    check("None is not", not RE.signin_expired(None))
    loop = RuntimeError("a")
    loop.__cause__ = RuntimeError("b")
    loop.__cause__.__cause__ = loop
    check("a cause cycle ends", RE.signin_expired(loop) is False)


def _context(make):
    try:
        try:
            raise make()
        except Exception:
            raise RuntimeError("while handling")
    except RuntimeError as e:
        return e


def test_tenant_result_raises_the_subclass():
    try:
        CT._result({"ok": False, "error": "auth"})
        got = None
    except Exception as e:  # noqa: BLE001
        got = e
    check("auth raises ClaudeSigninExpired", isinstance(got, CT.ClaudeSigninExpired), repr(got))
    check("which is still a ClaudeNotConnected", isinstance(got, CT.ClaudeNotConnected))
    check("with the same wording", str(got) == "Your Claude sign-in has expired. Reconnect Claude in Settings.")
    try:
        CT._result({"ok": False, "error": "not_connected"})
        got = None
    except Exception as e:  # noqa: BLE001
        got = e
    check("not_connected stays plain", type(got) is CT.ClaudeNotConnected, repr(got))


def test_extract_operator_dead_token_is_not_a_signin():
    """claude_extract._extract, behaviorally: the same tenant failure is an
    expired sign-in for a person and not for an operator, whose shared
    token is the server's to fix."""
    import asyncio
    from backend.services import claude_extract as CX

    def expired(*a, **k):
        raise CT.ClaudeSigninExpired("Your Claude sign-in has expired. Reconnect Claude in Settings.")

    real_sync, real_op = CT.extract_sync, CX._operator
    CT.extract_sync = expired
    try:
        got = {}
        for who, is_op in (("operator", True), ("person", False)):
            CX._operator = lambda uid, _v=is_op: _v
            try:
                asyncio.run(CX._extract(7, [{"type": "text", "text": "x"}], timeout_ms=1000,
                                        format_hint=None, feature="test"))
                got[who] = None
            except Exception as e:  # noqa: BLE001
                got[who] = e
    finally:
        CT.extract_sync, CX._operator = real_sync, real_op
    check("operator: ClaudeChannelUnavailable", isinstance(got["operator"], CH.ClaudeChannelUnavailable), repr(got["operator"]))
    check("operator: not read as an expired sign-in", not RE.signin_expired(got["operator"]))
    check("person: ClaudeNotConnected", isinstance(got["person"], CH.ClaudeNotConnected), repr(got["person"]))
    check("person: read as an expired sign-in", RE.signin_expired(got["person"]))


def test_runners_and_routers():
    dna = (ROOT / "backend/services/dna_insights.py").read_text()
    life = (ROOT / "backend/services/life_insights.py").read_text()
    check("cancel prefix matches dna_notify's check", RE.CANCELLED_PREFIX.startswith("Cancelled"))
    check("dna cancel uses the prefix", 'f"{CANCELLED_PREFIX} The previous insights were kept; "' in dna)
    check("life cancel uses the prefix", 'f"{CANCELLED_PREFIX} Anything already written was kept; "' in life)
    check("dna stores only fixed wording",
          "error_message=SIGNIN_EXPIRED_MESSAGE if signin_expired(e) else GENERIC_FAILED_MESSAGE" in dna)
    check("dna's generic failure reads as failed", RE.run_error_code("failed", RE.GENERIC_FAILED_MESSAGE) == RE.FAILED)
    check("dna lets a not-connected login through the chunk loop",
          dna.count("except (ClaudeLoginExpired, ClaudeNotConnected):") >= 3)
    check("dna's no-reply error keeps its cause", "attempt(s): {last}\") from last" in dna)
    check("life stores the fixed sign-in message", "msg = SIGNIN_EXPIRED_MESSAGE" in life)
    check("life's no-reply error keeps its cause", "raise RuntimeError(_NO_REPLY) from last" in life)

    ins = (ROOT / "backend/routers/insights.py").read_text()
    lr = (ROOT / "backend/routers/life_insights.py").read_text()
    check("DNA insights API returns error_code", '"error_code": run_error_code(run["status"], run["error_message"])' in ins)
    check("DNA insights API never returns error_message", '"error_message":' not in ins)
    check("life insights API returns error_code", '"error_code": run_error_code(run["status"], run["error_message"])' in lr)
    check("life insights API never returns the error text", '"error":' not in lr)


def _run():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()


if __name__ == "__main__":
    _run()
    if failures:
        print(f"\n{len(failures)} failed")
        sys.exit(1)
    print("\nall passed")
