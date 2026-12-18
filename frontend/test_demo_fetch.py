#!/usr/bin/env python3
"""The demo's network guard sends no credentials and fails closed (HUD-30, D-09).

Bundles frontend/src/demo/demoFetch.ts with the esbuild vite already ships
and runs the real module under node, against a fake window whose fetch, XHR
and sendBeacon record what reaches "the network":

  * routeDemoRequest: allowlisted GETs go to /api/demo/<resource> with only
    the `days` query; the real lab paths are rewritten to their demo twins;
    writes, uploads, /api/auth, /api/chat, /api/mcp, /wiki-images, other /api
    routes and anything cross-origin are refused; analytics and assets pass.
  * installDemoFetch: in demo mode a POST, a non-allowlisted GET and an XHR
    upload never reach the network; an allowed GET reaches it rewritten,
    with credentials 'omit' and no Authorization header, from fetch and XHR.

`python frontend/test_demo_fetch.py`.
"""

import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "frontend", "src", "demo", "demoFetch.ts")
ESBUILD = os.path.join(ROOT, "frontend", "node_modules", ".bin", "esbuild")

ROUTES = [
    # (method, url, expected action, expected url or None)
    ("GET", "/api/demo/profile", "demo", "/api/demo/profile"),
    ("GET", "/api/demo/daily?days=30", "demo", "/api/demo/daily?days=30"),
    ("GET", "/api/demo/daily?days=30&user=7&token=x", "demo", "/api/demo/daily?days=30"),
    ("GET", "/api/demo/blood/trends", "demo", "/api/demo/blood/trends"),
    ("GET", "/api/blood/trends", "demo", "/api/demo/blood/trends"),
    ("GET", "/api/blood/reports", "demo", "/api/demo/blood/reports"),
    ("HEAD", "/api/demo/pgx", "demo", "/api/demo/pgx"),
    ("GET", "https://example.com/api/demo/answers", "demo", "/api/demo/answers"),
    ("GET", "/api/demo/../blood/trends/x", "refuse", None),
    ("GET", "/api/demo/persona", "refuse", None),
    ("GET", "/api/demo/", "refuse", None),
    ("GET", "/api/blood/summary", "refuse", None),
    ("GET", "/api/auth/status", "refuse", None),
    ("GET", "/api/me/features", "refuse", None),
    ("GET", "/api/config", "refuse", None),
    ("POST", "/api/chat/stream", "refuse", None),
    ("GET", "/api/chat/history", "refuse", None),
    ("POST", "/api/mcp", "refuse", None),
    ("GET", "/api/mcp", "refuse", None),
    ("POST", "/api/auth/mcp/token", "refuse", None),
    ("GET", "/wiki-images/abc.png", "refuse", None),
    ("POST", "/api/demo/profile", "refuse", None),
    ("PUT", "/api/demo/profile", "refuse", None),
    ("DELETE", "/api/demo/profile", "refuse", None),
    ("POST", "/api/upload/blood-test", "refuse", None),
    ("GET", "https://evil.example/api/demo/profile", "refuse", None),
    ("GET", "//evil.example/x", "refuse", None),
    ("GET", "/oauth/authorize", "refuse", None),
    ("POST", "/ingest/e/", "pass", "https://example.com/ingest/e/"),
    ("GET", "/assets/index-abc.js", "pass", "https://example.com/assets/index-abc.js"),
    ("GET", "/demo/labs", "refuse", None),
]

HARNESS = r"""
import * as M from %(mod)s;
const ORIGIN = 'https://example.com';
const out = { routes: [], calls: [] };
for (const [method, url] of %(routes)s) out.routes.push(M.routeDemoRequest(method, url, ORIGIN));

// A fake window. Anything that reaches `net` reached the network.
const net = [];
class FakeXHR {
  constructor() { this.listeners = {}; this.headers = {}; this.withCredentials = true; }
  addEventListener(k, f) { (this.listeners[k] ||= []).push(f); }
  dispatchEvent(e) { (this.listeners[e.type] || []).forEach(f => f(e)); return true; }
}
FakeXHR.prototype.open = function (method, url) { this.method = method; this.url = url; this.opened = true; };
FakeXHR.prototype.setRequestHeader = function (k, v) { if (!this.opened) throw new Error('not opened'); this.headers[k] = v; };
FakeXHR.prototype.send = function (body) {
  net.push({ via: 'xhr', method: this.method, url: this.url, headers: this.headers, withCredentials: this.withCredentials, body: body ?? null });
};
const win = {
  location: { origin: ORIGIN },
  fetch: async (url, init) => {
    const h = {}; new Headers(init?.headers).forEach((v, k) => { h[k] = v; });
    net.push({ via: 'fetch', url, method: init?.method, credentials: init?.credentials, headers: h, body: init?.body ?? null });
    return new Response('{}', { status: 200 });
  },
  XMLHttpRequest: FakeXHR,
  navigator: { sendBeacon: (url) => { net.push({ via: 'beacon', url }); return true; } },
};
M.installDemoFetch(win);

const r1 = await win.fetch('/api/demo/daily?days=30', { headers: { Authorization: 'Bearer abc', 'X-Time-Zone': 'UTC' }, credentials: 'include' });
const r2 = await win.fetch('/api/blood/trends', { credentials: 'include' });
const r3 = await win.fetch('/api/auth/mcp/token', { method: 'POST', body: '{}' });
const r4 = await win.fetch('/api/genome/pharmcat', { credentials: 'include' });
const r5 = await win.fetch(new URL('https://example.com/api/demo/pgx'));
const r6 = await win.fetch('/api/demo/profile', { method: 'POST', body: 'x' });

const up = new win.XMLHttpRequest();
up.open('POST', '/api/upload/dna');
up.setRequestHeader('Authorization', 'Bearer abc');
let upError = false; up.addEventListener('error', () => { upError = true; });
up.send('file-bytes');
const get = new win.XMLHttpRequest();
get.open('GET', '/api/demo/journal');
get.setRequestHeader('Authorization', 'Bearer abc');
get.send();
const other = new win.XMLHttpRequest();
other.open('GET', '/api/blood/summary');
other.send();

const b1 = win.navigator.sendBeacon('/ingest/e/', 'x');
const b2 = win.navigator.sendBeacon('/api/support/requests', 'x');
await new Promise(r => setTimeout(r, 10));

out.status = [r1.status, r2.status, r3.status, r4.status, r5.status, r6.status];
out.refusedBody = await r3.json();
out.upError = upError;
out.beacons = [b1, b2];
out.net = net;
console.log(JSON.stringify(out));
"""

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


