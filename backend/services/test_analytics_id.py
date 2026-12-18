#!/usr/bin/env python3
"""Nothing that names a person reaches PostHog (HUD-125).

Every server event and the web app's identify used the person's email as
PostHog's distinct id, so genome_import_completed told a US processor that a
named person had uploaded their genome. These pin the replacement:

  * a person's analytics id is a random UUID stored on their account: stable
    for them, different for everyone, and not the user id or anything
    computed from the address;
  * every event goes out under that id, with no email or name anywhere in
    what is sent, however the caller passed the person in;
  * capture() refuses an address as a distinct id, and the flag request sends
    the id and an operator bit, never the address;
  * no call site in the backend or the web app hands PostHog an address or a
    name.

No database: lookups run against small fakes.
"""

import base64
import contextlib
import hashlib
import json
import os
import re
import sys
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("POSTHOG_PROJECT_TOKEN", "phc_test_placeholder_token")
os.environ.setdefault("DATABASE_URL", "postgresql://test@127.0.0.1:1/test")

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


EMAIL = "Pat.Person@Example.com"
NAME = "Pat Person"
USERS = {7: {"email": EMAIL, "name": NAME, "analytics_id": "0b8f8a52-6f43-4c1e-9d6e-2a7c51d3e4f0"},
         8: {"email": "sam@example.com", "name": "Sam", "analytics_id": "e2c4a1d7-93b5-4f08-8a6c-71d0b9e3f215"}}


class FakeConn:
    """Answers the analytics id lookups from USERS plus optional address rows."""

    def __init__(self, identities=None, grants=None, waitlist=None):
        self.identities = identities or {}     # address -> user id
        self.grants = grants or {}             # address -> analytics id
        self.waitlist = waitlist or {}         # address -> analytics id
        self.sql: list[str] = []

    def execute(self, sql, params=()):
        self.sql.append(sql)
        key = params[0] if params else None
        row = None
        if "FROM users WHERE id" in sql:
            u = USERS.get(int(key))
            row = {"analytics_id": u["analytics_id"]} if u else None
        elif "FROM user_identities" in sql:
            uid = self.identities.get(key)
            row = {"analytics_id": USERS[uid]["analytics_id"]} if uid else None
        elif "FROM users WHERE lower(email)" in sql:
            u = next((u for u in USERS.values() if u["email"].lower() == key), None)
            row = {"analytics_id": u["analytics_id"]} if u else None
        elif "FROM access_grants" in sql:
            row = {"analytics_id": self.grants[key]} if key in self.grants else None
        elif "FROM waitlist" in sql:
            row = {"analytics_id": self.waitlist[key]} if key in self.waitlist else None

        class R:
            def fetchone(_):
                return row
        return R()


@contextlib.contextmanager
def database(conn):
    from backend import database as db_mod
    saved = db_mod.get_db_context
    db_mod.get_db_context = contextlib.contextmanager(lambda: (yield conn))
    try:
        yield
    finally:
        db_mod.get_db_context = saved


@contextlib.contextmanager
def posthog_on():
    from backend.services import analytics as a
    saved = (os.environ.get("POSTHOG_ENABLED"), a._ensure_worker, a.httpx.post, dict(a._ids))
    os.environ["POSTHOG_ENABLED"] = "1"
    a._ensure_worker = lambda: None
    posted: list[dict] = []

    class Res:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"flags": {}}
    a.httpx.post = lambda url, json=None, timeout=None: (posted.append({"url": url, "json": json}), Res())[1]
    a._ids.clear()
    try:
        yield posted
    finally:
        while not a._q.empty():
            a._q.get_nowait()
        env, a._ensure_worker, a.httpx.post, ids = saved
        a._ids.clear(); a._ids.update(ids)
        if env is None:
            os.environ.pop("POSTHOG_ENABLED", None)
        else:
            os.environ["POSTHOG_ENABLED"] = env


def flush():
    """Send what's queued, as the sender thread would."""
    from backend.services import analytics as a
    batch = []
    while not a._q.empty():
        batch.append(a._q.get_nowait())
    a._send(batch)


def names_nobody(blob: str) -> bool:
    low = blob.lower()
    return ("@" not in low and EMAIL.lower() not in low and "pat person" not in low
            and "sam@example.com" not in low and '"name"' not in low and '"email"' not in low)


