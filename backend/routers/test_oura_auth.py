#!/usr/bin/env python3
"""What "connected" is allowed to mean.

Oura stopped syncing on Sep 12 2026 when its refresh token was refused. The
app showed a green dot and the word Connected for a day, because
/auth/status answered `connected: true` for the presence of a row in
oauth_tokens — a claim about the database, not about the connection.

The consequence was worse than the wrong dot. With `connected` true the UI
offered Sync and Disconnect and no way to authorise again, and Disconnect
deletes every Oura row in the database — 1,452 days of sleep, 335,000
heart-rate samples — on the way to fixing an expired token. The only offered
route back to a working ring destroyed the history it was syncing.

Two rules come out of that, and this pins both:

  * `connected` has to be about the grant, and the only way to know a grant is
    dead is to try it. Expiry alone is not it: an access token expires every
    day and the refresh renews it silently.
  * re-authorising must never require disconnecting first.
"""

import ast
import os
import re
import sys

ROUTER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "oura.py")

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def source():
    with open(ROUTER) as fh:
        return fh.read()


def func(name):
    src = source()
    tree = ast.parse(src)
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, ast.FunctionDef) and n.name == name)
    return "\n".join(src.split("\n")[fn.lineno - 1:fn.end_lineno])


def test_connected_is_not_merely_a_row():
    body = func("get_auth_status")
    check("the health of the grant is computed", "_token_health(row)" in body)
    check("and connected is derived from it",
          '"connected": not health["needs_reauth"]' in body,
          "a literal True here is the bug this file exists for")
    check("the presence of a row is reported separately",
          '"has_token": True' in body,
          "the UI still needs to know whether to say Connect or Re-authorize")


def test_an_expired_token_is_not_a_broken_one():
    """The distinction that matters. Expiry is routine; refusal is not."""
    body = func("_token_health")
    check("expiry is read from the stored timestamp", 'health["expired"]' in body)
    check("an unreadable expiry counts as expired", "except (ValueError, TypeError)" in body)
    check("a live token returns without calling Oura",
          re.search(r'if not health\["expired"\]:\s*\n\s*return health', body) is not None,
          "a status poll must not hit the token endpoint on every request")
    check("only an expired token is probed", "_refresh_access_token()" in body)
    check("and a successful refresh clears the expiry",
          'health["expired"] = False' in body,
          "renewing the token and still reporting it expired is a lie in the other direction")


def test_the_probe_is_throttled():
    """The frontend polls this. A dead refresh token stays dead, so asking
    Oura about it on every poll is noise sent to somebody else's server."""
    src = source()
    check("there is a recheck interval", "_REAUTH_RECHECK_SECONDS" in src)
    check("and a cache keyed by user", "_auth_probe" in src)
    body = func("_token_health")
    check("the cache is consulted before the network",
          body.index("_auth_probe.get(user_id)") < body.index("_refresh_access_token()"))


def test_reauthorizing_does_not_require_disconnecting():
    """The trap. /auth/connect has to work with a token already present, and
    the callback has to overwrite rather than collide."""
    connect = func("initiate_oauth")
    check("connect never looks at the existing token",
          "oauth_tokens" not in connect,
          "a guard here would make Disconnect the only way back")
    callback = func("oauth_callback")
    # The token write moved into _finish_connect (shared by the web callback
    # and the app's confirm), next to the one-account claim it commits with.
    check("the callback replaces the stored token",
          "INSERT OR REPLACE INTO oauth_tokens" in func("_finish_connect")
          and "_finish_connect(" in callback,
          "which backend/database.py rewrites to an upsert on (user_id, service)")
    disconnect = func("disconnect_oura")
    check("disconnect is the only thing that deletes data",
          "DELETE FROM" in disconnect and "DELETE FROM" not in connect
          and "DELETE FROM" not in callback)


def test_disconnect_still_says_what_it_does():
    """Not a behaviour change — a reminder in the place someone would edit it.
    It removes nine tables, and that is why it must never be the fix for a
    token problem."""
    body = func("disconnect_oura")
    tables = re.findall(r"'(oura_\w+)'", body)
    check("it deletes the data tables, not just the token",
          len(tables) >= 8, f"{len(tables)} tables")
    check("including the expensive ones",
          "oura_heart_rate" in tables and "oura_daily_sleep" in tables)


def _run():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            fn()
    print()
    if failures:
        print(f"\033[31m{len(failures)} failed\033[0m: {', '.join(failures)}")
        return 1
    print("\033[32mall passed\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
