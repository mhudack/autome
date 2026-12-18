#!/usr/bin/env python3
"""unregisterPush keeps the stored device token when the server call fails
(HUD-410), and forgets it when the call succeeds.

Bundles `src/lib/push.ts` with esbuild, the Capacitor plugins stubbed, and
runs it under node.

`python frontend/test_push_unregister.py`.
"""

import json
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent
ESBUILD = ROOT / "node_modules" / ".bin" / "esbuild"

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


STUBS = {
    "push-notifications.ts": "export const PushNotifications: any = {}\n",
    "preferences.ts": (
        "const store = () => (globalThis as any).__store as Record<string, string>\n"
        "export const Preferences = {\n"
        "  async get({ key }: any) { return { value: key in store() ? store()[key] : null } },\n"
        "  async set({ key, value }: any) { store()[key] = value },\n"
        "  async remove({ key }: any) { delete store()[key] },\n"
        "}\n"
    ),
    "config.ts": "export const IS_NATIVE = true\n",
    # push.ts keys its registration cache on the session token (HUD-406);
    # unregister never reads it.
    "mobileAuth.ts": "export const getToken = async () => null\nexport const decodeToken = (_t: string) => null\n",
    "webPush.ts": (
        "export const disableWebPush = async () => {}\nexport const enableWebPush = async () => 'failed'\n"
        "export const refreshWebPush = async () => {}\nexport const webPushPermission = () => 'default'\n"
        "export type WebPushResult = string\n"
    ),
}


def scenario(responses, stored=True):
    """Run unregisterPush with a stored token; `responses` are the statuses
    (or 'throw') the server gives, in order. Returns {calls, token}."""
    with tempfile.TemporaryDirectory() as tmp:
        for name, body in STUBS.items():
            pathlib.Path(tmp, name).write_text(body)
        entry = pathlib.Path(tmp, "entry.ts")
        entry.write_text(
            "const g: any = globalThis\n"
            + ("g.__store = { push_device_token: 'tok-1', push_registered: '{}' }\n" if stored else "g.__store = {}\n") +
            f"const responses: any[] = {json.dumps(responses)}\n"
            "let calls = 0\n"
            "const seen: any[] = []\n"
            "g.fetch = async (u: any, o: any) => { seen.push([u, o.body]); const r = responses[calls++]; if (r === 'throw') throw new Error('offline'); return { ok: r >= 200 && r < 300, status: r } }\n"
            "import { unregisterPush } from './push'\n"
            "unregisterPush().then(() => console.log(JSON.stringify({ calls, seen, token: g.__store.push_device_token ?? null, registered: g.__store.push_registered ?? null })))\n"
        )
        src = ROOT / "src" / "lib" / "push.ts"
        pathlib.Path(tmp, "push.ts").write_text(
            src.read_text()
            .replace("'@capacitor/push-notifications'", "'./push-notifications'")
            .replace("'@capacitor/preferences'", "'./preferences'")
        )
        built = os.path.join(tmp, "out.js")
        r = subprocess.run([str(ESBUILD), str(entry), "--bundle", "--platform=node", "--format=cjs",
                            f"--outfile={built}", "--log-level=error"], capture_output=True, text=True)
        if r.returncode != 0:
            raise AssertionError(f"esbuild failed: {r.stderr[-600:]}")
        r = subprocess.run(["node", built], capture_output=True, text=True)
        if r.returncode != 0:
            raise AssertionError(f"node failed: {r.stderr[-600:]}")
        return json.loads(r.stdout.strip().splitlines()[-1])


def main():
    out = scenario([200])
    check("a successful unregister forgets the token", out["calls"] == 1 and out["token"] is None, out)
    out = scenario([500, 200])
    check("a blip is retried once, then forgotten", out["calls"] == 2 and out["token"] is None, out)
    out = scenario([500, 500])
    check("a failed unregister keeps the token", out["calls"] == 2 and out["token"] == "tok-1", out)
    check("a failed unregister still forgets the registration record (HUD-406)",
          out["registered"] is None, out)
    sent = {tuple(x) for x in out["seen"]}
    check("both attempts send this token to /unregister",
          sent == {("/api/push/unregister", json.dumps({"token": "tok-1"}, separators=(",", ":")))}, out)
    out = scenario(["throw", "throw"])
    check("an offline unregister keeps the token", out["calls"] == 2 and out["token"] == "tok-1", out)
    out = scenario([], stored=False)
    check("nothing stored means nothing to post", out["calls"] == 0, out)
    out = scenario([401, 401])
    check("an expired session keeps the token", out["token"] == "tok-1", out)
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
