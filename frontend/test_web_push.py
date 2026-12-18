#!/usr/bin/env python3
"""Push notifications, the frontend (HUD-320).

Runs public/sw.js under node in a fake worker scope and fires its push and
notificationclick events: a tap opens only a same-origin path, and a payload
that isn't JSON still shows a notification. Runs the base64url decoder from
lib/webPush.ts. Then static checks for what a function can't carry: nothing
asks for permission on load, sign-out unsubscribes before the session ends,
and the worker never caches.

`python frontend/test_web_push.py`.
"""

import json
import pathlib
import re
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent
SRC = ROOT / "src"
SW = ROOT / "public" / "sw.js"

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def read(rel):
    return (SRC / rel).read_text()


def strip_comments(src):
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"(^|[^:])//[^\n]*", r"\1", src)


def function_body(src, name):
    """The text of `function name(...) { ... }` up to its closing brace."""
    m = re.search(r"function " + re.escape(name) + r"\b[^{]*\{", src)
    if not m:
        return None
    depth, i = 1, m.end()
    while depth and i < len(src):
        depth += {"{": 1, "}": -1}.get(src[i], 0)
        i += 1
    return src[m.start():i]


# A fake ServiceWorkerGlobalScope: records what the worker does.
HARNESS = r"""
const fs = require('fs')
const vm = require('vm')
const code = fs.readFileSync(process.argv[2], 'utf8')
const cases = JSON.parse(process.argv[3])
const ORIGIN = 'https://example.com'

async function runCase(c) {
  const log = { opened: [], navigated: [], shown: [], focused: 0, closed: 0 }
  const listeners = {}
  const clientList = (c.clients || []).map(u => ({
    url: u,
    focus() { log.focused++; return Promise.resolve(this) },
    navigate(to) { log.navigated.push(to); return Promise.resolve(this) },
  }))
  const self = {
    location: { origin: ORIGIN },
    addEventListener(t, f) { listeners[t] = f },
    skipWaiting() {},
    registration: { showNotification(title, opts) { log.shown.push({ title, opts }); return Promise.resolve() } },
    clients: {
      claim() { return Promise.resolve() },
      matchAll() { return Promise.resolve(clientList) },
      openWindow(u) { log.opened.push(u); return Promise.resolve(null) },
    },
  }
  const ctx = vm.createContext({ self, URL, console })
  vm.runInContext(code, ctx)
  log.listeners = Object.keys(listeners).sort()
  let wait = Promise.resolve()
  const ev = { waitUntil(p) { wait = p } }
  if (c.type === 'push') {
    ev.data = c.raw === null ? null : {
      json() { return JSON.parse(c.raw) },
    }
    listeners.push(ev)
  } else {
    ev.notification = { data: { url: c.url }, close() { log.closed++ } }
    listeners.notificationclick(ev)
  }
  await wait
  return log
}

(async () => {
  const out = {}
  for (const [name, c] of Object.entries(cases)) {
    try { out[name] = await runCase(c) } catch (e) { out[name] = { error: String(e) } }
  }
  console.log(JSON.stringify(out))
})()
"""


def run_sw(cases):
    with tempfile.TemporaryDirectory() as tmp:
        h = pathlib.Path(tmp) / "harness.js"
        h.write_text(HARNESS)
        r = subprocess.run(["node", str(h), str(SW), json.dumps(cases)], capture_output=True, text=True)
        if r.returncode != 0:
            raise AssertionError(f"node failed: {r.stderr[-600:]}")
        return json.loads(r.stdout)


