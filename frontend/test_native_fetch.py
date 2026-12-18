#!/usr/bin/env python3
"""The app drops its token only when the server confirms it's dead (HUD-433).

nativeFetch cleared the stored token on any 401 from any endpoint. A busy
connection pool once made the sign-in check answer 401 for a valid token, and
the iOS app signed itself out about once a day, then ran on with no token.

Bundles the real frontend/src/lib/nativeFetch.ts with the esbuild vite ships,
against stub ./config and ./mobileAuth modules, and runs it under node with a
fake fetch:

  * a 401 from one endpoint, then 200 from the check: the token is kept and
    no sign-out event fires;
  * a 401 and a 401 from the check: the token is cleared and the event fires
    once;
  * ten parallel 401s make one check, not ten;
  * the check sends the same token, to /api/me/features;
  * a token replaced by a new sign-in while the check ran is kept;
  * a network failure during the check keeps the token;
  * no token: a 401 makes no check;
  * an upload (XHR) that gets a 401 makes the same check, and keeps the
    token when the check passes;
  * AuthContext listens for the sign-out event and runs the local half of
    logout() (account state, widget, location, a reload), not just
    setUser(null).

`python frontend/test_native_fetch.py`.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "frontend", "src", "lib", "nativeFetch.ts")
ESBUILD = os.path.join(ROOT, "frontend", "node_modules", ".bin", "esbuild")

CONFIG = "export const IS_NATIVE = true\nexport const API_ORIGIN = 'https://api.test'\n"
MOBILE_AUTH = """
export const SIGNED_OUT_EVENT = 'fulldna:signed-out'
export async function getToken() { return (globalThis as any).__token }
export async function clearToken() { (globalThis as any).__token = null; (globalThis as any).__cleared++ }
"""

HARNESS = r"""
const g = globalThis;
g.__token = null; g.__cleared = 0;
const events = [];
g.window = g;
g.addEventListener = () => {};
g.dispatchEvent = (e) => { events.push(e.type); return true };
let xhrStatus = 200;
g.XMLHttpRequest = function () { this.handlers = {}; };
g.XMLHttpRequest.prototype.open = function () {};
g.XMLHttpRequest.prototype.send = function () {
  this.status = xhrStatus; setTimeout(() => (this.handlers.load || []).forEach((h) => h()), 1) };
g.XMLHttpRequest.prototype.setRequestHeader = function () {};
g.XMLHttpRequest.prototype.addEventListener = function (t, h) { (this.handlers[t] ||= []).push(h) };

let script = {};   // url path -> status, or 'throw'
const calls = [];
g.fetch = async (url, init) => {
  const path = new URL(url).pathname;
  const auth = new Headers(init && init.headers).get('Authorization');
  calls.push({ path, auth });
  if (script.beforeCheck && path === '/api/me/features') script.beforeCheck();
  const s = script[path] ?? 200;
  if (s === 'throw') throw new TypeError('network');
  return new Response('{}', { status: s });
};

const m = require(process.argv[2]);
m.installNativeFetch();
const settle = () => new Promise((r) => setTimeout(r, 20));

async function scenario(name, setup, run) {
  g.__token = 'T1'; g.__cleared = 0; events.length = 0; calls.length = 0; script = {};
  setup();
  await run();
  await settle();
  return { name, token: g.__token, cleared: g.__cleared, events: [...events],
           checks: calls.filter((c) => c.path === '/api/me/features').map((c) => c.auth),
           calls: calls.length };
}

