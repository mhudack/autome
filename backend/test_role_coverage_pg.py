#!/usr/bin/env python3
"""Every route, under the role it will use, against what the owner answers (HUD-438).

test_two_user_isolation_pg.py proves one person can't reach another as the
owner. test_hh_auth_real_queries_pg.py runs the sign-in flows under the roles.
This covers the rest: every operator route, every agent route and every
person's GET, called twice over the same data,

  owner   as production connects today (shadow mode);
  roles   each connection taken for the principal the code bound, as
          HUD-438 (c) will: bound and strict.

A route passes if the roles answer what the owner answers, with no query
refused and no statement missing a principal. Zero rows where the owner found
some shows up as a different body, which an error count alone would miss. So a
query that needs a reason, a grant or a person, and doesn't have one, fails by
route. What can't pass yet is in KNOWN_ROLE_GAPS, which can only shrink.

`ROLE_COVERAGE_TEST_DATABASE_URL` names a superuser login on a local throwaway
cluster (scripts/pg-suite.sh). Unset under ./scripts/test.sh
(FULLDNA_TEST_SUITE=1) it reports and exits 0; unset anywhere else it fails.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import os
import re
import secrets
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "mcp_server"))

URL = os.environ.get("ROLE_COVERAGE_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs ROLE_COVERAGE_TEST_DATABASE_URL; run scripts/pg-suite.sh")
        sys.exit(0)
    print("FAIL: ROLE_COVERAGE_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres.")
    sys.exit(1)

os.environ["ISOLATION_TEST_DATABASE_URL"] = URL
os.environ.setdefault("EMAIL_KICK", "0")
import importlib.util  # noqa: E402

_spec = importlib.util.spec_from_file_location("iso", ROOT / "backend" / "test_two_user_isolation_pg.py")
iso = importlib.util.module_from_spec(_spec)
sys.modules["iso"] = iso
_spec.loader.exec_module(iso)

import psycopg2  # noqa: E402
import psycopg2.pool  # noqa: E402

RUNTIME_PW = "hh-role-coverage"
failures: list[str] = []

# Bodies that differ between two calls whatever the role: a clock, a random id,
# a job that started on the first call. Status is still compared.
VOLATILE_BODY = {
    ("GET", "/api/operator/health"),
    ("POST", "/api/assistant/login/start"),
    ("GET", "/health"),
}

# Calls that can't be compared at all: the sweep refuses a subprocess, so the
# answer depends only on which call arrived first.
_THREAD = "starts a background thread with no person, whose failure races the response: HUD-438 (b), threads onto spawn"
NOT_COMPARABLE = {
    ("POST", "/api/insights/life/regenerate"): "starts a subprocess, which the pass refuses",
    ("POST", "/api/admin/costs/snapshot"): _THREAD,
    ("POST", "/api/dna/insights/regenerate"): _THREAD,
    ("POST", "/api/genome/absolute-risk/run"): _THREAD,
    ("GET", "/api/agy/login/status"): "inspects server agy CLI/config on disk, no database",
    ("POST", "/api/agy/login/start"): "starts an agy PTY subprocess on the server, no database",
    ("POST", "/api/agy/login/complete"): "completes an agy PTY OAuth session on the server, no database",
    ("POST", "/api/agy/login/api-key"): "writes operator Gemini API key under AGY_HOME, no database",
    ("DELETE", "/api/agy/login"): "modifies operator AGY_HOME config on disk, no database",
    ("POST", "/api/agy/login/test"): "spawns an agy CLI verification subprocess, no database",
}

# (method, path) -> why it can't match yet. Shrink-only: an entry that now
# passes fails the run, so it comes off.
KNOWN_ROLE_GAPS: dict[tuple[str, str], str] = {}

# Person writes the sweep leaves to their own tests: it would remove the person
# every later call needs.
PERSON_WRITE_SKIP = {"/api/account/delete"}

# Queries the generic filler can't invent.
EXTRA_QUERY = {("GET", "/api/operator/support"): {"status": "open"}}

# Operator and agent calls that end in a 500 for a reason that isn't the roles.
# Each names why. Person GETs are held to matching answers only: their seed is
# marker text in every column, which plenty of JSON and date parsers refuse,
# so a 500 from both says nothing about a role (see sweep(strict_5xx=)).
# An unhandled exception of one of these types is a bug in the code whatever
# the data, so it fails however many sides it happened on (the allowance below
# once hid a NameError on the insights glossary).
CODE_BUGS = {"NameError", "ImportError", "ModuleNotFoundError", "AttributeError"}

_NEEDS_THE_SERVER = "needs the server's filesystem or a running assistant session, neither here"
BOTH_FAIL: dict[tuple[str, str], str] = {
    ("PATCH", "/api/cron-jobs/{job_id}"): _NEEDS_THE_SERVER,
    ("POST", "/api/assistant/ask"): _NEEDS_THE_SERVER,
    ("POST", "/api/cron-jobs/{job_id}/run"): _NEEDS_THE_SERVER,
}

# Where the owner must find something, or the comparison proves nothing: empty
# equals empty. {route: top-level key that must hold rows, or None for the body}.
REQUIRED_DATA = {
    ("GET", "/api/admin/waitlist"): "rows",
    ("GET", "/api/admin/access"): "rows",
    ("GET", "/api/admin/invites"): "rows",
    ("GET", "/api/biomarkers/review-queue"): "pending",
    ("GET", "/api/operator/support"): "requests",
}

_STAMP = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(\.\d+)?(\+\d{2}:\d{2}|Z)?")
_RUN = re.compile(r'"run_id":"[^"]+"')


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:900]}"))
    if not cond:
        failures.append(name)


def _normal(body: str) -> str:
    return _RUN.sub('"run_id":"x"', _STAMP.sub("T", body))


class RoutingPool:
    def __init__(self, host, port, db):
        from backend.services.db_context import HHConnection
        self.pools = {r: psycopg2.pool.ThreadedConnectionPool(
            1, 25, f"postgresql://{r}:{RUNTIME_PW}@{host}:{port}/{db}", connection_factory=HHConnection)
            for r in ("hh_app", "hh_auth", "hh_ops")}
        self.taken: dict[int, str] = {}

    def getconn(self, key=None):
        from backend.services import db_context as C
        p = C.current()
        role = "hh_app" if isinstance(p, C.Person) else "hh_ops" if isinstance(p, C.CrossUser) else "hh_auth"
        c = self.pools[role].getconn()
        self.taken[id(c)] = role
        return c

    def putconn(self, conn, key=None, close=False):
        self.pools[self.taken.pop(id(conn))].putconn(conn, close=close)

    def closeall(self):
        for p in self.pools.values():
            p.closeall()


class OwnerPool:
    def __init__(self, url):
        from backend.services.db_context import HHConnection
        self.pool = psycopg2.pool.ThreadedConnectionPool(1, 25, url, connection_factory=HHConnection)

    def getconn(self, key=None):
        return self.pool.getconn()

    def putconn(self, conn, key=None, close=False):
        self.pool.putconn(conn, close=close)

    def closeall(self):
        self.pool.closeall()


class Harness:
    def __init__(self):
        logging.disable(logging.CRITICAL)
        iso._refuse_unless_throwaway()
        iso._drop()
        c = iso._admin().cursor()
        for r in ("hh_app", "hh_auth", "hh_ops"):
            c.execute(f"DROP ROLE IF EXISTS {r}")
        iso._reset()
        iso._bootstrap()
        from backend import database as DB
        from backend.services import db_context as C
        import dna_server as D
        self.DB, self.C = DB, C
        conn = iso._admin(iso.TEST_URL)
        self.schema = iso.Schema(conn.cursor())
        conn.close()
        self.seeder = iso.Seeder(self.schema)
        self.seeder.run()
        D.DATABASE_URL = iso.APP_URL
        D.prepare_sql_readers()
        cur = iso._admin(iso.TEST_URL).cursor()
        for r in ("hh_app", "hh_auth", "hh_ops"):
            cur.execute(f"ALTER ROLE {r} LOGIN PASSWORD %s", (RUNTIME_PW,))
        self.owner_cur = cur
        dsn = iso._dsn
        self.routed = RoutingPool(dsn.get("host"), dsn.get("port"), iso.TEST_DB)
        self.owner = OwnerPool(iso.APP_URL)
        self.errors: dict = {}
        self.raised: set = set()
        self.current = [""]
        self._record_errors()
        self._seed_operator_domains()
        self._install_auth()

    def _record_errors(self):
        DB = self.DB
        real = DB.ConnectionWrapper.execute

        def execute(wrapper, q, params=None):
            try:
                return real(wrapper, q, params)
            except Exception as e:  # noqa: BLE001
                key = f"{type(e).__name__}: {str(e).splitlines()[0][:110]} | {' '.join(str(q).split())[:110]}"
                self.errors[key] = self.errors.get(key, 0) + 1
                raise
        DB.ConnectionWrapper.execute = execute

    def _seed_operator_domains(self):
        s = self.seeder
        for t in ("access_grants", "invite_codes", "biomarker_review_queue", "oura_webhook_subscriptions"):
            s.seed(t, "B")
        cur = self.owner_cur
        cur.execute("INSERT INTO waitlist (email, tracks) VALUES ('coverage-waitlist@test.example', '[]') RETURNING id")
        s.rows[("B", "waitlist")] = {"id": cur.fetchone()[0], "email": "coverage-waitlist@test.example"}
        # A carried ClinVar hit for A, so the genome matviews hold real rows.
        cur.execute("INSERT INTO clinvar_annotations (rsid, chrom, pos, ref, alt, clinical_significance, review_stars, gene_symbol) "
                    "VALUES ('rscov1', 'chr1', 123456, 'A', 'G', 'Pathogenic', 2, 'GENE')")
        cur.execute("INSERT INTO variants (user_id, rsid, chrom, pos, ref, alt, genotype, zygosity) "
                    "VALUES (%s, 'rscov1', 'chr1', 123456, 'A', 'G', 'A/G', 'heterozygous')", (iso.IDS["A"],))
        for mv in ("variant_density_1mb", "user_clinvar_variants"):
            cur.execute(f"REFRESH MATERIALIZED VIEW public.{mv}")
        self.seeded_clinvar = True
        cur.execute("UPDATE access_grants SET revoked_at = NULL")
        cur.execute("UPDATE invite_codes SET revoked_at = NULL")
        cur.execute("UPDATE biomarker_review_queue SET status = 'pending'")
        a, b = iso.IDS["A"], iso.IDS["B"]
        # A real list, not the marker text: zone2 walks it as a list of dicts.
        cur.execute("UPDATE user_profile SET hr_zones = '[]'")
        cur.execute("INSERT INTO user_preferences (user_id, key, value) VALUES (%s, 'digest.enabled', 'false') "
                    "ON CONFLICT DO NOTHING", (b,))
        cur.execute("INSERT INTO user_preferences (user_id, key, value) VALUES (%s, 'gratitude.enabled', 'true'), "
                    "(%s, 'gratitude.time', '\"21:00\"') ON CONFLICT DO NOTHING", (a, a))
        for t in ("oauth_tokens", "genome_connections"):
            s.seed(t, "B")
        cur.execute("UPDATE oauth_tokens SET service = 'oura', refresh_token = 'r'")
        cur.execute("UPDATE genome_connections SET environment = 'staging', status = 'active', "
                    "stage = 'waiting', imported_at = NULL")
        cur.execute("INSERT INTO support_requests (user_id, kind, entry, status) VALUES (%s, 'question', 'menu', 'open')", (b,))

    def _install_auth(self):
        from backend.main import app
        from backend.auth import dependencies as dep
        C = self.C
        self.app = app
        self.who = ["A"]
        self.kind = ["person"]

        async def user():
            w = self.who[0]
            C._bind_principal(iso.IDS[w], self.kind[0])
            return dep.User(email=iso.EMAIL[w], name=w, picture="", user_id=iso.IDS[w])

        for d in (dep.require_auth, dep.get_current_user, dep.get_mcp_user, dep.get_optional_user,
                  dep.require_operator, dep.require_operator_hidden, dep.require_operator_personal_modules):
            app.dependency_overrides[d] = user

    def use(self, roles: bool):
        if roles:
            self.DB._pool = self.routed
            self.C.configure(mode="bound", strict=True)
        else:
            self.DB._pool = self.owner
            self.C.configure(mode="shadow", strict=False)

    def call(self, client, method, path, kw):
        """(status, body, query errors). An exception the app didn't handle
        reads as the 500 a client would get; its type is kept in self.raised."""
        self.errors.clear()
        try:
            r = client.request(method, path, **kw)
            return r.status_code, r.text, dict(self.errors)
        except Exception as e:  # noqa: BLE001
            self.raised.add(type(e).__name__)
            return 500, "Internal Server Error", dict(self.errors)


def _dep_names(dependant) -> set:
    """Every dependency a route uses, however deep."""
    out = set()
    for d in dependant.dependencies:
        out.add(getattr(d.call, "__name__", ""))
        out |= _dep_names(d)
    return out


def routes_with(dep_names):
    from backend.test_route_auth import all_api_routes
    return [r for r in all_api_routes() if _dep_names(r.dependant) & dep_names]


def _write_answer(status, text):
    """What two writes can be compared on, given the second one finds what the
    first one left: the top-level keys and any true/false in them."""
    try:
        j = json.loads(text)
    except ValueError:
        return status, None
    if not isinstance(j, dict):
        return status, type(j).__name__
    return status, sorted(j), {k: v for k, v in sorted(j.items()) if isinstance(v, bool)}


def sweep(h, routes, *, victim, who="A", kind="person", label="", strict_5xx=True):
    """Each route as owner and as the roles. Returns {(method, path): why}."""
    from fastapi.testclient import TestClient
    cands = iso.Candidates(h.seeder.rows, victim)
    client = TestClient(h.app, base_url="https://example.com", raise_server_exceptions=True)
    h.who[0], h.kind[0] = who, kind
    bad, called, slow = {}, 0, []
    both_5xx: list = []
    # Reads first, so a write can't empty what a read is here to compare.
    for route in sorted(routes, key=lambda r: ("GET" not in r.methods, r.path)):
        for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
            if (method, route.path) in iso.HTTP_EXEMPT or (method, route.path) in NOT_COMPARABLE:
                continue
            plist, filled = [], True
            for p in iso._PARAM.findall(route.path):
                c = cands.for_route(route.path, p)
                if not c:
                    filled = False
                    break
                plist.append((p, c))
            if not filled:
                bad[(method, route.path)] = "nothing to fill a path parameter"
                continue
            combo = iso._combos(plist)[0]
            path = route.path
            for k, v in combo.items():
                path = re.sub(r"\{" + re.escape(k) + r"(?::[^}]*)?\}", str(v), path)
            query, body, multipart = iso.request_extras(route, method, route.path, cands, 0)
            query = {**(query or {}), **EXTRA_QUERY.get((method, route.path), {})}
            kw = {"headers": {"Origin": "https://example.com"}}
            if query:
                kw["params"] = query
            if method not in ("GET", "DELETE") and not multipart:
                kw["json"] = body if body is not None else {}
            started = time.monotonic()
            called += 1
            h.raised.clear()
            if method == "GET":
                h.use(False)
                s1, b1, e1 = h.call(client, method, path, kw)
                h.use(True)
                s2, b2, e2 = h.call(client, method, path, kw)
                same = s1 == s2 and ((method, route.path) in VOLATILE_BODY or _normal(b1) == _normal(b2))
            else:                  # a write changes what the next one finds: the roles go first
                h.use(True)
                s2, b2, e2 = h.call(client, method, path, kw)
                h.use(False)
                s1, b1, e1 = h.call(client, method, path, kw)
                same = ((method, route.path) in VOLATILE_BODY or _write_answer(s1, b1) == _write_answer(s2, b2)
                        # The roles went first: the row it took or made is why the owner's answer is this.
                        or (200 <= s2 < 300 and s1 in (404, 409, 410)))
            took = time.monotonic() - started
            if took > 5:
                slow.append((round(took), method, route.path))
            only_roles = [k for k in e2 if k not in e1]
            broken = s1 >= 500 or s2 >= 500 or s1 == -1 or s2 == -1   # two 500s are not an agreement
            code_bug = sorted(h.raised & CODE_BUGS)     # no seed or missing table explains these
            if broken and same and not only_roles and not strict_5xx and not code_bug:
                both_5xx.append((method, route.path, sorted(h.raised)))
                continue
            if only_roles or not same or code_bug or (broken and (method, route.path) not in BOTH_FAIL):
                bad[(method, route.path)] = (s1, s2, only_roles[:2], None if same else (b1[:90], b2[:90]), code_bug)
    print(f"    {label}: {called} calls; slowest {sorted(slow, reverse=True)[:5]}")
    if both_5xx:
        print(f"    {label}: {len(both_5xx)} GETs answered 5xx both ways (marker text in the seed): {[(p, r) for _m, p, r in both_5xx][:40]}")
    return bad


class _EmptyQueue:
    def __init__(self):
        self.batches = [[{"id": "m1", "lease_id": "l1", "body": "{}"}], []]

    def pull(self, n, t):
        return self.batches.pop(0) if self.batches else []

    def ack(self, leases):
        pass


def sweeps_run_clean(h):
    """The passes run with their outbound calls stubbed; everything stubbed is
    put back, or the person GETs after this compare the stubs."""
    undo: list = []

    def stub(obj, name, value):
        undo.append((obj, name, getattr(obj, name)))
        setattr(obj, name, value)
    try:
        _sweeps_run_clean(h, stub)
    finally:
        for obj, name, value in reversed(undo):
            setattr(obj, name, value)


def _person(p, uid=None) -> bool:
    """Is this principal a person (the given one)?"""
    from backend.services.db_context import Person
    return isinstance(p, Person) and (uid is None or p.user_id == uid)


def _sweeps_run_clean(h, stub):
    """Every background pass, under the roles with nobody bound: its own reasons and people, or a failure."""
    import asyncio
    from backend import main
    from backend.routers import food_import, genome_connect
    from backend.services import weekly_digest, gratitude_prompts, usage_retention, support, credential_purge
    from backend.services.mail import dispatcher, retention, events
    from backend.routers import costs
    from backend.services.dna_insights import heal_stale_runs
    from backend.services.life_insights import heal_stale_runs as heal_life
    from backend.routers import upload as UP
    from backend.services import account_data as AD
    # Account deletion's resume is HUD-438 (b)'s next slice: it runs unbound here.
    stub(AD, "resume_open_deletions", lambda *a, **k: [])
    from types import SimpleNamespace
    touched = {"oura": 0}
    principals: dict = {"oura": [], "gratitude": [], "digest": [], "upload": []}
    from backend.services import notify as NF, gratitude_prompts as GP, weekly_digest as WD
    from backend.routers import upload as UP2
    def notify_seen(kind_name):
        def fn(user_id, *a, **k):
            principals[kind_name].append(h.C._principal.get())
            return {}
        return fn
    # What the pass's notify step reaches, with its due-ness and rendering stubbed.
    stub(GP, "prompt_window", lambda *a, **k: __import__("datetime").date.today())
    stub(GP, "due", lambda *a, **k: __import__("datetime").date.today())
    stub(WD, "send_one", lambda conn, uid, today, **k: {"queued": True, "will_send": True})
    stub(UP2.dna_notify, "check", lambda uid, **k: principals["upload"].append(h.C._principal.get()))
    h.owner_cur.execute("INSERT INTO upload_jobs (id, job_type, status, user_id, filename, created_at, started_at) "
                        "VALUES ('cov-orphan', 'genome_bundle', 'processing', %s, 'x', now(), now() - interval '2 hours') ON CONFLICT DO NOTHING", (iso.IDS["A"],))
    real_notify = NF.notify
    def routed_notify(user_id, kind, **k):
        target = "digest" if kind == WD.KIND else "gratitude"
        principals[target].append(h.C._principal.get())
        return {}
    stub(NF, "notify", routed_notify)
    def run_sync(uid, *a, **k):
        touched["oura"] += 1
        principals["oura"].append(h.C._principal.get())
    from backend.routers import oura as OR
    stub(OR, "_run_sync", run_sync)
    stub(genome_connect, "_cfg_or_none", lambda: SimpleNamespace(environment="staging"))
    stub(genome_connect, "_refresh", lambda conn, cfg, row: row)
    stub(genome_connect, "_maybe_start_import", lambda row: None)
    from backend.services import analytics
    h.owner_cur.execute("UPDATE users SET analytics_id = '11111111-1111-1111-1111-111111111111' WHERE id = %s", (iso.IDS["A"],))
    sent: list = []
    stub(analytics.httpx, "post", lambda *a, **k: sent.append(k.get("json", {}).get("batch", [])))

    def resolve_one_event():
        analytics._ids.clear()
        analytics._send([{"event": "cov", "_user_id": iso.IDS["A"], "properties": {}, "timestamp": "2026-01-01T00:00:00Z"}])
        return sent[-1] if sent else None
    passes = [
        ("orphaned uploads", UP._fail_orphaned_jobs),
        ("stranded raw files", UP._delete_stranded_raw_files),
        ("weather and location", main._weather_and_location_pass),
        ("oura sync", lambda: asyncio.run(main._oura_sync_pass())),
        ("account jobs", lambda: main._account_jobs_once(True)),
        ("heal runs", lambda: main._heal_runs_pass(heal_stale_runs, heal_life)),
        ("nutrition imports", food_import.sweep_abandoned),
        ("genome connect", genome_connect.poll_all),
        ("credential purge", credential_purge.sweep),
        ("weekly digest", weekly_digest.run),
        ("gratitude", gratitude_prompts.run),
        ("mail dispatch", dispatcher.dispatch),
        ("mail events", lambda: events.pull_once(_EmptyQueue())),
        ("mail retention", retention.run_sweep),
        ("cost retention", usage_retention.run_sweep),
        ("support prune", support.prune_sweep),
        ("cost snapshot", lambda: (costs._run_snapshot(), costs._snapshot_state.get("result"))[1]),
        ("analytics resolve", resolve_one_event),
    ]
    # What a pass found has to be pinned, or a policy that hides every row looks
    # like a clean run. Role-first, so claim-based work is there to be claimed.
    proof = {
        "genome connect": lambda r: r >= 1,
        "weekly digest": lambda r: r["people"] >= 1 and principals["digest"] and all(_person(p) for p in principals["digest"]),
        "gratitude": lambda r: r["enabled"] >= 1 and principals["gratitude"] and all(_person(p) for p in principals["gratitude"]),
        "oura sync": lambda r: touched["oura"] and all(_person(p) for p in principals["oura"]),
        "orphaned uploads": lambda r: any(_person(p, iso.IDS["A"]) for p in principals["upload"]),
        "analytics resolve": lambda r: bool(r) and r[0].get("distinct_id") == "11111111-1111-1111-1111-111111111111",
        "cost snapshot": lambda r: bool(r) and r.get("people", 0) >= 1 and not r.get("tables_failed") and not costs._snapshot_state.get("error"),
    }
    # candidates() is a LEFT JOIN on the opt-out, so a policy that hides it
    # returns more people, not fewer. The owner's list is the answer.
    def digest_people():
        with h.C.cross_user("sweep.digest"), h.DB.get_db_context() as conn:
            return weekly_digest.candidates(conn)
    h.use(False)
    own = digest_people()
    h.use(True)
    roles = digest_people()
    check("sweep.digest: someone who opted out stays out under the roles", own == roles and iso.IDS["B"] not in roles, (own, roles))
    for name, fn in passes:
        h.use(True)
        h.errors.clear()
        err, result = None, None
        try:
            result = fn()
        except Exception as e:  # noqa: BLE001
            err = f"{type(e).__name__}: {str(e)[:200]}"
        bad = dict(h.errors)
        check(f"sweep: {name} runs under the roles", not bad and err is None, (err, list(bad)[:4]))
        if name in proof:
            check(f"sweep: {name} found its seeded row under the roles", err is None and bool(proof[name](result)), result)
        h.use(False)
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            print(f"    owner: {name}: {type(e).__name__}: {str(e)[:120]}")


def _has_rows(body: str) -> bool:
    """Any non-empty list somewhere in a JSON body."""
    def walk(x):
        if isinstance(x, list):
            return bool(x) or any(walk(i) for i in x)
        if isinstance(x, dict):
            return any(walk(v) for v in x.values())
        return False
    try:
        return walk(json.loads(body))
    except ValueError:
        return False


def person_routes_answer(h):
    """Reads that must be 200 for a person under both, whatever else 5xxes."""
    from fastapi.testclient import TestClient
    client = TestClient(h.app, base_url="https://example.com", raise_server_exceptions=False)
    h.who[0], h.kind[0] = "A", "person"
    # V1: real matview rows, so a read routed past them can't pass as empty = empty.
    must_have = {"/api/genome/density": h.seeded_clinvar, "/api/genome/highlights": h.seeded_clinvar}
    for path, _ in must_have.items():
        h.use(False)
        s1, b1, _e = h.call(client, "GET", path, {})
        h.use(True)
        s2, b2, e2 = h.call(client, "GET", path, {})
        check(f"V1: {path} finds real matview rows as the owner", s1 == 200 and _has_rows(b1), (s1, b1[:160]))
        check(f"V1: {path} answers the same rows under the roles", s1 == s2 and _normal(b1) == _normal(b2) and not e2, (s2, b2[:160], list(e2)[:2]))
    for path in ("/api/dna/insights/glossary", "/api/genome/connect"):
        h.use(False)
        s1, b1, _ = h.call(client, "GET", path, {})
        h.use(True)
        s2, b2, e2 = h.call(client, "GET", path, {})
        check(f"{path} answers 200 as the owner and under the roles", s1 == s2 == 200 and _normal(b1) == _normal(b2) and not e2,
              (s1, s2, b1[:120], list(e2)[:2]))


def account_deletion_under_roles(h):
    """The real engine, on a seeded person with rows everywhere: their rows go,
    everyone else's stay, and nothing is refused."""
    from backend.services import account_data as AD
    a, b = iso.IDS["A"], iso.IDS["B"]
    cur = h.owner_cur
    cur.execute("SELECT c.table_name FROM information_schema.columns c JOIN information_schema.tables t "
                "ON t.table_name = c.table_name AND t.table_schema = c.table_schema "
                "WHERE c.table_schema = 'public' AND c.column_name = 'user_id' AND t.table_type = 'BASE TABLE'")
    tables = sorted(r[0] for r in cur.fetchall())

    def counts(uid):
        out = {}
        for t in tables:
            cur.execute(f'SELECT count(*) FROM public."{t}" WHERE user_id = %s', (uid,))
            out[t] = cur.fetchone()[0]
        return out
    before = counts(b)
    # Shared folder and shared wiki image: another person holds an address
    # and the filename, so deletion must leave both.
    root = Path(tempfile.mkdtemp())
    images = root / "wiki"
    images.mkdir()
    shared_address = iso.EMAIL["A"].strip().lower()
    solo_address = "cov-solo@test.example"
    folder_shared = root / AD.user_hash(shared_address)
    folder_solo = root / AD.user_hash(solo_address)
    for f in (folder_shared, folder_solo):
        f.mkdir()
        (f / "x.txt").write_text("x")
    (images / "shared.png").write_text("x")
    (images / "solo.png").write_text("x")
    cur.execute("INSERT INTO user_identities (user_id, email) VALUES (%s, %s), (%s, %s)", (b, shared_address, a, solo_address))
    cur.execute("INSERT INTO wiki_images (user_id, filename) VALUES (%s, 'shared.png'), (%s, 'shared.png'), (%s, 'solo.png')", (a, b, a))
    guarded = (AD.upload_root, AD.wiki_images_dir)
    AD.upload_root, AD.wiki_images_dir = (lambda: root), (lambda: images)
    before = counts(b)
    # What an export and a deletion may reach, row by row, seeded for both.
    seed_rows = [
        ("waitlist", "email, tracks", "%s, '[]'", lambda u: (iso.EMAIL[u],)),
        ("access_grants", "email, granted_by, source", "%s, 'x', 'admin'", lambda u: (iso.EMAIL[u],)),
        ("email_suppressions", "address, reason, source", "%s, 'bounce', 'test'", lambda u: (iso.EMAIL[u].lower(),)),
    ]
    for table, cols, vals, args in seed_rows:
        for who in ("A", "B"):
            cur.execute(f"INSERT INTO {table} ({cols}) VALUES ({vals}) ON CONFLICT DO NOTHING", args(who))
    for who in ("A", "B"):
        uid = iso.IDS[who]
        cur.execute("INSERT INTO task_projects (name, owner_id) VALUES (%s, %s) RETURNING id", (f"proj-{who}", uid))
        project = cur.fetchone()[0]
        cur.execute("INSERT INTO tasks (title, creator_id, project_id) VALUES (%s, %s, %s)", (f"task-{who}", uid, project))
    # Rows of B's that only point at A: deletion clears the pointer and keeps
    # the row. Each is an UPDATE whose new row no longer names A, which
    # Postgres also checks against the SELECT policies (QA, finish-b-rest).
    cur.execute("INSERT INTO tasks (title, creator_id, project_id, assignee_id) "
                "SELECT 'assigned-B', %s, p.id, %s FROM task_projects p WHERE p.name = 'proj-B' RETURNING id", (b, a))
    pointed_task = cur.fetchone()[0]
    cur.execute("UPDATE access_grants SET inviter_user_id = %s WHERE lower(email) = %s RETURNING id",
                (a, iso.EMAIL["B"].lower()))
    pointed_grant = cur.fetchone()[0]
    pointed_code = "COV" + secrets.token_hex(4).upper()
    cur.execute("INSERT INTO invite_codes (code, inviter_user_id, reason, expires_at, redeemed_at, redeemed_email) "
                "VALUES (%s, %s, 'activation', now() + interval '10 days', now(), %s)", (pointed_code, b, iso.EMAIL["A"]))
    pointed = (("tasks", "id", pointed_task, "assignee_id"), ("access_grants", "id", pointed_grant, "inviter_user_id"),
               ("invite_codes", "code", pointed_code, "redeemed_email"))

    def snapshot(table, key, value):
        cur.execute(f"SELECT to_jsonb(t) FROM public.{table} t WHERE {key} = %s", (value,))
        row = cur.fetchone()
        return row[0] if row else None
    pointed_before = {p: snapshot(*p[:3]) for p in pointed}
    # The export first: the same person, as themselves.
    h.use(True)
    h.errors.clear()
    cur.execute("DELETE FROM account_deletions WHERE user_id = %s", (a,))      # the generic seed's row reads as open
    # Through the route, so the thread it starts is the one under test (T4:
    # started without its person, every statement in it is refused).
    from fastapi.testclient import TestClient
    from backend.auth import dependencies as dep
    from backend.routers import account as R
    threads = []
    real_bg = AD.in_background

    def in_background(*args, **kw):
        t = real_bg(*args, **kw)
        threads.append(t)
        return t
    AD.in_background = in_background
    h.app.dependency_overrides[R.require_account_owner] = h.app.dependency_overrides[dep.require_auth]
    h.who[0], h.kind[0] = "A", "person"
    try:
        client = TestClient(h.app, base_url="https://example.com", raise_server_exceptions=False)
        r = client.post("/api/account/export")
        export_id = (r.json() or {}).get("id") if r.status_code == 202 else None
        for t in threads:
            t.join(300)
    finally:
        AD.in_background = real_bg
        h.app.dependency_overrides.pop(R.require_account_owner, None)
    cur.execute("SELECT status, path FROM account_exports WHERE id = %s", (export_id,))
    status, path = cur.fetchone() or (None, None)
    check("T4: an export started by its route runs as the person with nothing refused",
          r.status_code == 202 and threads and status == "ready" and path and not h.errors,
          (r.status_code, len(threads), status, list(h.errors)[:6]))
    if not path:    # T4 has failed; nothing below can be checked without the archive
        AD.upload_root, AD.wiki_images_dir = guarded
        return
    with zipfile.ZipFile(path) as z:
        def exported(name):
            with z.open(f"tables/{name}.csv") as f:
                return list(csv.DictReader(io.TextIOWrapper(f, encoding="utf-8")))
        for table, column in (("waitlist", "email"), ("access_grants", "email"), ("email_suppressions", "address")):
            rows = exported(table)
            values = {r[column].strip().lower() for r in rows}
            check(f"E1: {table} in the export is that person's alone", values == {iso.EMAIL["A"].lower()}, values)
        for table, column, marker in (("task_projects", "name", "proj-"), ("tasks", "title", "task-")):
            rows = [r[column] for r in exported(table) if r[column].startswith(marker)]
            check(f"E2: {table} in the export is that person's, value for value", rows == [f"{marker}A"], rows)
        # E5: an undo log comes through account.export on its own connection,
        # for this person: theirs, all of it, and nobody else's.
        cur.execute("SELECT id FROM public.dedupe_log_m213 WHERE user_id = %s ORDER BY id", (a,))
        theirs = [str(r[0]) for r in cur.fetchall()]
        rows = exported("dedupe_log_m213")
        check("E5: the undo log in the export is that person's rows, all of them",
              theirs and sorted(r["id"] for r in rows) == theirs and {r["user_id"] for r in rows} == {str(a)},
              (theirs, [(r["id"], r["user_id"]) for r in rows]))
    alerts = []
    effects = AD.Effects(revoke_provider=lambda *a: "revoked", disconnect_tenant=lambda u: "removed",
                         delete_analytics_person=lambda a: "deleted",
                         delete_r2_objects=lambda ks: (len(ks), []),
                         alert=alerts.append)
    h.use(True)
    h.errors.clear()
    with h.C.as_user(a):
        did = AD.request_own_deletion(h.DB.get_db_context, a)
    check("the person's deletion request is recorded under the roles", did and not h.errors, list(h.errors)[:6])
    h.errors.clear()
    # S2, S5: under the reason, a bare DELETE reaches only the subject's rows,
    # on a parent-owned table and an undo log, each seeded for both people.
    for u in (a, b):
        cur.execute("INSERT INTO blood_test_reports (user_id, test_date) VALUES (%s, '2026-03-04') RETURNING id", (u,))
        cur.execute("INSERT INTO blood_test_results (report_id, biomarker_name) VALUES (%s, 'cov')", (cur.fetchone()[0],))
    for table, owner_sql in (("blood_test_results", "report_id IN (SELECT id FROM blood_test_reports WHERE user_id = %s)"),
                             ("dedupe_log_m213", "user_id = %s")):
        cur.execute(f"SELECT count(*) FROM public.{table} WHERE {owner_sql}", (a,))
        theirs = cur.fetchone()[0]
        cur.execute(f"SELECT count(*) FROM public.{table} WHERE {owner_sql}", (b,))
        others = cur.fetchone()[0]
        with h.C.cross_user("account.delete", subject=a), h.DB.get_db_context() as conn:
            gone = conn.execute(f"DELETE FROM public.{table}").rowcount
            conn.rollback()
        check(f"S: on {table}, the reason reaches this person's rows and no one else's", theirs >= 1 and others >= 1 and gone == theirs,
              (table, theirs, others, gone))
        if table == "dedupe_log_m213":
            # S5: account.export reads an undo log for its subject only.
            with h.C.cross_user("account.export", subject=a), h.DB.get_db_context() as conn:
                seen = conn.execute(f"SELECT count(*) AS n FROM public.{table}").fetchone()["n"]
                conn.rollback()
            check(f"S5: account.export on {table} reads only this person's rows", seen == theirs, (seen, theirs))
    # And on the rows found by an address or a workspace id: a bare DELETE and a
    # bare SELECT reach this person's and nobody else's, under each reason.
    by_address = [("waitlist", "lower(email)"), ("access_grants", "lower(email)")]
    by_owner = [("task_projects", "owner_id"), ("tasks", "creator_id")]
    for table, col in by_address + by_owner:
        param = (lambda who: iso.EMAIL[who].lower()) if (table, col) in by_address else (lambda who: iso.IDS[who])
        cur.execute(f"SELECT count(*) FROM public.{table} WHERE {col} = %s", (param("A"),))
        theirs = cur.fetchone()[0]
        cur.execute(f"SELECT count(*) FROM public.{table} WHERE {col} = %s", (param("B"),))
        others = cur.fetchone()[0]
        with h.C.cross_user("account.delete", subject=a), h.DB.get_db_context() as conn:
            gone = conn.execute(f"DELETE FROM public.{table}").rowcount
            conn.rollback()
        check(f"S: account.delete on {table} reaches only this person's rows", theirs >= 1 and others >= 1 and gone == theirs, (theirs, others, gone))
        with h.C.cross_user("account.export", subject=a), h.DB.get_db_context() as conn:
            seen = conn.execute(f"SELECT count(*) AS n FROM public.{table}").fetchone()["n"]
            conn.rollback()
        check(f"E: account.export on {table} reads only this person's rows", seen == theirs, (seen, theirs))
    before = counts(b)
    h.errors.clear()
    steps = AD.run_deletion(h.DB.get_db_context, did, effects)
    check("deletion runs under the roles with nothing refused", not h.errors, list(h.errors)[:8])
    check("it completes", bool(steps.get("db")) and not alerts and steps.get("reader_role") in ("dropped", "absent"), (steps, alerts[:2]))
    left = {t: n for t, n in counts(a).items() if n and t != 'account_deletions'}
    check("every row that was theirs is gone", not left, left)
    after = counts(b)
    check("and no one else's rows moved", after == before, {t: (before[t], after[t]) for t in tables if before[t] != after[t]})
    cur.execute("SELECT id FROM users WHERE id = ANY(%s) ORDER BY id", ([a, b],))
    check("their users row is gone, the other person's isn't", [r[0] for r in cur.fetchall()] == [b])
    cur.execute("SELECT status, context IS NULL FROM account_deletions WHERE id = %s", (did,))
    check("the deletion record reads done, with nothing naming them", cur.fetchone() == ("done", True))
    for p, was in pointed_before.items():
        table, _key, _value, column = p
        now = snapshot(*p[:3])
        want = dict(was or {}, **{column: None})
        check(f"X: B's {table} row that pointed at A survives with only {column} cleared",
              was is not None and was.get(column) is not None and now == want,
              {k: (was.get(k), (now or {}).get(k)) for k in set(was or {}) | set(now or {})
               if (was or {}).get(k) != (now or {}).get(k)})
    check("G: a folder another person's address also names survives", (folder_shared / "x.txt").exists())
    check("G: a folder that was only theirs is gone", not folder_solo.exists())
    check("G: a wiki image another person also holds survives", (images / "shared.png").exists())
    check("G: their own wiki image is gone", not (images / "solo.png").exists())
    AD.upload_root, AD.wiki_images_dir = guarded


