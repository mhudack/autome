#!/usr/bin/env python3
"""Settings can re-authorize Oura, and re-authorizing keeps the data.

The ring's connection died on Sep 12 2026 and the app said Connected. The
only control that led back to an authorisation flow was Disconnect, which
deletes every Oura reading in the database on its way to fixing a token.

So the UI has two obligations, and neither is expressible in a typecheck:

  * Settings offers re-authorisation. It is where you look when an
    integration breaks, and it had nothing about Oura in it at all.
  * The re-authorise control is a separate control from Disconnect, offered
    while a token exists, and Disconnect says what it destroys before it does
    it.
"""

import os
import re
import sys

SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "src")
SECTION = os.path.join(SRC, "components", "settings", "OuraSection.tsx")

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def read(path):
    with open(path) as fh:
        return fh.read()


def test_settings_has_an_oura_section():
    settings = read(os.path.join(SRC, "pages", "Settings.tsx"))
    check("the section exists", os.path.exists(SECTION))
    check("Settings imports it", "components/settings/OuraSection" in settings)
    check("and renders it", "<OuraSection />" in settings)


def test_it_offers_reauthorization_while_connected():
    body = read(SECTION)
    check("it starts the OAuth flow", "useOuraConnect" in body)
    check("and names the action for a token that already exists",
          "'Re-authorize'" in body,
          "'Connect' reads as a thing you cannot do when already connected")
    # The connect button must not be gated on the absence of a token.
    # mutate() takes the entry point now (lib/deviceConnect); any argument.
    m = re.search(r"onClick=\{\(\) => connect\.mutate\([^)]*\)\}\s*\n\s*disabled=\{([^}]*)\}", body)
    check("the button is found", m is not None)
    if m:
        check("it is not disabled just because a token exists",
              "has_token" not in m.group(1),
              m.group(1))


def test_the_status_it_shows_is_the_honest_one():
    body = read(SECTION)
    check("it reads needs_reauth", "needs_reauth" in body,
          "connected alone cannot tell 'never set up' from 'refused'")
    check("it shows what Oura said", "auth_error" in body)
    check("and says the history survives re-authorising",
          "history stays" in body or "history is kept" in body,
          "the reason this was scary is that the only offered fix deleted it")


def test_disconnect_is_separated_and_confirmed():
    body = read(SECTION)
    check("disconnect asks first", "armed" in body)
    check("and says what it deletes",
          "deletes every Oura reading" in body,
          "'Disconnect' does not sound like 'erase four years of sleep'")
    check("it is not beside the primary controls",
          "border-t" in body,
          "it sat one click from Sync")
    # The destructive control is the only red one, and only red on hover for
    # the quiet state.
    check("the quiet state is muted, red on hover",
          "hover:text-red-600" in body)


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