def test_service_worker():
    print("sw.js")
    tap = lambda url, clients=(): {"type": "click", "url": url, "clients": list(clients)}
    cases = {
        "relative": tap("/gratitude"),
        "absolute": tap("https://evil.example/x"),
        "protocol_relative": tap("//evil.example/x"),
        "backslash": tap("/\\evil.example/x"),
        "tab": tap("/\t/evil.example"),
        "newline": tap("/\n/evil.example"),
        "carriage_return": tap("/\r/evil.example"),
        "javascript": tap("javascript:alert(1)"),
        "not_string": tap(None),
        "existing_tab": tap("/gratitude", ["https://example.com/settings"]),
        "foreign_tab": tap("/gratitude", ["https://other.example/"]),
        "push_json": {"type": "push", "raw": json.dumps({"title": "Gratitude", "body": "b", "url": "/gratitude"})},
        "push_bad_json": {"type": "push", "raw": "not json"},
        "push_no_data": {"type": "push", "raw": None},
        "push_evil_url": {"type": "push", "raw": json.dumps({"title": "t", "url": "https://evil.example/"})},
    }
    out = run_sw(cases)
    for k, v in out.items():
        check(f"{k} ran", "error" not in v, v.get("error", ""))
    check("a relative path opens", out["relative"]["opened"] == ["/gratitude"], out["relative"])
    check("the notification is closed on tap", out["relative"]["closed"] == 1)
    for k in ("absolute", "protocol_relative", "backslash", "tab", "newline", "carriage_return",
              "javascript", "not_string"):
        check(f"{k} URL opens the app's root, not the URL", out[k]["opened"] == ["/"], out[k])
    check("an open tab is focused and navigated",
          out["existing_tab"]["navigated"] == ["/gratitude"] and out["existing_tab"]["opened"] == []
          and out["existing_tab"]["focused"] == 1, out["existing_tab"])
    check("another site's tab is left alone",
          out["foreign_tab"]["navigated"] == [] and out["foreign_tab"]["opened"] == ["/gratitude"], out["foreign_tab"])
    s = out["push_json"]["shown"]
    check("push shows the payload",
          len(s) == 1 and s[0]["title"] == "Gratitude" and s[0]["opts"]["body"] == "b"
          and s[0]["opts"]["data"]["url"] == "/gratitude", s)
    for k in ("push_bad_json", "push_no_data"):
        s = out[k]["shown"]
        check(f"{k} still shows a generic notification",
              len(s) == 1 and s[0]["title"] == "Autome" and s[0]["opts"]["data"]["url"] == "/", s)
    s = out["push_evil_url"]["shown"]
    check("a pushed absolute URL is not stored", s and s[0]["opts"]["data"]["url"] == "/", s)
    check("no fetch handler: the worker never serves or caches",
          out["relative"]["listeners"] == ["activate", "install", "notificationclick", "push"],
          out["relative"]["listeners"])
    code = strip_comments(SW.read_text())
    check("no Cache Storage", "caches" not in code)
    check("the notification icon is the PNG", out["push_json"]["shown"][0]["opts"]["icon"] == "/notification-icon.png")
    png = ROOT / "public" / "notification-icon.png"
    head = png.read_bytes()[:24] if png.exists() else b""
    w, h = (int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")) if len(head) == 24 else (0, 0)
    check("the icon is a PNG of at least 192px", head[:8] == b"\x89PNG\r\n\x1a\n" and w >= 192 and h >= 192, (w, h))


def test_base64url():
    print("lib/webPush.ts")
    src = read("lib/webPush.ts")
    fn = function_body(src, "urlBase64ToUint8Array")
    check("decoder found", fn is not None)
    if fn is None:
        return
    js = re.sub(r":\s*Uint8Array<ArrayBuffer>", "", fn).replace("b64url: string", "b64url")
    script = js + r"""
const k = 'BEl62iUYgUivxIkv69yViEuiBIa-Ib9-SkvMeAtA3LFgDzkrxZJjSgSnfckjBJuBkr3qBUYIHBQFLXYp5Nksh8U'
const b = urlBase64ToUint8Array(k)
const back = Buffer.from(b).toString('base64url')
console.log(JSON.stringify({ len: b.length, first: b[0], roundtrip: back === k,
  short: Array.from(urlBase64ToUint8Array('-_8')) }))
"""
    r = subprocess.run(["node", "-e", script], capture_output=True, text=True)
    check("decoder runs", r.returncode == 0, r.stderr[-400:])
    if r.returncode != 0:
        return
    out = json.loads(r.stdout)
    check("a VAPID key decodes to 65 bytes, uncompressed point", out["len"] == 65 and out["first"] == 4, out)
    check("round-trips", out["roundtrip"])
    check("url-safe alphabet and padding", out["short"] == [251, 255], out)


# lib/webPush.ts in a fake browser: a module with IS_NATIVE pinned false,
# compiled by esbuild, driven by stubs that log every call in order.
WEBPUSH_HARNESS = r"""
const log = []
let subStatuses = []
let permission = 'default'
let answer = 'granted'
let n = 0
const makeSub = () => {
  const endpoint = 'https://push.example/' + (++n)
  return {
    endpoint,
    options: { applicationServerKey: null },
    toJSON() { return { endpoint, keys: { p256dh: 'p', auth: 'a' } } },
    unsubscribe() { log.push('unsubscribe ' + endpoint); return Promise.resolve(true) },
  }
}
let current = null
const reg = { pushManager: {
  getSubscription() { return Promise.resolve(current) },
  subscribe() { current = makeSub(); log.push('pm.subscribe ' + current.endpoint); return Promise.resolve(current) },
} }
globalThis.window = globalThis
globalThis.PushManager = function () {}
globalThis.Notification = {
  get permission() { return permission },
  requestPermission() { log.push('requestPermission'); permission = answer; return Promise.resolve(answer) },
}
Object.defineProperty(globalThis, 'navigator', { configurable: true, value: { serviceWorker: {
  register() { log.push('register'); return Promise.resolve(reg) },
  ready: Promise.resolve(reg),
  getRegistration() { return Promise.resolve(reg) },
} } })
globalThis.fetch = (url, init) => {
  if (url === '/api/push/web/config') {
    log.push('config')
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ public_key: 'BEl62iUYgUivxIkv69yViEuiBIa-Ib9-SkvMeAtA3LFgDzkrxZJjSgSnfckjBJuBkr3qBUYIHBQFLXYp5Nksh8U' }) })
  }
  const body = JSON.parse(init.body)
  log.push('post ' + url + ' ' + body.endpoint)
  const status = subStatuses.length ? subStatuses.shift() : 200
  return Promise.resolve({ ok: status < 300, status })
}
console.error = () => {}

const m = require(process.argv[2])
const reset = (p, a, statuses) => { log.length = 0; permission = p; answer = a; subStatuses = statuses; current = null; n = 0 }

;(async () => {
  const out = {}
  reset('default', 'granted', [])
  const p = m.enableWebPush()
  out.sync_log = log.slice()
  out.ok = { result: await p, log: log.slice() }

  reset('default', 'denied', [])
  out.denied = { result: await m.enableWebPush(), log: log.slice() }

  reset('granted', 'granted', [409, 200])
  out.taken = { result: await m.enableWebPush(), log: log.slice() }

  reset('granted', 'granted', [409, 409])
  out.taken_twice = { result: await m.enableWebPush(), log: log.slice() }

  reset('granted', 'granted', [409, 200])
  await m.refreshWebPush()
  out.refresh_taken = { log: log.slice() }
  console.log(JSON.stringify(out))
})()
"""


def test_web_push_module():
    print("lib/webPush.ts, run")
    src = read("lib/webPush.ts")
    stubbed = src.replace("import { IS_NATIVE } from './config'", "const IS_NATIVE = false")
    check("config import stubbed", stubbed != src)
    esbuild = ROOT / "node_modules" / ".bin" / "esbuild"
    with tempfile.TemporaryDirectory() as tmp:
        t = pathlib.Path(tmp)
        (t / "webPush.ts").write_text(stubbed)
        r = subprocess.run([str(esbuild), str(t / "webPush.ts"), "--platform=node", "--format=cjs",
                            f"--outfile={t / 'webPush.js'}", "--log-level=error"], capture_output=True, text=True)
        check("compiles", r.returncode == 0, r.stderr[-400:])
        if r.returncode != 0:
            return
        (t / "h.js").write_text(WEBPUSH_HARNESS)
        r = subprocess.run(["node", str(t / "h.js"), str(t / "webPush.js")], capture_output=True, text=True)
        check("runs", r.returncode == 0, r.stderr[-600:])
        if r.returncode != 0:
            return
    out = json.loads(r.stdout)
    check("permission is requested synchronously, inside the click",
          out["sync_log"] == ["requestPermission"], out["sync_log"])
    check("the key is fetched only after the prompt",
          out["ok"]["log"][:2] == ["requestPermission", "config"], out["ok"]["log"])
    check("granted: subscribes and posts", out["ok"]["result"] == "subscribed"
          and out["ok"]["log"][-1] == "post /api/push/web/subscribe https://push.example/1", out["ok"])
    check("denied: reported, nothing posted", out["denied"]["result"] == "denied"
          and not any(x.startswith("post") for x in out["denied"]["log"]), out["denied"])
    taken = out["taken"]["log"]
    check("409: unsubscribe, a fresh endpoint, post again",
          out["taken"]["result"] == "subscribed"
          and [x for x in taken if x != "config" and x != "register"] == [
              "pm.subscribe https://push.example/1",
              "post /api/push/web/subscribe https://push.example/1",
              "unsubscribe https://push.example/1",
              "pm.subscribe https://push.example/2",
              "post /api/push/web/subscribe https://push.example/2"], taken)
    twice = out["taken_twice"]
    check("409 twice: fails, and posts only twice",
          twice["result"] == "failed"
          and sum(x.startswith("post") for x in twice["log"]) == 2, twice)
    check("409 on sign-in refresh retries too, without a prompt",
          "requestPermission" not in out["refresh_taken"]["log"]
          and out["refresh_taken"]["log"][-1] == "post /api/push/web/subscribe https://push.example/2",
          out["refresh_taken"])


def test_no_prompt_on_load():
    print("permission")
    auth = strip_comments(read("contexts/AuthContext.tsx"))
    check("AuthContext no longer calls registerPush", not re.search(r"\bregisterPush\b", auth))
    for word in ("enableNotifications", "enableWebPush", "requestPermission"):
        check(f"AuthContext doesn't call {word}", word not in auth)
    check("AuthContext refreshes on sign-in, both branches", auth.count("refreshPushIfGranted()") == 2)

    push = strip_comments(read("lib/push.ts"))
    web = strip_comments(read("lib/webPush.ts"))
    refresh = function_body(push, "refreshPushIfGranted") or ""
    check("native refresh checks, never requests",
          "checkPermissions" in refresh and "requestPermission" not in refresh, refresh)
    web_refresh = function_body(web, "refreshWebPush") or ""
    check("web refresh needs permission already granted, never requests",
          "Notification.permission !== 'granted'" in web_refresh and "requestPermission" not in web_refresh)
    check("only enableNotifications / enableWebPush ask",
          "requestPermission" not in (function_body(web, "subscribe") or "x")
          and "requestPermission" in (function_body(web, "enableWebPush") or ""))

    # Who calls the asking function: only the gratitude toggle.
    callers = []
    for f in SRC.rglob("*.ts*"):
        rel = str(f.relative_to(SRC))
        if rel in ("lib/push.ts", "lib/webPush.ts"):
            continue
        txt = strip_comments(f.read_text())
        if re.search(r"\b(enableNotifications|enableWebPush)\(", txt) or "requestPermission" in txt \
                and "Notification" in txt:
            callers.append(rel)
    check("asked for only from the gratitude toggle",
          callers == ["components/settings/GratitudeSection.tsx"], callers)
    section = strip_comments(read("components/settings/GratitudeSection.tsx"))
    check("only when turned on", "if (on) void enableNotifications()" in section)
    check("asked before the save, inside the click",
          0 <= section.find("enableNotifications()") < section.find("setEnabled.mutate(on)"))
    check("the denied line comes from enableNotifications' result",
          "setDenied(r === 'denied')" in section and "notificationsDenied()" in section)
    check("iOS and browser copy",
          "Notifications are off for Autome in iOS Settings." in section
          and "Notifications are blocked in this browser. Prompts come by email." in section)
    check("native denied reads checkPermissions, never requests",
          "checkPermissions" in (function_body(push, "notificationsDenied") or "")
          and "requestPermission" not in (function_body(push, "notificationsDenied") or "x"))


def test_logout():
    print("sign-out")
    auth = strip_comments(read("contexts/AuthContext.tsx"))
    logout = function_body(auth, "logout") or ""
    web = logout[logout.find("return\n    }"):] if "return\n    }" in logout else logout
    i, j = web.find("unregisterPush()"), web.find("'/api/auth/logout'")
    check("web sign-out unsubscribes before the session ends", 0 <= i < j, (i, j))
    push = strip_comments(read("lib/push.ts"))
    check("unregisterPush covers the web", "if (!IS_NATIVE) return disableWebPush()" in push)
    dis = function_body(strip_comments(read("lib/webPush.ts")), "disableWebPush") or ""
    check("server told, then the browser unsubscribed",
          0 <= dis.find("/api/push/web/unsubscribe") < dis.find("sub.unsubscribe()"))


def main():
    test_service_worker()
    test_base64url()
    test_web_push_module()
    test_no_prompt_on_load()
    test_logout()
    if failures:
        print(f"\n{len(failures)} failed: {', '.join(failures)}")
        sys.exit(1)
    print("\nall passed")


if __name__ == "__main__":
    main()