(async () => {
  const out = [];
  out.push(await scenario('one 401, check says fine', () => { script['/api/x'] = 401 },
    () => fetch('/api/x')));
  out.push(await scenario('one 401, check says 401', () => {
    script['/api/x'] = 401; script['/api/me/features'] = 401 }, () => fetch('/api/x')));
  out.push(await scenario('ten parallel 401s', () => {
    script['/api/x'] = 401; script['/api/me/features'] = 401 },
    () => Promise.all(Array.from({ length: 10 }, () => fetch('/api/x')))));
  out.push(await scenario('new sign-in during the check', () => {
    script['/api/x'] = 401; script['/api/me/features'] = 401;
    script.beforeCheck = () => { g.__token = 'T2' } }, () => fetch('/api/x')));
  out.push(await scenario('offline during the check', () => {
    script['/api/x'] = 401; script['/api/me/features'] = 'throw' }, () => fetch('/api/x')));
  out.push(await scenario('xhr 401, check says fine', () => { xhrStatus = 401 }, async () => {
    const x = new XMLHttpRequest(); x.open('POST', '/api/upload/x'); x.send('b');
    await settle(); xhrStatus = 200 }));
  out.push(await scenario('xhr 401, check says 401', () => {
    xhrStatus = 401; script['/api/me/features'] = 401 }, async () => {
    const x = new XMLHttpRequest(); x.open('POST', '/api/upload/x'); x.send('b');
    await settle(); xhrStatus = 200 }));
  out.push(await scenario('no token', () => { g.__token = null; script['/api/x'] = 401 },
    () => fetch('/api/x')));
  console.log(JSON.stringify(out));
})();
"""


def _run():
    if not os.path.exists(ESBUILD):
        print(f"FAIL esbuild missing at {ESBUILD}")
        return 1
    tmp = tempfile.mkdtemp()
    try:
        shutil.copy(SRC, os.path.join(tmp, "nativeFetch.ts"))
        with open(os.path.join(tmp, "config.ts"), "w") as f:
            f.write(CONFIG)
        with open(os.path.join(tmp, "mobileAuth.ts"), "w") as f:
            f.write(MOBILE_AUTH)
        bundle = os.path.join(tmp, "nf.cjs")
        subprocess.run([ESBUILD, os.path.join(tmp, "nativeFetch.ts"), "--bundle",
                        "--platform=node", "--format=cjs", f"--outfile={bundle}"],
                       check=True, capture_output=True)
        harness = os.path.join(tmp, "harness.cjs")
        with open(harness, "w") as f:
            f.write(HARNESS)
        res = subprocess.run(["node", harness, bundle], capture_output=True, text=True, timeout=60)
        if res.returncode != 0:
            print("FAIL harness:", res.stderr[-2000:])
            return 1
        r = {s["name"]: s for s in json.loads(res.stdout.strip().splitlines()[-1])}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    failures = []

    def check(name, cond, detail=""):
        print(f"  {'ok  ' if cond else 'FAIL'} {name} {'' if cond else detail}")
        if not cond:
            failures.append(name)

    s = r["one 401, check says fine"]
    check("one endpoint's 401 keeps the token", s["token"] == "T1" and s["cleared"] == 0, s)
    check("and fires no sign-out", s["events"] == [], s)
    check("the check sends the same token", s["checks"] == ["Bearer T1"], s)
    s = r["one 401, check says 401"]
    check("a confirmed 401 clears the token", s["token"] is None and s["cleared"] == 1, s)
    check("and fires one sign-out", s["events"] == ["fulldna:signed-out"], s)
    s = r["ten parallel 401s"]
    check("ten 401s make one check", len(s["checks"]) == 1, s)
    check("and one sign-out", s["events"] == ["fulldna:signed-out"] and s["cleared"] == 1, s)
    s = r["new sign-in during the check"]
    check("a token replaced mid-check is kept", s["token"] == "T2" and s["cleared"] == 0, s)
    s = r["offline during the check"]
    check("offline keeps the token", s["token"] == "T1" and s["events"] == [], s)
    s = r["xhr 401, check says fine"]
    check("an upload's 401 makes one check and keeps the token",
          s["checks"] == ["Bearer T1"] and s["token"] == "T1" and s["cleared"] == 0, s)
    s = r["xhr 401, check says 401"]
    check("an upload's confirmed 401 clears it", s["token"] is None and s["events"] == ["fulldna:signed-out"], s)

    ctx = open(os.path.join(ROOT, "frontend", "src", "contexts", "AuthContext.tsx")).read()
    body = ctx.split("export async function forgetSignedOutAccount", 1)[-1].split("\n}\n", 1)[0]
    check("AuthContext listens for the sign-out event",
          "addEventListener(SIGNED_OUT_EVENT" in ctx and "forgetSignedOutAccount()" in ctx)
    check("the listener drops what logout() drops, then reloads",
          all(x in body for x in ("resetAnalytics()", "clearLocationSession()", "clearWidgetSession()",
                                  "forgetAccountState()", "window.location.replace('/')")), body[:400])
    s = r["no token"]
    check("no token, no check", s["checks"] == [] and s["events"] == [], s)

    print(f"\n{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