def test_an_empty_batch_opens_no_cross_user_read():
    """The sender wakes every few seconds; an idle one must not write an audit line each time."""
    from backend.services import analytics as a, db_context
    opened = []
    real = db_context.cross_user
    db_context.cross_user = lambda *args, **kw: (opened.append(args), real(*args, **kw))[1]
    try:
        a._send([])
    finally:
        db_context.cross_user = real
    check("an empty batch reads nothing under analytics.resolve", opened == [], str(opened))


# ─── The id itself ────────────────────────────────────────────────────


def test_a_new_id_is_random_and_not_derivable():
    from backend.services import analytics as a
    ids = [a.new_id() for _ in range(2000)]
    check("every id is a v4 UUID", all(uuid.UUID(i).version == 4 and str(uuid.UUID(i)) == i for i in ids))
    check("2000 ids, 2000 values", len(set(ids)) == 2000)
    addr = EMAIL.lower()
    derived = {addr, EMAIL, "7",
               hashlib.md5(addr.encode()).hexdigest(), hashlib.sha1(addr.encode()).hexdigest(),
               hashlib.sha256(addr.encode()).hexdigest(), base64.b64encode(addr.encode()).decode(),
               str(uuid.uuid3(uuid.NAMESPACE_DNS, addr)), str(uuid.uuid5(uuid.NAMESPACE_DNS, addr))}
    check("not the user id, the address, or a hash or name-based UUID of it",
          not (set(ids) & derived) and not any(i.replace("-", "") in derived for i in ids))
    src = open(os.path.join(ROOT, "backend", "services", "analytics.py"), encoding="utf-8").read()
    body = src[src.index("def new_id"):src.index("def is_safe_id")]
    check("new_id takes no input and uses uuid4", "def new_id() -> str" in body and "uuid.uuid4()" in body)


def test_the_migrations_generate_random_ids():
    for f in ("m192_users_analytics_id.py", "m193_waitlist_grants_analytics_id.py"):
        src = open(os.path.join(ROOT, "backend", "migrations", f), encoding="utf-8").read()
        code = src.split('"""', 2)[2]
        check(f"{f}: gen_random_uuid()", "gen_random_uuid()::text" in code)
        check(f"{f}: no hash, no id or address cast into the value",
              not re.search(r"\bmd5\(|\bsha\d*\(|digest\(|encode\(|id::text|email::text|\|\|\s*email", code, re.I))
    m192 = open(os.path.join(ROOT, "backend", "migrations", "m192_users_analytics_id.py")).read()
    check("m192: every account gets one, and new ones by default",
          "SET DEFAULT gen_random_uuid()::text" in m192 and "SET NOT NULL" in m192
          and "MIGRATION_VERSION = 192" in m192)
    m193 = open(os.path.join(ROOT, "backend", "migrations", "m193_waitlist_grants_analytics_id.py")).read()
    check("m193: waitlist and grants, adopting the account's id first", "MIGRATION_VERSION = 193" in m193
          and m193.index("user_identities") < m193.index("FROM users u WHERE lower(u.email)"))


def test_an_id_is_stable_per_person_and_differs_between_people():
    from backend.services import analytics as a
    a._ids.clear()
    conn = FakeConn()
    with database(conn):
        first, again = a.id_for_user(7), a.id_for_user(7)
        other = a.id_for_user(8)
    check("the stored id", first == USERS[7]["analytics_id"])
    check("the same every time", first == again)
    check("looked up once, then remembered",
          sum("FROM users WHERE id" in s for s in conn.sql) == 2, str(conn.sql))
    check("another person, another id", other != first and other == USERS[8]["analytics_id"])
    with database(FakeConn()):
        check("no account, no id", a.id_for_user(99) is None and a.id_for_user(None) is None)
    a._ids.clear()


def test_an_address_adopts_the_id_it_already_has():
    from backend.services import analytics as a
    linked = FakeConn(identities={"pat.work@example.com": 7})
    check("a linked identity resolves to its account's id",
          a.existing_id_for_email(linked, "Pat.Work@Example.com") == USERS[7]["analytics_id"])
    check("an account address resolves to its id",
          a.existing_id_for_email(FakeConn(), EMAIL) == USERS[7]["analytics_id"])
    g = FakeConn(grants={"new@x.com": "aaaaaaaa-0000-4000-8000-000000000001"},
                 waitlist={"new@x.com": "bbbbbbbb-0000-4000-8000-000000000002"})
    check("before an account, the grant's id wins over the waitlist's",
          a.existing_id_for_email(g, "new@x.com") == "aaaaaaaa-0000-4000-8000-000000000001")
    w = FakeConn(waitlist={"new@x.com": "bbbbbbbb-0000-4000-8000-000000000002"})
    check("then the waitlist row's", a.existing_id_for_email(w, "NEW@x.com") == "bbbbbbbb-0000-4000-8000-000000000002")
    fresh = a.id_for_new_row(FakeConn(), "stranger@x.com")
    check("a stranger gets a fresh random id", uuid.UUID(fresh).version == 4)
    check("the address is only a lookup key, lowercased",
          all("%s" in s for s in w.sql) and all("lower(" in s for s in w.sql))


