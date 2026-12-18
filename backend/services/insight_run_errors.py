"""Why an insights run failed, as a code the page can key a fixed sentence on.

The DNA and life insights runs store `status = 'failed'` for three different
things: a cancel, the person's Claude sign-in having expired, and everything
else. Their `error_message` holds exception text for the operator (it can
quote a path or a reply), so the API never returns it. It returns one of
these codes instead (HUD-367):

  cancelled               the person (or operator) stopped the run
  claude_signin_expired   their own Claude login died (claude_tenants "auth")
  failed                  anything else, including a run the healer closed

There is no column for the code. It is derived on read from the message the
runner wrote, and the runners write fixed strings for the first two, so the
match is exact rather than a guess at exception wording. An older row whose
message predates these strings reads as `failed`.
"""

from typing import Optional

CANCELLED = "cancelled"
CLAUDE_SIGNIN_EXPIRED = "claude_signin_expired"
FAILED = "failed"

# Both runners' cancel messages start with this, and dna_notify keys on it.
CANCELLED_PREFIX = "Cancelled."

# What a runner stores when the person's Claude sign-in expired. Fixed, so
# run_error_code can match it exactly.
SIGNIN_EXPIRED_MESSAGE = "Claude sign-in expired. Reconnect Claude in Settings."

# What a DNA run stores for any other failure. Fixed: the run row is the
# person's own data and readable through SQL, and exception text can quote
# a path or a reply. The exception itself goes only to the log.
GENERIC_FAILED_MESSAGE = "Generation didn't finish."


def signin_expired(exc: Optional[BaseException]) -> bool:
    """True when the person's own Claude login died somewhere in this
    exception's chain (claude_tenants.ClaudeSigninExpired, which the channel
    and extract layers re-raise `from`). The operator's server session
    expiring is not this: its fix is a login on the server, not Settings, so
    it reads as `failed`. The walk stops at ClaudeChannelUnavailable, which
    is what an operator's dead shared token becomes (claude_extract raises
    it from the tenant's ClaudeSigninExpired), and which ClaudeLoginExpired
    subclasses."""
    from .claude_tenants import ClaudeSigninExpired
    from .claude_channel import ClaudeChannelUnavailable

    seen = 0
    while exc is not None and seen < 20:
        if isinstance(exc, ClaudeChannelUnavailable):
            return False
        if isinstance(exc, ClaudeSigninExpired):
            return True
        exc = exc.__cause__ or exc.__context__
        seen += 1
    return False


def run_error_code(status: Optional[str], error_message: Optional[str]) -> Optional[str]:
    """The code for a run row, or None when the run didn't fail."""
    if status != "failed":
        return None
    msg = error_message or ""
    if msg.startswith(CANCELLED_PREFIX):
        return CANCELLED
    if msg == SIGNIN_EXPIRED_MESSAGE:
        return CLAUDE_SIGNIN_EXPIRED
    return FAILED