def required_data(h):
    """Before any write: each named read finds its seeded rows as the owner,
    and the roles answer the same, so empty can't pass for equal."""
    from fastapi.testclient import TestClient
    client = TestClient(h.app, base_url="https://example.com", raise_server_exceptions=False)
    h.who[0], h.kind[0] = "A", "operator"
    for (method, path), field in REQUIRED_DATA.items():
        kw = {"params": EXTRA_QUERY.get((method, path), {})}
        h.use(False)
        s1, b1, _ = h.call(client, method, path, kw)
        h.use(True)
        s2, b2, e2 = h.call(client, method, path, kw)
        try:
            data = json.loads(b1)
        except ValueError:
            data = None
        rows = data.get(field) if field and isinstance(data, dict) else data
        check(f"{path}: the owner finds seeded rows to compare", s1 == 200 and bool(rows), (s1, b1[:160]))
        check(f"{path}: and the roles answer the same", s1 == s2 and _normal(b1) == _normal(b2) and not e2, (s2, b2[:160], list(e2)[:2]))


def compare(label, bad, routes):
    paths = {(m, r.path) for r in routes for m in r.methods}
    known = {k: v for k, v in KNOWN_ROLE_GAPS.items() if k in paths}
    new = {k: v for k, v in bad.items() if k not in known}
    gone = [k for k in known if k not in bad]
    check(f"{label}: the roles answer what the owner answers", not new,
          "\n      ".join(f"{k}: {v}" for k, v in sorted(new.items())[:40]))
    check(f"{label}: KNOWN_ROLE_GAPS names only what still differs", not gone, gone)