# ─── What is sent ─────────────────────────────────────────────────────


def test_every_event_goes_out_under_the_id_with_no_email_or_name():
    from backend.services import analytics as a, funnel
    with posthog_on() as posted, database(FakeConn(grants={"new@x.com": "aaaaaaaa-0000-4000-8000-000000000001"})):
        funnel.track(7, "onboarding_step_completed", step="genome")
        funnel.genome_import_event(7, "genome_import_completed", kind="array", vendor="23andme",
                                   chip="v5", primary=True, sites_bucket="500k-1M", source="array")
        funnel.track(None, "access_granted", email="New@X.com", source="invite", has_inviter=True)
        a.capture_user(7, "device_connected", {"device": "oura", "$set": {"email": EMAIL, "name": NAME},
                                               "name": NAME, "email": EMAIL})
        a.capture_email("nobody@nowhere.com", "waitlist_joined", {"entry": "landing"})
        a.capture(EMAIL, "first_sign_in", {})
        flush()
    batch = [e for p in posted for e in p["json"]["batch"]]
    blob = json.dumps(posted)
    check("everything that left names nobody", names_nobody(blob), blob[:400])
    who = {e["event"]: e["distinct_id"] for e in batch}
    check("account events under the account's analytics id",
          who.get("onboarding_step_completed") == who.get("genome_import_completed")
          == who.get("device_connected") == USERS[7]["analytics_id"], str(who))
    check("the import_outcome twin too", who.get("import_outcome") == USERS[7]["analytics_id"])
    check("a pre-account event under the grant's id", who.get("access_granted") == "aaaaaaaa-0000-4000-8000-000000000001")
    check("an address with no id sends nothing", "waitlist_joined" not in who)
    check("an address as a distinct id sends nothing", "first_sign_in" not in who)
    check("no lookup key survives", not any(k in e for e in batch for k in ("_user_id", "_email")))
    dev = next((e for e in batch if e["event"] == "device_connected"), {})
    check("name and email stripped from properties and $set",
          "name" not in dev.get("properties", {}) and "email" not in dev.get("properties", {})
          and dev.get("properties", {}).get("$set") == {}, str(dev))


def test_flags_ask_with_the_id_and_an_operator_bit():
    from backend.services import analytics as a
    with posthog_on() as posted, database(FakeConn()):
        a._flag_cache.clear()
        a.feature_enabled(7, a.MIKE_ONLY, is_operator=True)
        a._flag_cache.clear()
    sent = posted[0]["json"] if posted else {}
    check("the flag request carries the analytics id", sent.get("distinct_id") == USERS[7]["analytics_id"], str(sent))
    check("and only the operator bit as a person property", sent.get("person_properties") == {"operator": True})
    check("no address in it", names_nobody(json.dumps(sent)))


# ─── Every call site ──────────────────────────────────────────────────

BACKEND_DIRS = ("backend", "mcp_server", "scripts", "pipeline")


def _sources():
    for d in BACKEND_DIRS:
        for dirpath, _, files in os.walk(os.path.join(ROOT, d)):
            if "node_modules" in dirpath or "/." in dirpath:
                continue
            for f in files:
                if f.endswith(".py") and not f.startswith("test_"):
                    p = os.path.join(dirpath, f)
                    yield os.path.relpath(p, ROOT), open(p, encoding="utf-8", errors="replace").read()


def _calls(src: str, name: str):
    """Each call to `name(`, as its argument text (balanced parentheses)."""
    for m in re.finditer(rf"\b{re.escape(name)}\(", src):
        i, depth = m.end(), 1
        while i < len(src) and depth:
            depth += {"(": 1, ")": -1}.get(src[i], 0)
            i += 1
        yield src[m.end():i - 1]