def run_node():
    with tempfile.TemporaryDirectory() as d:
        mod = os.path.join(d, "demoFetch.mjs")
        subprocess.run([ESBUILD, SRC, "--format=esm", "--log-level=error", f"--outfile={mod}"], check=True)
        harness = os.path.join(d, "harness.mjs")
        with open(harness, "w") as fh:
            fh.write(HARNESS % {"mod": json.dumps(mod), "routes": json.dumps([[m, u] for m, u, _, _ in ROUTES])})
        r = subprocess.run(["node", harness], capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            raise RuntimeError(r.stderr[-2000:])
        return json.loads(r.stdout.strip().splitlines()[-1])


def test_all():
    if not os.path.exists(ESBUILD):
        check("esbuild present (npm ci in frontend)", False)
        return
    out = run_node()

    for (method, url, action, expect), got in zip(ROUTES, out["routes"]):
        ok = got["action"] == action and (expect is None or got.get("url") == expect)
        check(f"{method} {url} -> {action}", ok, got)

    net = out["net"]
    urls = [n["url"] for n in net]
    check("exactly the allowed requests reached the network",
          urls == ["/api/demo/daily?days=30", "/api/demo/blood/trends", "/api/demo/pgx",
                   "https://example.com/ingest/e/"], urls)
    fetches = [n for n in net if n["via"] == "fetch"]
    check("every fetch omits credentials", all(n["credentials"] == "omit" for n in fetches), fetches)
    check("no fetch carries Authorization",
          all("authorization" not in {k.lower() for k in n["headers"]} for n in fetches), fetches)
    check("demo fetches are GETs with no body", all(n["method"] == "GET" and n["body"] is None for n in fetches), fetches)
    check("refused requests answer 403 locally", out["status"] == [200, 200, 403, 403, 200, 403], out["status"])
    check("the refusal says so with a code", out["refusedBody"].get("code") == "demo_refused", out["refusedBody"])
    xhrs = [n for n in net if n["via"] == "xhr"]
    check("the XHR upload never reached the network", not any("upload" in n["url"] for n in xhrs) and out["upError"], xhrs)
    check("a non-allowlisted XHR never reached the network", not any("summary" in n["url"] for n in xhrs), xhrs)
    check("no XHR at all reaches the network, even to a demo resource (S1)", xhrs == [], xhrs)
    check("sendBeacon passes analytics only", out["beacons"] == [True, False], out["beacons"])


def test_main_installs_the_guard_first_and_only_on_web_demo_paths():
    src = open(os.path.join(ROOT, "frontend", "src", "main.tsx")).read()
    guard = open(os.path.join(ROOT, "frontend", "src", "demo", "installGuard.ts")).read()
    check("main.tsx's first line imports the guard (S2)",
          src.splitlines()[0].startswith("import { DEMO_PAGE } from './demo/installGuard'"))
    check("the guard decides demo mode from the path and the platform, and installs on import",
          "export const DEMO_PAGE = !IS_NATIVE && isDemoPath(window.location.pathname)" in guard
          and "\nif (DEMO_PAGE) installDemoFetch()" in guard)
    i_native = src.find("installNativeFetch()")
    check("the native patch and the app live in startApp only",
          src.find("function startApp()") < i_native and "if (DEMO) startDemo()\nelse startApp()" in src)
    check("no stored flag decides demo mode", "localStorage" not in guard)


def _run():
    for t in (test_all, test_main_installs_the_guard_first_and_only_on_web_demo_paths):
        try:
            t()
        except Exception as e:  # noqa: BLE001
            check(t.__name__, False, f"{type(e).__name__}: {e}")
    print("all passed" if not failures else f"{len(failures)} failed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
