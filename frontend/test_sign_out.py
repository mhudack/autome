#!/usr/bin/env python3
"""Signing out on a phone leaves nothing for the next person to inherit.

On a shared iPhone, sign-out cleared the bearer token and little else:

  * background location kept uploading with the old token, and its queue —
    which records no owner — went up under whoever signed in next;
  * the in-memory query cache showed the last person's dashboard;
  * the Apple Health switches and cursors carried over, so the next person's
    Health data went into the previous account;
  * unsaved wiki drafts and the push registration did the same (tenancy audit, Oct 2026).

Static checks over the source — the behavior runs in WKWebView and Swift.

`python frontend/test_sign_out.py`.
"""

import pathlib
import re
import sys

SRC = pathlib.Path(__file__).resolve().parent / "src"
IOS = pathlib.Path(__file__).resolve().parent / "ios" / "App" / "App"

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def native_logout_body():
    src = (SRC / "contexts" / "AuthContext.tsx").read_text()
    m = re.search(r"async function logout\(\) \{.*?if \(IS_NATIVE\) \{(.*?)\n    \}", src, re.S)
    return m.group(1) if m else ""


def test_native_logout_runs_every_step_and_reloads():
    body = native_logout_body()
    steps = ["unregisterPush()", "clearLocationSession()",
             "clearWidgetSession()", "logoutNative()", "forgetAccountState()"]
    for step in steps:
        check(f"native logout calls {step}", step in body)
    order = [body.find(s) for s in steps]
    check("uploads and unregistering happen before the token is dropped",
          all(0 <= order[i] < order[steps.index("logoutNative()")] for i in range(steps.index("logoutNative()"))), str(order))
    check("and the webview reloads", "window.location.replace(" in body)


def test_location_token_follows_a_native_login():
    src = (SRC / "contexts" / "AuthContext.tsx").read_text()
    check("syncLocationSession runs when a native session is found", "syncLocationSession()" in src)


def test_every_health_key_is_an_account_key():
    for mod in ("healthSync.ts", "healthMood.ts", "healthNutrition.ts", "healthVitals.ts"):
        src = (SRC / "lib" / mod).read_text()
        consts = dict(re.findall(r"^const ([A-Z_]+) = '(health_[a-z_]+)'", src, re.M))
        m = re.search(r"export const ACCOUNT_KEYS = \[([^\]]*)\]", src)
        listed = {s.strip() for s in m.group(1).split(",")} if m else set()
        missing = set(consts) - listed
        check(f"{mod}: every health_* key is cleared on sign-out", not missing, str(missing))
    sign_out = (SRC / "lib" / "signOut.ts").read_text()
    for mod in ("healthSync", "healthMood", "healthNutrition", "healthVitals"):
        check(f"signOut clears {mod}'s keys", f"from './{mod}'" in sign_out)


def test_local_storage_keys_are_cleared():
    sign_out = (SRC / "lib" / "signOut.ts").read_text()
    for key in ("wiki_drafts_v1", "hh.setup-steps"):
        check(f"{key} cleared on sign-out", f"'{key}'" in sign_out)


def test_location_plugin_drops_its_queue_and_stops():
    swift = (IOS / "LocationPlugin.swift").read_text()
    m = re.search(r"@objc func clearSession\(.*?\n    \}", swift, re.S)
    body = m.group(0) if m else ""
    check("clearSession removes the token", "removeObject(forKey: LocationPlugin.tokenKey)" in body)
    check("stops capture", "stopMonitoringSignificantLocationChanges()" in body and "enabledKey" in body)
    check("and deletes the queue", "removeItem(at: self.queueURL)" in body)


def test_push_token_survives_a_relaunch_for_unregistering():
    src = (SRC / "lib" / "push.ts").read_text()
    check("device token persisted", "Preferences.set({ key: DEVICE_TOKEN_KEY" in src)
    check("unregister falls back to the stored token", "Preferences.get({ key: DEVICE_TOKEN_KEY })" in src)


def _run():
    for t in (test_native_logout_runs_every_step_and_reloads, test_location_token_follows_a_native_login,
              test_every_health_key_is_an_account_key, test_local_storage_keys_are_cleared,
              test_location_plugin_drops_its_queue_and_stops, test_push_token_survives_a_relaunch_for_unregistering):
        print(t.__name__)
        t()
    print(f"\n{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