def test_no_backend_call_site_sends_an_address_or_a_name():
    bad = []
    seen = 0
    for path, src in _sources():
        for fn in ("analytics.capture", "capture"):
            for args in _calls(src, fn):
                if fn == "capture" and "analytics.capture(" not in src and path != "backend/services/analytics.py":
                    continue
                first = args.split(",", 1)[0].strip()
                seen += 1
                if re.search(r"email|addr|\.name\b|login", first, re.I) and "def " not in args:
                    bad.append(f"{path}: capture({first}, …)")
        for args in _calls(src, "feature_enabled"):
            first = args.split(",", 1)[0].strip()
            if "email" in first.lower():
                bad.append(f"{path}: feature_enabled({first}, …)")
        for args in _calls(src, "_mcp_event"):
            if args.split(",")[0].strip() == "email: str" and "user_id" not in args:
                bad.append(f"{path}: _mcp_event without a user id")
        if re.search(r"person_properties[^\n]*email|\"\$set[^\n]*email", src):
            bad.append(f"{path}: an address in person properties")
        if "posthog" in src.lower() or "analytics." in src:
            for m in re.finditer(r"""["'](\$?name|\$?email)["']\s*:""", src):
                line = src[:m.start()].rsplit("\n", 1)[-1] + src[m.start():].split("\n", 1)[0]
                if "capture" in line or "$set" in line or "person_properties" in line:
                    bad.append(f"{path}: {line.strip()}")
    check("capture() calls were found to check", seen > 3, str(seen))
    check("no capture, flag or MCP event keyed by an address", not bad, "; ".join(bad))
    funnel_src = open(os.path.join(ROOT, "backend", "services", "funnel.py")).read()
    check("funnel has no email_of any more", "def email_of" not in funnel_src)
    check("funnel.track sends through capture_user / capture_email",
          "analytics.capture_user(user_id" in funnel_src and "analytics.capture_email(email" in funnel_src)
    for f in ("backend/routers/onboarding.py", "backend/routers/upload.py"):
        s = open(os.path.join(ROOT, f)).read()
        check(f"{f}: no address handed to the funnel", "email=user.email" not in s)


def test_the_web_app_identifies_with_the_id_only():
    fe = os.path.join(ROOT, "frontend", "src")
    lib = open(os.path.join(fe, "lib", "analytics.ts"), encoding="utf-8").read()
    ident = lib[lib.index("export function identify"):]
    ident = ident[:ident.index("\n}\n")]
    check("identify takes the analytics id and sets no person properties",
          "p.identify(analyticsId)" in ident and "email" not in ident and "name" not in ident, ident)
    check("an address is refused", "!id.includes('@')" in lib and "if (!isAnalyticsId(analyticsId)) return" in ident)
    app = open(os.path.join(fe, "App.tsx"), encoding="utf-8").read()
    check("App identifies with /api/me/analytics-id", "'/api/me/analytics-id'" in app
          and "identify(r?.analytics_id)" in app)
    check("App passes no email or name to identify",
          not re.search(r"identify\([^)]*(email|name)", app))
    wl = open(os.path.join(fe, "pages", "Waitlist.tsx"), encoding="utf-8").read()
    check("Waitlist identifies with the server's analytics id", "identify(answer?.analytics_id)" in wl
          and "identify(verified)" not in wl)
    hits = []
    for dirpath, _, files in os.walk(fe):
        for f in files:
            if f.endswith((".ts", ".tsx")):
                s = open(os.path.join(dirpath, f), encoding="utf-8").read()
                for m in re.finditer(r"\b(identify|track|capture|register|people\.set|setPersonProperties)\(([^)]*)\)", s):
                    if re.search(r"\b(email|user\.name|\$email|\$name)\b", m.group(2)):
                        hits.append(f"{f}: {m.group(0)[:80]}")
    check("no identify, track or person call in the web app passes an email or a name", not hits, "; ".join(hits))


def test_the_endpoint_answers_with_the_id():
    from backend.routers import features
    from backend.services import analytics as a
    src = open(os.path.join(ROOT, "backend", "routers", "features.py")).read()
    check("GET /api/me/analytics-id behind require_auth",
          '@router.get("/analytics-id")' in src and "Depends(require_auth)" in src.split('"/analytics-id"')[1][:200])
    import asyncio
    from backend.auth.dependencies import User
    a._ids[7] = USERS[7]["analytics_id"]
    try:
        got = asyncio.run(features.my_analytics_id(User(EMAIL, NAME, "", 7)))
    finally:
        a._ids.pop(7, None)
    check("the caller's own id, nothing else", got == {"analytics_id": USERS[7]["analytics_id"]}, str(got))
    check("flags are asked by user id", "feature_enabled, user.user_id, key" in src)