def _run() -> int:
    h = Harness()
    try:
        with iso.NoOutbound():
            ops = routes_with({"require_operator", "require_operator_hidden", "require_operator_personal_modules"})
            check("the scan sees the operator routes", len(ops) > 30, len(ops))
            required_data(h)
            compare("operator routes", sweep(h, ops, victim="B", kind="operator", label="operator"), ops)
            sweeps_run_clean(h)
            if os.environ.get("ROLE_COVERAGE_PERSON") == "deletion":
                account_deletion_under_roles(h)
            elif os.environ.get("ROLE_COVERAGE_PERSON", "1") == "1":
                from backend.test_route_auth import all_api_routes
                skip = {r.path for r in ops}
                person = [r for r in all_api_routes() if r.path not in skip and "GET" in r.methods]
                compare("person GETs", sweep(h, person, victim="A", label="person", strict_5xx=False), person)
                person_routes_answer(h)
                # Writes, roles first. Deletion of the account is its own flow.
                writes = []
                for r in all_api_routes():
                    if r.path in skip or not (r.methods - {"GET", "HEAD", "OPTIONS"}) or r.path in PERSON_WRITE_SKIP:
                        continue
                    r.methods = r.methods - {"GET"}
                    writes.append(r)
                check("the scan sees the person write routes", len(writes) > 150, len(writes))
                compare("person writes", sweep(h, writes, victim="A", label="person writes", strict_5xx=False), writes)
                account_deletion_under_roles(h)
    finally:
        h.routed.closeall()
        h.owner.closeall()
        iso._drop()
        cur = iso._admin().cursor()
        for r in ("hh_app", "hh_auth", "hh_ops"):
            cur.execute(f"DROP ROLE IF EXISTS {r}")
    print(f"\n{len(failures)} failed" if failures else "\nall passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