def test_deletion_and_export_carry_the_id():
    from backend.services import account_data as A
    src = open(os.path.join(ROOT, "backend", "services", "account_data.py")).read()
    check("the export describes the id on the account row", "random id our product" in A.DICTIONARY["users"])
    check("the deletion keeps the ids before the rows go",
          '"analytics_ids": analytics_ids(conn, person)' in src)
    check("and deletes the PostHog person by them",
          'list(context.get("analytics_ids") or [])' in src)


# ─── Flags only an operator can have (security review) ────────────────


def test_operator_only_flags_are_decided_on_the_server():
    from backend.services import analytics as a
    check("Operator-Personal-Modules is operator-only", a.MIKE_ONLY in a.OPERATOR_ONLY_FLAGS)
    saved = a._remote_flag
    asked = []

    def answer(value):
        def remote(did, key, op):
            asked.append((did, key, op))
            if isinstance(value, Exception):
                raise value
            return value
        return remote
    try:
        with posthog_on(), database(FakeConn()):
            for value in (True, False, None, RuntimeError("down")):
                a._flag_cache.clear()
                a._remote_flag = answer(value)
                check(f"a non-operator with PostHog answering {value!r} gets false",
                      a.feature_enabled(8, a.MIKE_ONLY, is_operator=False) is False)
            check("…and PostHog isn't even asked for them", asked == [], str(asked))
            for value, want in ((True, True), (None, True), (RuntimeError("down"), True), (False, False)):
                a._flag_cache.clear()
                a._remote_flag = answer(value)
                check(f"an operator with PostHog answering {value!r} gets {want}",
                      a.feature_enabled(7, a.MIKE_ONLY, is_operator=True) is want)
        os.environ.pop("POSTHOG_ENABLED", None)
        check("PostHog off: a non-operator still gets false",
              a.feature_enabled(8, a.MIKE_ONLY, is_operator=False) is False)
    finally:
        a._remote_flag = saved
        a._flag_cache.clear()
    # Every server gate goes through feature_enabled with a flag the server
    # owns, and is_operator comes from auth config, never the request.
    gates = []
    allowed_flags = ("MIKE_ONLY", "_MIKE_ONLY", "ORDER_GENOME", "key")
    for path, src in _sources():
        if "_remote_flag" in src and path != "backend/services/analytics.py":
            gates.append(f"{path} asks PostHog directly")
        if "/flags/" in src and path != "backend/services/analytics.py":
            gates.append(f"{path} posts to PostHog's flags endpoint")
        for args in list(_calls(src, "require_feature")) + list(_calls(src, "feature_enabled")):
            parts = [x.strip() for x in args.split(",")]
            if parts[0] in ("key: str", "user_id"):
                continue          # the definitions
            flag = parts[0] if "require_feature" in src and len(parts) == 1 else (parts[1] if len(parts) > 1 else "")
            if flag not in allowed_flags:
                gates.append(f"{path}: an unrecognized flag: {args}")
            if "is_operator=" in args and "auth_config.is_operator(" not in args:
                gates.append(f"{path}: is_operator not from auth config: {args}")
    check("every server gate uses a server-owned flag with auth-config operator check", not gates, "; ".join(gates))


# ─── A browser identified before HUD-125 (privacy review) ─────────────

ESBUILD = os.path.join(ROOT, "frontend", "node_modules", ".bin", "esbuild")

FAKE_POSTHOG = """
const calls = [];
let id = 'Pat.Person@Example.com';   // what a browser signed in before HUD-125 holds
let config = null;
export default {
  init(key, c) { config = c; calls.push(['init']); },
  get_distinct_id() { return id; },
  reset() { calls.push(['reset', id]); id = 'anon-' + calls.length; },
  identify(x) { calls.push(['identify', x, id]); id = x; },
  capture(event) { calls.push(['capture', event, id]); },
  __calls: calls, __setId(x) { id = x; }, __config() { return config; },
};
"""

HARNESS = """
globalThis.window = { location: { origin: 'https://example.com', pathname: '/' }, requestIdleCallback: (cb) => cb() };
const fake = (await import(%(fake)s)).default;
const M = await import(%(mod)s);
M.track('early_event');                       // before /api/me/analytics-id answers
await new Promise(r => setTimeout(r, 50));
const afterLoad = fake.__calls.slice();
fake.__setId('pat.person@example.com');        // as if PostHog restored it again
M.identify('0b8f8a52-6f43-4c1e-9d6e-2a7c51d3e4f0');
M.identify('someone@example.com');
const s = fake.__config().before_send;
const ev = (props) => ({ event: 'x', properties: props });
console.log(JSON.stringify({
  afterLoad, calls: fake.__calls, sameScrub: s === M.scrub,
  dropEmailId: s(ev({ distinct_id: 'pat@example.com' })),
  dropEmailAnon: s(ev({ distinct_id: '0b8f8a52', $anon_distinct_id: 'pat@example.com' })),
  dropEmailUser: s(ev({ distinct_id: '0b8f8a52', $user_id: 'pat@example.com' })),
  keep: s(ev({ distinct_id: '0b8f8a52-6f43-4c1e-9d6e-2a7c51d3e4f0', $current_url: 'https://example.com/wiki/Pat' })),
}));
"""


def test_a_browser_identified_by_email_starts_over():
    import subprocess
    import tempfile
    if not os.path.exists(ESBUILD):
        check("needs frontend/node_modules (npm ci)", False)
        return
    with tempfile.TemporaryDirectory() as d:
        fake = os.path.join(d, "posthog-fake.mjs")
        with open(fake, "w") as fh:
            fh.write(FAKE_POSTHOG)
        mod = os.path.join(d, "a.mjs")
        r = subprocess.run([ESBUILD, os.path.join(ROOT, "frontend", "src", "lib", "analytics.ts"), "--bundle",
                            "--format=esm", "--platform=neutral", "--external:" + fake,
                            "--alias:posthog-js=" + fake, "--log-level=error", "--main-fields=module,main",
                            "--define:import.meta.env.VITE_POSTHOG_KEY=\"phc_test_placeholder_token\"", f"--outfile={mod}"],
                           capture_output=True, text=True)
        if r.returncode != 0:
            check("analytics.ts bundles", False, r.stderr[-600:])
            return
        h = os.path.join(d, "h.mjs")
        with open(h, "w") as fh:
            fh.write(HARNESS % {"fake": json.dumps(fake), "mod": json.dumps(mod)})
        out = subprocess.run(["node", h], capture_output=True, text=True, timeout=60)
        if out.returncode != 0:
            check("the harness runs under node", False, out.stderr[-800:])
            return
        got = json.loads(out.stdout.strip().splitlines()[-1])
    load = got["afterLoad"]
    kinds = [c[0] for c in load]
    check("an address-keyed browser is reset as PostHog loads, before anything queued goes out",
          kinds[:3] == ["init", "reset", "capture"], str(load))
    early = [c for c in load if c[0] == "capture"]
    check("the early event goes out under a fresh anonymous id, not the address",
          early and "@" not in early[0][2], str(early))
    ident = [c for c in got["calls"] if c[0] == "identify"]
    i = got["calls"].index(ident[0]) if ident else -1
    check("identify resets an address-keyed browser first, so the address is never aliased",
          i > 0 and got["calls"][i - 1][0] == "reset" and "@" not in ident[0][2], str(got["calls"]))
    check("identify sends the analytics id", ident and ident[0][1] == "0b8f8a52-6f43-4c1e-9d6e-2a7c51d3e4f0")
    check("an address is never identified", len(ident) == 1, str(ident))
    check("before_send is scrub", got["sameScrub"])
    check("an event whose distinct id is an address is dropped", got["dropEmailId"] is None)
    check("…or whose anonymous id is", got["dropEmailAnon"] is None)
    check("…or whose user id is", got["dropEmailUser"] is None)
    check("an ordinary event goes, its URL still reduced",
          got["keep"] and got["keep"]["properties"]["$current_url"] == "https://example.com/wiki/:page",
          str(got["keep"]))


def _run():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            try:
                fn()
            except Exception as e:
                import traceback
                traceback.print_exc()
                failures.append(name)
                print(f"  FAIL {name}: {type(e).__name__}: {e}")
    print()
    if failures:
        print(f"\033[31m{len(failures)} failed\033[0m: {', '.join(failures)}")
        sys.exit(1)
    print("\033[32mall passed\033[0m")


if __name__ == "__main__":
    _run()
