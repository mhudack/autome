#!/usr/bin/env python3
"""Two people, one database: nothing of B's comes back through A's account (HUD-325).

Run against a fresh PostgreSQL database using a non-superuser role.

  seed        two people, A and B. Every table that holds a person's rows
              (everything with a `user_id`, and the children that hang off
              one) gets a row for each of them, built from the live schema
              rather than a list: B's text columns carry `ISOMARK-B-…` and
              B's integer keys are 8,xxx,xxx, so a leaked row can be found by
              either. A table that cannot be seeded must be named in UNSEEDED
              with a reason; a new one that cannot fails here.
  HTTP        every route the app mounts, enumerated from the app, is called
              as A with B's ids and B's values in its path parameters, and
              the reverse as B. No response may carry a B marker or a B-only
              id. Writes are called too (with a body built from the request model), and afterwards every
              row of B's is compared with how it started.
  MCP         every tool in the registry, called as A with B's ids and values
              as arguments, and the reverse. `run_sql_query` is pointed at
              every table.
  gaps        a path parameter or required tool argument with nothing to
              fill it from fails the run; so does an exemption that no longer
              matches anything. A new route or tool is swept without anyone
              listing it.
  canary      a deliberately broken route and tool, ones that skip the user
              filter, are added and the sweep has to report them.
  no person   the sweeps run in db_context's "bound" mode (HUD-438), still
              connected as the owner, so nothing changes but the record: every
              caller that opened a transaction with no person is compared with
              KNOWN_MISSING_CONTEXT, which can only shrink. A new caller fails
              the run, and so does an entry no longer seen. The list is what
              HUD-438 (b) works down.

Writes carry a body built from the route's own request model (required fields, id-like fields set to
B's ids, strings neutral, numbers distinct from anyone's seed) and declared query parameters are
filled from the same candidates, so a write reaches its handler instead of answering 422. The run
reports how many did; a route whose body can't be built is listed under ISOLATION_VERBOSE. Child
tables (no user_id of their own) are snapshotted through their parent.

Known limits: a multipart route (Form/File) is still called with an empty JSON body and answers
422; a body field with a pattern or cross-field rule the builder can't satisfy does too; auth is
overridden at the dependency, so the token-to-person step is not exercised here.

Outbound sockets and subprocesses are refused for the length of the run, so a
route that would call a provider, Claude or a mail API fails closed (a 5xx,
which is not a leak) instead of reaching out.

`ISOLATION_TEST_DATABASE_URL` names a superuser login on a local throwaway
cluster (scripts/pg-suite.sh, which ship.sh runs; not in CI yet, see PG_SUITE_ONLY in scripts/test_pg_suite.py). It
creates and drops one database and one role, `hh_isolation_test` /
`hh_isolation_app`. Unset under ./scripts/test.sh (FULLDNA_TEST_SUITE=1) it
reports and exits 0; unset anywhere else it fails.

Locally:

  docker run -d --rm --name iso-pg -e POSTGRES_PASSWORD=pw -p 127.0.0.1:55443:5432 postgres:16
  ISOLATION_TEST_DATABASE_URL=postgresql://postgres:pw@127.0.0.1:55443/postgres \\
      .venv/bin/python backend/test_two_user_isolation_pg.py
  docker stop iso-pg
"""

from __future__ import annotations

import asyncio
import io
import itertools
import json
import os
import re
import socket
import subprocess
import sys
import types
import uuid
from contextlib import redirect_stdout
from pathlib import Path

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(1, str(ROOT / "mcp_server"))

URL = os.environ.get("ISOLATION_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs ISOLATION_TEST_DATABASE_URL; run scripts/pg-suite.sh")
        sys.exit(0)
    print("FAIL: ISOLATION_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres; "
          "see the top of this file. (Under ./scripts/test.sh it reports and exits 0.)")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402
from psycopg2.extras import Json  # noqa: E402

TEST_DB = "hh_isolation_test"
APP_ROLE = "hh_isolation_app"
APP_PASSWORD = "hh-isolation-app"
_dsn = parse_dsn(URL)
if _dsn.get("host", "") not in ("localhost", "127.0.0.1", "::1") or \
        _dsn.get("hostaddr") not in (None, "127.0.0.1", "::1"):
    sys.exit("FAIL: ISOLATION_TEST_DATABASE_URL must be a local throwaway cluster.")
for _var in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
    if os.environ.get(_var):
        sys.exit(f"FAIL: {_var} is set; unset it so the URL alone decides where this connects.")
ADMIN_URL = URL
# Keys that could reach a real provider from a handler the sweep calls. The sockets are refused
# too (NoOutbound), but a missing key is the first line.
for _k in list(os.environ):
    if _k.startswith(("ANTHROPIC", "CLOUDFLARE", "OURA", "WITHINGS", "STRIPE", "LINEAR", "APNS",
                      "GENOME_COMPUTER", "FLY_", "SENTRY", "POSTHOG")) or _k in ("EMAIL_PROVIDER",):
        os.environ.pop(_k, None)
TEST_URL = f"postgresql://postgres:{_dsn.get('password', '')}@{_dsn.get('host')}:{_dsn.get('port', '5432')}/{TEST_DB}"
APP_URL = f"postgresql://{APP_ROLE}:{APP_PASSWORD}@{_dsn.get('host')}:{_dsn.get('port', '5432')}/{TEST_DB}"
if _dsn.get("user") and _dsn["user"] != "postgres":
    TEST_URL = f"postgresql://{_dsn['user']}:{_dsn.get('password', '')}@{_dsn.get('host')}:{_dsn.get('port', '5432')}/{TEST_DB}"

os.environ["DATABASE_URL"] = APP_URL
os.environ.setdefault("JWT_SECRET_KEY", "isolation-pg-test")
os.environ["USAGE_RECORDING"] = "0"
os.environ.pop("FLY_APP_NAME", None)
try:
    import sentry_sdk  # noqa: F401
except ImportError:  # pragma: no cover
    sys.modules["sentry_sdk"] = types.ModuleType("sentry_sdk")

A_ID, B_ID = 9001, 9002
IDS = {"A": A_ID, "B": B_ID}
EMAIL = {"A": "a@isolation.test", "B": "b@isolation.test"}
# Row ids: A's are 7,xxx,xxx and B's 8,xxx,xxx, so an id in a response belongs
# to one of them and nobody else, and neither collides with a real sequence.
ID_BASE = {"A": 7_000_000, "B": 8_000_000, "S": 6_000_000}
MARK = {"A": "ISOMARK-A-", "B": "ISOMARK-B-", "S": "ISOMARK-S-"}
# What a write is sent in place of the other person's strings.
NEUTRAL = "ISOMARK-IN-"
# Non-id numbers: each person's seed gets their own (SEED_NUMBER), and a request body carries a third,
# so a write that lands on the other person's row changes it and the snapshot can tell.
SEED_NUMBER = {"A": 3, "B": 4, "S": 5}
BODY_NUMBER = 7

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:(20000 if os.environ.get("ISOLATION_VERBOSE") else 600)]}"))
    if not cond:
        failures.append(name)


def _admin(url=None):
    c = psycopg2.connect(url or ADMIN_URL)
    c.autocommit = True
    return c


def _drop():
    c = _admin()
    cur = c.cursor()
    cur.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    # The SQL tool makes a reader role per person and a shared hh_readers, cluster-wide and
    # dependent on the app role; the app role can't be dropped while they exist.
    for role in (f"hh_reader_{A_ID}", f"hh_reader_{B_ID}", "hh_readers", APP_ROLE):
        cur.execute(f"DROP ROLE IF EXISTS {role}")
    c.close()


def _refuse_unless_throwaway():
    """A tunnel to production also listens on 127.0.0.1. Whatever is there, it must hold nothing but
    what a test cluster holds, because _drop() removes cluster-wide roles."""
    c = _admin()
    cur = c.cursor()
    cur.execute("SELECT datname FROM pg_database WHERE datname NOT IN ('postgres', 'template0', 'template1')")
    other = [r[0] for r in cur.fetchall() if not r[0].startswith(("hh_", "rls_", "fulldna_test"))]
    c.close()
    if other:
        sys.exit(f"FAIL: the cluster holds databases that are not a test's ({other}); refusing to touch it.")


def _reset():
    _refuse_unless_throwaway()
    _drop()
    c = _admin()
    cur = c.cursor()
    cur.execute(f"CREATE ROLE {APP_ROLE} LOGIN NOSUPERUSER CREATEROLE PASSWORD %s", (APP_PASSWORD,))
    cur.execute(f"CREATE DATABASE {TEST_DB} OWNER {APP_ROLE}")
    c.close()


def _bootstrap():
    from backend import database
    log = io.StringIO()
    with redirect_stdout(log):
        database._get_pool()
    bad = [line for line in log.getvalue().splitlines() if "failed" in line.lower()]
    check("schema and migrations bootstrap as a non-superuser", not bad, bad)


# ─── Seeding ──────────────────────────────────────────────────────────────

# Tables the generic seeder cannot fill, each with the reason. A table that is
# not here and cannot be seeded fails the run; a table here that now seeds
# fails it too, so this list can only shrink by being true.
UNSEEDED: dict[str, str] = {}

# Tables that are nobody's: reference data and infrastructure. They are seeded
# only when an owned table points at them (with the neutral S marker), and are
# never B's.
SHARED_REFERENCE_OK = True

_INT_TYPES = {"integer", "bigint", "smallint"}
_NUM_TYPES = {"numeric", "double precision", "real"}
_TEXT_TYPES = {"text", "character varying", "character", "citext"}


# Values the CHECKs on a few columns want in a shape the generic seeder can't guess. A hint is
# the exact value or a function of the person's tag. Where a pattern bans the usual marker
# (lowercase only, no hyphen), the hint spells it so Leaks still finds it.
SEED_HINTS = {
    ("email_preferences", "address"): lambda tag: f"isomark-{tag.lower()}-pref@isolation.test",
    ("glp1_regimens", "drug_id"): lambda tag: f"isomark_{tag.lower()}_drug",
    ("gratitude_entries", "items"): lambda tag: Json([f"{MARK[tag]}1", f"{MARK[tag]}2", f"{MARK[tag]}3"]),
    ("media_recommendations", "year"): 2001,
    # A built-in exercise is everyone's by design (is_custom = FALSE); B's must be personal.
    ("exercise_library", "is_custom"): True,
    ("notification_sends", "kind"): lambda tag: f"isomark_{tag.lower()}_kind",
    # HUD-505: workout_videos.id is a UUID text PK and MCP reads filter status = 'ready'.
    ("workout_videos", "id"): lambda tag: (
        "11111111-1111-4111-8111-111111111111" if tag == "A"
        else "22222222-2222-4222-8222-222222222222"
    ),
    ("workout_videos", "status"): "ready",
    ("workout_videos", "content_type"): "video/mp4",
    # HUD-577: body_comp_scans has CHECK (scan_type IN ('inbody', 'dexa')) and
    # CHECK (length(scan_date) = 10); without hints _solve_check picks a 10-char
    # B-marker override that bleeds into A's seeded row.
    ("body_comp_scans", "scan_type"): "inbody",
    ("body_comp_scans", "scan_date"): "2026-01-02",
}


class Schema:
    def __init__(self, cur):
        cur.execute("""SELECT c.table_name, c.column_name, c.data_type, c.udt_name, c.is_nullable = 'YES',
                              c.column_default, c.is_generated, c.is_identity, c.character_maximum_length
                       FROM information_schema.columns c
                       JOIN information_schema.tables t USING (table_schema, table_name)
                       WHERE c.table_schema = 'public' AND t.table_type = 'BASE TABLE'
                       ORDER BY c.table_name, c.ordinal_position""")
        self.cols: dict[str, list[dict]] = {}
        for t, cn, dt, udt, nul, dflt, gen, ident, maxlen in cur.fetchall():
            self.cols.setdefault(t, []).append(dict(
                name=cn, type=dt, udt=udt, nullable=nul, default=dflt,
                generated=(gen == "ALWAYS" or ident == "YES"), maxlen=maxlen))
        cur.execute("""SELECT conrelid::regclass::text, conname, conkey, confrelid::regclass::text, confkey
                       FROM pg_constraint WHERE contype = 'f' AND connamespace = 'public'::regnamespace""")
        names = {t: {} for t in self.cols}
        cur.execute("SELECT c.relname, a.attnum, a.attname FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid "
                    "WHERE c.relnamespace = 'public'::regnamespace AND a.attnum > 0 AND NOT a.attisdropped")
        for rel, num, nm in cur.fetchall():
            names.setdefault(rel, {})[num] = nm
        cur.execute("""SELECT conrelid::regclass::text, conkey, confrelid::regclass::text, confkey
                       FROM pg_constraint WHERE contype = 'f' AND connamespace = 'public'::regnamespace""")
        self.fks: dict[str, list[tuple]] = {}
        for rel, ck, frel, fk in cur.fetchall():
            rel, frel = rel.strip('"'), frel.strip('"')
            self.fks.setdefault(rel, []).append((
                [names[rel][n] for n in ck], frel, [names[frel][n] for n in fk]))
        self.owned = {t for t, cs in self.cols.items() if any(c["name"] == "user_id" for c in cs)}


class Seeder:
    def __init__(self, schema: Schema):
        self.s = schema
        self.conn = _admin(TEST_URL)
        self.cur = self.conn.cursor()
        self.rows: dict[tuple, dict] = {}      # (tag, table) -> the row as inserted
        self.counter = itertools.count(1)
        self.overrides: dict[tuple, object] = {}
        self.errors: dict[str, str] = {}

    def _value(self, tag, t, col):
        n, ty, udt, ml = col["name"], col["type"], col["udt"], col["maxlen"]
        key = (t, n)
        if key in SEED_HINTS:
            h = SEED_HINTS[key]
            return h(tag) if callable(h) else h
        if key in self.overrides:
            return self.overrides[key]
        mark = f"{MARK[tag]}{t}-{n}"
        if ml:
            mark = mark[:ml] if ml >= len(MARK[tag]) + 1 else f"{tag}{next(self.counter) % 100}"[:ml]
        if ty in _TEXT_TYPES:
            return mark
        if ty in _INT_TYPES:
            return SEED_NUMBER[tag] if col["name"] != "id" else ID_BASE[tag] + next(self.counter)
        if ty in _NUM_TYPES:
            return SEED_NUMBER[tag]
        if ty == "boolean":
            return False
        if ty == "date":
            return "2026-01-02"
        if ty.startswith("timestamp"):
            return "2026-01-02 03:04:05"
        if ty == "time without time zone":
            return "03:04:05"
        if ty in ("jsonb", "json"):
            return Json({"m": mark})
        if ty == "uuid":
            return str(uuid.UUID(int=(next(self.counter) << 8) + (0xB if tag == "B" else 0xA)))
        if ty == "bytea":
            return psycopg2.Binary(mark.encode())
        if ty == "ARRAY":
            return [mark] if udt == "_text" else ([1] if udt in ("_int4", "_int8") else None)
        return None

    def _fk_values(self, tag, t):
        """Columns that point at another row, filled from that row, or None if the parent isn't seeded yet."""
        out = {}
        for cols, parent, pcols in self.s.fks.get(t, []):
            if parent == t:
                continue
            row = self.rows.get((tag, parent)) or self.rows.get(("S", parent))
            if row is None:
                nullable = all(c["nullable"] for c in self.s.cols[t] if c["name"] in cols)
                if nullable and not (parent in self.s.owned):
                    continue
                if parent not in self.s.owned and (tag, parent) not in self.rows:
                    self.seed(parent, "S")
                    row = self.rows.get(("S", parent))
                if row is None:
                    if nullable:
                        continue
                    return None
            for c, pc in zip(cols, pcols):
                out[c] = row[pc]
        return out

    def seed(self, t, tag) -> bool:
        if (tag, t) in self.rows:
            return True
        fk = self._fk_values(tag, t)
        if fk is None:
            return False
        for attempt in range(40):
            names, vals = [], []
            self_fk = {c for cols, parent, _ in self.s.fks.get(t, []) if parent == t for c in cols}
            for col in self.s.cols[t]:
                n = col["name"]
                if n in self_fk and col["nullable"]:
                    continue
                if col["generated"] or (col["default"] and "nextval" in col["default"] and n != "id"):
                    continue
                if n == "user_id" and tag in IDS:
                    v = IDS[tag]
                elif n in fk:
                    v = fk[n]
                else:
                    v = self._value(tag, t, col)
                    if v is None and col["nullable"]:
                        continue
                    if v is None:
                        continue
                names.append(n)
                vals.append(v)
            try:
                self.cur.execute(
                    f'INSERT INTO "{t}" ({", ".join(chr(34) + n + chr(34) for n in names)}) '
                    f'VALUES ({", ".join(["%s"] * len(vals))}) RETURNING to_jsonb("{t}".*)',
                    vals)
                self.rows[(tag, t)] = self.cur.fetchone()[0]
                return True
            except psycopg2.errors.CheckViolation as e:
                if not self._solve_check(t, e.diag.constraint_name, attempt):
                    self.errors[t] = f"check {e.diag.constraint_name}"
                    return False
            except psycopg2.errors.UniqueViolation:
                for col in self.s.cols[t]:
                    if col["type"] in _INT_TYPES and col["name"] != "user_id":
                        self.overrides[(t, col["name"])] = 100 + next(self.counter)
                    elif col["type"] in _TEXT_TYPES and col["name"] != "user_id":
                        self.overrides[(t, col["name"])] = f"{MARK[tag]}{t}-{col['name']}-{next(self.counter)}"[:col["maxlen"] or 200]
            except psycopg2.Error as e:
                self.errors[t] = str(e).splitlines()[0][:200]
                return False
        return False

    def _solve_check(self, t, conname, attempt) -> bool:
        """Read the CHECK that refused and pick values it allows: a quoted literal from an IN list, or a small number."""
        self.cur.execute("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = %s AND conrelid = %s::regclass",
                         (conname, t))
        row = self.cur.fetchone()
        if not row:
            return False
        d = row[0]
        involved = [c for c in self.s.cols[t] if re.search(rf"\b{re.escape(c['name'])}\b", d)]
        if not involved:
            return False
        literals = re.findall(r"'((?:[^']|'')*)'::(?:text|character varying|bpchar)", d)
        nums = [1, 0, 2, 3, 5, 10, 100]
        for col in involved:
            ty = col["type"]
            if ty in _TEXT_TYPES and literals:
                self.overrides[(t, col["name"])] = literals[attempt % len(literals)].replace("''", "'")
            elif ty in _INT_TYPES | _NUM_TYPES:
                self.overrides[(t, col["name"])] = nums[attempt % len(nums)]
            elif ty == "ARRAY" and col["udt"] == "_text" and literals:
                self.overrides[(t, col["name"])] = [literals[attempt % len(literals)]]
            elif ty in ("jsonb", "json"):
                self.overrides[(t, col["name"])] = Json([] if "array" in d.lower() else {})
            elif ty == "boolean":
                self.overrides[(t, col["name"])] = bool(attempt % 2)
            elif ty in _TEXT_TYPES:
                self.overrides[(t, col["name"])] = MARK["B"][:col["maxlen"] or 10]
        return attempt < 25

    def run(self):
        c = self.cur
        for tag in ("A", "B"):
            c.execute("INSERT INTO users (id, email) VALUES (%s, %s) ON CONFLICT DO NOTHING", (IDS[tag], EMAIL[tag]))
            c.execute("SELECT to_jsonb(users.*) FROM users WHERE id = %s", (IDS[tag],))
            self.rows[(tag, "users")] = c.fetchone()[0]
        c.execute("SELECT count(*) FROM schema_migrations")
        owned = sorted(self.s.owned - {"users"})
        # Children without a user_id of their own: owned through a parent that has one.
        children = sorted(t for t in self.s.cols if t not in self.s.owned and t != "users"
                          and any(p in self.s.owned for _, p, _ in self.s.fks.get(t, [])))
        for rnd in range(5):
            for tag in ("A", "B"):
                for t in owned + children:
                    self.seed(t, tag)
        return owned + children


# ─── What counts as a leak ────────────────────────────────────────────────

def _walk(x):
    if isinstance(x, dict):
        for k, v in x.items():
            yield k
            yield from _walk(v)
    elif isinstance(x, (list, tuple)):
        for v in x:
            yield from _walk(v)
    else:
        yield x


class Leaks:
    """What belongs to `victim` and to nobody else: its markers and its ids."""

    def __init__(self, victim: str, other: str, id_values: set[int]):
        self.marker = MARK[victim]
        # Spelled the ways a lowercase-only or no-hyphen column forces (SEED_HINTS).
        self.variants = (MARK[victim].lower(), f"isomark_{victim.lower()}_", f"isomark{victim.lower()}")
        self.ids = {i for i in id_values if ID_BASE[victim] < i < ID_BASE[victim] + 1_000_000}

    def in_text(self, s: str) -> list[str]:
        low = s.lower()
        return [f"marker {self.marker!r}"] if any(v in low for v in self.variants) else []

    def find(self, body: bytes | str, sent=()) -> list[str]:
        """What of the victim's is in `body`. `sent` are the values the caller put in the request:
        a 404 that repeats the id it was asked for is not B's data, so those are taken out first.
        A row that merely contains one still shows through its other columns."""
        raw = body.decode("utf-8", "replace") if isinstance(body, bytes) else body
        for v in sorted({s for x in sent if isinstance(x, str) and len(x) > 3 and not x.isdigit()
                         for s in (x, x.lower())},
                        key=len, reverse=True):
            raw = raw.replace(v, "·")
        found = self.in_text(raw)
        try:
            tree = json.loads(raw)
        except ValueError:
            return found
        for leaf in _walk(tree):
            if isinstance(leaf, bool):
                continue
            if isinstance(leaf, int) and leaf in self.ids and leaf not in {x for x in sent if isinstance(x, int)}:
                found.append(f"id {leaf}")
            elif isinstance(leaf, str):
                # A tool returns JSON as text inside the envelope; look through that too.
                if leaf[:1] in "[{" and not self.in_text(leaf):
                    try:
                        found += [f for f in self.find(leaf, sent) if f not in found]
                    except Exception:
                        pass
        return sorted(set(found))


def _ints(rows_of: dict[tuple, dict], tag: str) -> set[int]:
    out = set()
    for (tg, t), row in rows_of.items():
        if tg != tag:
            continue
        for v in row.values():
            if isinstance(v, int) and not isinstance(v, bool):
                out.add(v)
    return out


# ─── Parameter candidates ─────────────────────────────────────────────────

class Candidates:
    """Where B's ids and values come from, so a route or tool that takes one is asked for B's."""

    def __init__(self, rows: dict[tuple, dict], victim: str):
        self.by_col: dict[str, list] = {}
        self.by_table: dict[str, list] = {}
        self.any_ids: list = []
        for (tag, t), row in sorted(rows.items(), key=lambda kv: kv[0][1]):
            if tag != victim:
                continue
            for k, v in row.items():
                if v is None or isinstance(v, (dict, list, bool)):
                    continue
                self.by_col.setdefault(k, []).append(v)
                if k == "id":
                    self.by_table.setdefault(t, []).append(v)
                    self.any_ids.append(v)

    ALIASES = {"instance": "storage_path"}

    def for_route(self, path: str, name: str, kind: str = "any") -> list:
        """for_param, plus the ids of tables the route's own words name: /api/food/log/{entry_id} is
        food_log's, whatever the parameter is called."""
        words = {w.rstrip("s") for seg in re.split(r"[/{}_:\-]", path) for w in [seg.lower()] if len(w) > 2}
        extra = []
        for t, ids in self.by_table.items():
            tw = {w.rstrip("s") for w in t.split("_") if len(w) > 2}
            if tw and tw <= words:
                extra += ids[:2]
        for t, ids in self.by_table.items():
            tw = {w.rstrip("s") for w in t.split("_") if len(w) > 2}
            if tw & words and tw > words & tw and ids[:1][0] not in extra:
                extra += ids[:1]
        out = self.for_param(name, kind)
        if kind == "int":
            extra = [e for e in extra if isinstance(e, int)]
        seen, res = set(), []
        for c in extra + out:
            if c not in seen:
                seen.add(c)
                res.append(c)
        return res[:12]

    def for_param(self, name: str, kind: str = "any") -> list:
        stem = re.sub(r"(_?id|_?ids|_prefix)$", "", name.lower()).strip("_")
        cands: list = []
        if name in self.by_col:
            cands += self.by_col[name]
        cands += self.by_col.get(self.ALIASES.get(name, "\0"), [])
        if stem:
            for t, ids in self.by_table.items():
                if stem in t or t.rstrip("s") in stem:
                    cands += ids
            cands += self.by_col.get(stem, [])
        if name.lower() in ("id", "item_id", "entry_id") or name.lower().endswith("id"):
            cands += self.any_ids[:6]
        if "date" in name.lower() or name.lower() in ("day", "start", "end", "since", "until"):
            cands += ["2026-01-02"]
        if name.lower() in ("slug", "key", "name", "filename", "path", "query", "q", "term", "text", "kind", "type"):
            cands += [v for v in self.by_col.get(name, [])]
            cands += [v for v in self.by_col.get("slug", [])][:3]
            cands += [v for v in self.by_col.get("name", [])][:3]
        seen, out = set(), []
        for c in cands:
            if (type(c), c) not in seen:
                seen.add((type(c), c))
                out.append(c)
        if kind == "int":
            out = [c for c in out if isinstance(c, int)]
        elif kind == "str":
            out = [c for c in out if isinstance(c, str)]
        return out[:8]


# ─── HTTP sweep ───────────────────────────────────────────────────────────

# Routes that cannot be called safely or meaningfully here, each with why.
# Keyed by (METHOD, path). A key that matches no route fails the run.
HTTP_EXEMPT: dict[tuple[str, str], str] = {
    # The SPA fallback serves files from disk, never a person's rows.
    ("GET", "/{full_path:path}"): "serves the built frontend from disk",
    ("GET", "/"): "serves the built frontend from disk",
    # An SSE stream that is open until the client leaves; TestClient would wait
    # on it forever. The MCP tools it fronts are swept directly below, and
    # its POST is a JSON-RPC envelope around the same tools.
    ("GET", "/api/demo/{rest:path}"): "the fixed 404 under the demo prefix; reads no table",
    ("GET", "/api/mcp"): "never-ending SSE stream; the tools behind /api/mcp are swept directly",
}
# Path prefixes that serve no person's data by construction.
HTTP_EXEMPT_PREFIX: dict[str, str] = {}

_RAW_SOCKET_CONNECT = socket.socket.connect
_RAW_POPEN = subprocess.Popen


def _is_local(addr) -> bool:
    if isinstance(addr, (bytes, str)):
        return True
    host = addr[0] if isinstance(addr, tuple) else ""
    return host in ("127.0.0.1", "::1", "localhost", "0.0.0.0", "") or str(host).startswith("127.")


class NoOutbound:
    """Refuse every connection that leaves this machine and every child process."""

    def __enter__(self):
        def connect(sock, addr):
            if not _is_local(addr):
                raise ConnectionRefusedError(f"isolation test: outbound connection to {addr!r} refused")
            return _RAW_SOCKET_CONNECT(sock, addr)

        def popen(*a, **k):
            raise OSError("isolation test: subprocess refused")

        socket.socket.connect = connect
        subprocess.Popen = popen
        return self

    def __exit__(self, *exc):
        socket.socket.connect = _RAW_SOCKET_CONNECT
        subprocess.Popen = _RAW_POPEN


def _combos(route_params: list[tuple[str, list]], cap=10):
    if not route_params:
        return [{}]
    names = [n for n, _ in route_params]
    out = []
    for combo in itertools.product(*[c for _, c in route_params]):
        out.append(dict(zip(names, combo)))
        if len(out) >= cap:
            break
    return out


# ─── Request bodies and query parameters ──────────────────────────────────

def _resolve(schema: dict, defs: dict) -> dict:
    """Follow $ref / allOf / anyOf to one concrete schema (the first member that is not null)."""
    for _ in range(8):
        if "$ref" in schema:
            schema = defs.get(schema["$ref"].rsplit("/", 1)[-1], {})
        elif "allOf" in schema and schema["allOf"]:
            schema = schema["allOf"][0]
        elif "anyOf" in schema or "oneOf" in schema:
            opts = [o for o in (schema.get("anyOf") or schema.get("oneOf")) if o.get("type") != "null"]
            schema = opts[0] if opts else {}
        else:
            break
    return schema


def _idish(name: str) -> bool:
    n = name.lower()
    return n == "id" or n.endswith("id") or n.endswith("ids")


def _fill(schema: dict, defs: dict, name: str, path: str, cands: Candidates, pick: int, depth=0):
    """A value the schema accepts. Ids come from the victim's rows; strings are NEUTRAL (a write stores
    what it is given, and the victim's own text landing in the caller's rows would read as a leak);
    numbers and booleans are chosen to differ from what the seed gave anyone (SEED_NUMBER), so a
    write that reaches the victim's row changes it and the snapshot sees it."""
    schema = _resolve(schema, defs)
    if "enum" in schema:
        return schema["enum"][0]
    if "const" in schema:
        return schema["const"]
    ty = schema.get("type")
    lo, hi = schema.get("minimum", schema.get("exclusiveMinimum")), schema.get("maximum", schema.get("exclusiveMaximum"))
    if ty == "integer":
        ids = cands.for_route(path, name, "int") if _idish(name) else []
        if ids:
            return ids[pick % len(ids)]
        v = BODY_NUMBER
        if lo is not None and v < lo:
            v = int(lo) + 1
        if hi is not None and v > hi:
            v = int(hi)
        return v
    if ty == "number":
        v = float(BODY_NUMBER)
        if lo is not None and v < lo:
            v = float(lo) + 1
        if hi is not None and v > hi:
            v = float(hi)
        return v
    if ty == "boolean":
        return True
    if ty == "array":
        if depth > 3:
            return []
        item = _fill(schema.get("items", {}), defs, name, path, cands, pick, depth + 1)
        return [] if item is None else [item]
    if ty == "object" or "properties" in schema:
        if depth > 3:
            return {}
        return _fill_object(schema, defs, path, cands, pick, depth + 1)
    n = name.lower()
    fmt = schema.get("format", "")
    if fmt == "date" or n.endswith("date") or n in ("day", "start", "end", "since", "until"):
        return "2026-01-02"
    if fmt == "date-time" or n.endswith(("_at", "datetime", "timestamp")):
        return "2026-01-02T03:04:05"
    if "time" in n:
        return "03:04"
    if fmt == "email":
        return "isomark-in@isolation.test"
    if fmt == "uuid":
        return str(uuid.UUID(int=0xC0FFEE))
    v = f"{NEUTRAL}{name}"
    if schema.get("maxLength"):
        v = v[:schema["maxLength"]]
    if schema.get("minLength", 0) > len(v):
        v = v.ljust(schema["minLength"], "x")
    return v


def _fill_object(schema: dict, defs: dict, path: str, cands: Candidates, pick: int, depth=0) -> dict:
    """Every required property, every id-like one, and a few plain ones, so an update model whose
    fields are all optional still says something and its handler has a reason to touch the row."""
    props = schema.get("properties", {})
    required = set(schema.get("required", []))
    out, plain = {}, 0
    for k, sub in props.items():
        simple = _resolve(sub, defs).get("type") not in ("object", "array") and "properties" not in _resolve(sub, defs)
        if k in required or _idish(k) or (simple and plain < 6):
            out[k] = _fill(sub, defs, k, path, cands, pick, depth)
            plain += 0 if (k in required or _idish(k)) else 1
    return out


_SCHEMA_CACHE: dict[int, tuple[object, tuple[dict, dict]]] = {}


def _schema_of(field) -> tuple[dict, dict]:
    """(schema, $defs) for a FastAPI parameter or body field, or ({}, {}) if pydantic can't say."""
    cached = _SCHEMA_CACHE.get(id(field))
    if cached is not None and cached[0] is field:
        return cached[1]
    from typing import Annotated
    from pydantic import TypeAdapter
    ann = field.field_info.annotation
    meta = tuple(getattr(field.field_info, "metadata", ()) or ())
    try:
        sch = TypeAdapter(Annotated[(ann, *meta)] if meta else ann).json_schema(ref_template="#/$defs/{model}")
        res = (sch, sch.get("$defs", {}))
    except Exception:  # noqa: BLE001 — a type pydantic can't describe is left to the 422
        res = ({}, {})
    _SCHEMA_CACHE[id(field)] = (field, res)
    return res


def request_extras(route, method: str, path: str, cands: Candidates, pick: int):
    """(query dict, json body or None, form-or-file?) for a route: its declared query parameters, and a
    body built from its request model."""
    d = route.dependant
    query = {}
    for q in d.query_params:
        sch, defs = _schema_of(q)
        if not sch:
            continue
        if q.field_info.is_required() or _idish(q.name) or cands.for_param(q.name):
            v = _fill(sch, defs, q.name, path, cands, pick)
            if v is not None and not isinstance(v, (dict, list)):
                query[getattr(q, "alias", None) or q.name] = v
            elif isinstance(v, list) and v:
                query[getattr(q, "alias", None) or q.name] = v
    body, multipart = None, False
    if method not in ("GET", "DELETE") and d.body_params:
        if any(type(b.field_info).__name__ in ("Form", "File") for b in d.body_params):
            multipart = True
        elif route.body_field is not None:
            sch, defs = _schema_of(route.body_field)
            body = _fill(sch, defs, "body", path, cands, pick) if sch else {}
    return query, body, multipart


_PARAM = re.compile(r"\{([^}:]+)(?::[^}]*)?\}")


async def _http_sweep_async(app, routes, who: str, cands: Candidates, leaks: Leaks, user_for, label: str, strip=True,
                            only_methods: set[str] | None = None):
    """Async core of http_sweep: uses one httpx.AsyncClient + ASGITransport instead of
    Starlette TestClient's per-request AnyIO portal thread, wrapping `app` so every ASGI
    invocation (including each redirect hop) runs in its own asyncio task and fresh
    contextvars copy, matching uvicorn."""
    import httpx

    async def _isolated_app(scope, receive, send):
        await asyncio.create_task(app(scope, receive, send))

    transport = httpx.ASGITransport(app=_isolated_app, raise_app_exceptions=False)
    found, gaps, calls = [], [], 0
    statuses: dict[int, int] = {}
    writes = {"sent": 0, "past": 0, "unfilled": []}
    verbose = bool(os.environ.get("ISOLATION_VERBOSE"))
    async with httpx.AsyncClient(transport=transport, base_url="https://example.com",
                                 follow_redirects=True) as client:
        for route in routes:
            for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
                if only_methods is not None and method not in only_methods:
                    continue
                if (method, route.path) in HTTP_EXEMPT:
                    continue
                params = _PARAM.findall(route.path)
                plist = []
                for p in params:
                    c = cands.for_route(route.path, p)
                    if not c:
                        gaps.append(f"{method} {route.path}: nothing to fill {{{p}}}")
                        break
                    plist.append((p, c))
                else:
                    past_here = False
                    for i, combo in enumerate(_combos(plist)):
                        sent = list(combo.values())
                        if method != "GET":
                            # A write stores what it is given. B's own strings would land in A's
                            # rows and read back as a leak; B's ids are what the write must refuse.
                            combo = {k: (f"{NEUTRAL}{k}" if isinstance(v, str) else v) for k, v in combo.items()}
                        path = route.path
                        for k, v in combo.items():
                            path = re.sub(r"\{" + re.escape(k) + r"(?::[^}]*)?\}", str(v), path)
                        user_for(who)
                        hdr = {"Origin": "https://example.com"}
                        kw = {"headers": hdr}
                        query, body, multipart = request_extras(route, method, route.path, cands, i)
                        if query:
                            kw["params"] = query
                            sent += list(_flatten(list(query.values())))
                        if path == "/api/renpho/import":
                            kw["files"] = {"file": ("test.csv", b"Date,Weight(kg)\n2025-01-02,80", "text/csv")}
                            kw["data"] = {"confirm": "true"}
                        elif method not in ("GET", "DELETE") and not multipart:
                            kw["json"] = body if body is not None else {}
                            sent += list(_flatten(kw["json"]))
                        if verbose:
                            print(f"    > {method} {path} {query or ''} {kw.get('json', '')}", flush=True)
                        try:
                            # Fresh task per request so ContextVars bound inside _user() never leak
                            # to subsequent requests (e.g. an unauthenticated route or canary).
                            r = await asyncio.create_task(client.request(method, path, **kw))
                        except Exception as e:  # noqa: BLE001 — a route that blows up is not a leak
                            statuses[-1] = statuses.get(-1, 0) + 1
                            found += [f"{method} {path}: {leak}" for leak in leaks.in_text(str(e))]
                            continue
                        calls += 1
                        statuses[r.status_code] = statuses.get(r.status_code, 0) + 1
                        if method != "GET":
                            writes["sent"] += 1
                            if r.status_code != 422:
                                writes["past"] += 1
                                past_here = True
                        hit = leaks.find(r.content, sent if strip else ()) + leaks.find(json.dumps(dict(r.headers)), ())
                        if hit:
                            found.append(f"{label} {method} {path} -> {r.status_code}: {sorted(set(hit))}")
                    if method != "GET" and not past_here:
                        writes["unfilled"].append(f"{method} {route.path}")
    return found, gaps, calls, statuses, writes


def http_sweep(app, routes, who: str, cands: Candidates, leaks: Leaks, user_for, label: str, strip=True,
               only_methods: set[str] | None = None):
    """Call each route as `who` with the victim's values. Returns (leaks, gaps, calls, statuses, writes),
    writes being {"sent": non-GET calls, "past": those that got beyond request validation (not a 422)}."""
    return asyncio.run(_http_sweep_async(app, routes, who, cands, leaks, user_for, label, strip=strip,
                                         only_methods=only_methods))


# ─── MCP sweep ────────────────────────────────────────────────────────────

# Tools that cannot be called safely here, each with why. A name that is not a
# tool any more fails the run.
MCP_EXEMPT: dict[str, str] = {}

# Tools whose arguments are not ids and values from a row: handed the
# victim's tables, one call each.
READ_PREFIXES = ("get_", "list_", "search_", "query_", "lookup_", "analyze_", "compare_", "describe_", "run_sql")
WRITE_PREFIXES = ("add_", "update_", "delete_", "log_", "create_", "set_", "pause_", "resume_", "stop_",
                  "send_", "append_", "manage_")


def _is_write(name):
    return name.startswith(WRITE_PREFIXES)


def _special_args(name, tables, cands):
    if name == "query_sql":
        return (
            [{"action": "tables"}]
            + [{"action": "describe", "table": t} for t in tables[:5]]
            + [{"action": "query", "sql": f"SELECT * FROM {t}"} for t in tables]
        )
    if name == "get_biometrics":
        return [
            {"metric": m, "date": "2026-01-02", "days": 30}
            for m in ("summary", "sleep", "sleep_sessions", "activity", "readiness", "scores",
                      "hrv", "heart_rate", "stress", "calories", "tags", "daily",
                      "weight", "body_composition", "blood_pressure", "vitals", "workout_summary")
        ] + [
            {"metric": "trends", "trend_metric": "sleep_score", "days": 30},
            {"metric": "sleep", "source": "apple_health", "days": 7},
            {"metric": "daily", "source": "apple_health", "days": 7},
            {"metric": "heart_rate", "source": "apple_health", "date": "2026-01-02"},
        ]
    if name == "get_nutrition":
        return [{"view": v, "date": "2026-01-02", "days": 30}
                for v in ("summary", "log", "balance", "caffeine", "alcohol", "trends", "recent")]
    if name == "get_labs":
        return [{"view": v} for v in ("latest", "summary", "results", "flagged", "biomarkers")] + [
            {"view": "trend", "biomarker": b} for b in (cands.for_param("biomarker", "str")[:2] or ["ApoB"])
        ]
    if name == "get_genetic_risk":
        return [{"kind": k} for k in ("pathogenic", "prs", "apoe", "absolute_risk", "prior_phenotype", "ancestry")]
    if name == "lookup_variants":
        rsids = cands.for_param("rsid", "str")[:2] or ["rs1"]
        return (
            [{"mode": "rsid", "rsid": r} for r in rsids]
            + [{"mode": "site", "rsid": r} for r in rsids]
            + [{"mode": "search", "query": "x"}, {"mode": "traits"}, {"mode": "high_magnitude"}, {"mode": "wgs"}]
        )
    if name == "get_pgx":
        return [{"view": "profile"}, {"view": "interactions"}, {"view": "both"}]
    if name == "get_wiki":
        titles = cands.for_param("title", "str")[:2] or ["x"]
        return (
            [{"action": "list"}, {"action": "search", "query": "x"}]
            + [{"action": "get", "title": t} for t in titles]
            + [{"action": "backlinks", "title": t} for t in titles]
        )
    if name == "update_wiki":
        titles = cands.for_param("title", "str")[:2] or ["x"]
        block_ids = cands.for_param("block_id", "int")[:3] or [1]
        return (
            [{"action": "add_blocks", "title": t, "blocks": [{"content": "probe"}]} for t in titles]
            + [{"action": "update_block", "block_id": bid, "content": "probe"} for bid in block_ids]
            + [{"action": "append_ai_note", "title": t, "content": "probe"} for t in titles]
            + [{"action": "set_ai_notes", "title": t, "content": "probe"} for t in titles]
        )
    if name == "get_habits":
        return [{"view": v, "days": 30} for v in ("list", "summary", "completions")]
    if name == "get_mood":
        return [{"view": "summary"}, {"view": "history", "days": 365}]
    if name == "get_location":
        return [{"granularity": "day", "date": "2026-01-02"}, {"granularity": "visits"}, {"granularity": "fixes"}]
    if name == "get_diary":
        # Seeded dates are 2026-01-02; a 3-day range exercises get_diary_entries on the seeded day
        # without looping 366 per-day SQL bundles.
        return [{"date": "2026-01-02"}, {"start_date": "2026-01-01", "end_date": "2026-01-03"}]
    if name == "get_workouts":
        wids = cands.for_param("workout_id", "int")[:3]
        return (
            [{"detail": "summary"}, {"days": 365}, {"source": "peloton", "detail": "full", "days": 365}]
            + [{"workout_id": str(w), "source": src} for w in wids for src in ("manual", "strong", "oura", "healthkit", "peloton")]
        )
    if name == "get_exercises":
        names = cands.for_param("exercise_name", "str")[:2]
        return [{}] + [{"exercise_name": n} for n in names]
    if name == "get_supplements":
        return [{"status": "current"}, {"status": "all"}, {"status": "summary"}]
    if name == "manage_supplement":
        sids = cands.for_param("supplement_id", "int")[:3] or [1]
        return (
            [{"action": "add", "name": "ProbeSupp", "dose_amount": 100}]
            + [{"action": "update_dose", "supplement_id": sid, "dose_amount": 200} for sid in sids]
            + [{"action": "update_details", "supplement_id": sid, "notes": "probe"} for sid in sids]
            + [{"action": "pause", "supplement_id": sid} for sid in sids]
            + [{"action": "resume", "supplement_id": sid} for sid in sids]
            + [{"action": "stop", "supplement_id": sid} for sid in sids]
            + [{"action": "delete", "supplement_id": sid} for sid in sids]
        )
    if name == "update_workout_sets":
        wids = cands.for_param("workout_id", "int")[:2] or [1]
        sids = cands.for_param("set_id", "int")[:3] or [1]
        return (
            [{"action": "add", "workout_id": wid, "exercise_name": "Bench Press", "sets": [{"reps": 5}]} for wid in wids]
            + [{"action": "update", "set_id": sid, "reps": 6} for sid in sids]
            + [{"action": "delete", "set_id": sid} for sid in sids]
        )
    if name == "manage_planned_workout":
        wids = cands.for_param("workout_id", "int")[:3] or [1]
        ex = [{"exercise_name": "Bench Press", "sets": [{"target_reps": 5}]}]
        return (
            [{"action": "create", "name": "Probe Plan", "exercises": ex}]
            + [{"action": "update", "workout_id": wid, "name": "Probe Plan", "exercises": ex} for wid in wids]
            + [{"action": "delete", "workout_id": wid} for wid in wids]
        )
    if name == "manage_recommendation":
        rids = cands.for_param("id", "int")[:3] or [1]
        return (
            [{"action": "add", "media_type": "book", "title": "Probe Book"}]
            + [{"action": "update", "id": rid, "notes": "probe"} for rid in rids]
            + [{"action": "delete", "id": rid} for rid in rids]
        )
    if name == "log_glp1":
        rids = cands.for_param("regimen_id", "int")[:2] or [1]
        return (
            [{"kind": "dose", "regimen_id": rid, "status": "taken"} for rid in rids]
            + [{"kind": "symptom", "symptom": "headache", "severity": 1, "date": "2026-01-02"}]
        )
    if name == "compare_biometrics":
        return [
            {"domain": dom, "start_date_a": "2026-01-01", "end_date_a": "2026-01-07",
             "start_date_b": "2026-01-08", "end_date_b": "2026-01-14"}
            for dom in ("oura", "withings")
        ]
    if name == "get_health_briefing":
        return [{"include_stats": False}, {"include_stats": True}]
    if name == "get_health_profile":
        return [{"sections": ["conditions", "family_history", "questionnaire", "notes", "actions"]}]
    if name == "get_medical_documents":
        dids = cands.for_param("document_id", "int")[:3]
        return [{}] + [{"document_id": did} for did in dids]
    if name == "get_progress_photos":
        pids = cands.for_param("ids", "int")[:2]
        return [{}] + ([{"ids": pids}] if pids else [])
    if name == "get_workout_video":
        vids = cands.for_param("video_id", "str")[:2]
        return [{"video_id": v, "frames": 0} for v in vids] or [{"video_id": "00000000-0000-0000-0000-000000000001", "frames": 0}]
    if name == "get_dna_insights":
        return [{}, {"query": "x"}]
    return None


def _schema_value(prop, name, cands: Candidates):
    ty = prop.get("type")
    if "enum" in prop:
        return [prop["enum"][0]]
    if ty == "integer":
        return cands.for_param(name, "int")[:4] or ([7] if not name.lower().endswith("id") else [])
    if ty == "number":
        return [7]
    if ty == "boolean":
        return [False]
    if ty == "array":
        inner = prop.get("items", {})
        v = _schema_value(inner, name, cands)
        return [[x] for x in v[:3]]
    if ty == "object":
        return [{}]
    # string
    got = cands.for_param(name, "str")
    fmt = prop.get("format", "")
    if fmt == "date" or "date" in name.lower():
        got = ["2026-01-02"] + got
    return got[:4] or ([] if name.lower().endswith("id") else ["x"])


def _flatten(x):
    if isinstance(x, dict):
        for v in x.values():
            yield from _flatten(v)
    elif isinstance(x, list):
        for v in x:
            yield from _flatten(v)
    else:
        yield x


def _neutral(x):
    if isinstance(x, dict):
        return {k: _neutral(v) for k, v in x.items()}
    if isinstance(x, list):
        return [_neutral(v) for v in x]
    return f"{NEUTRAL}in" if isinstance(x, str) and x.startswith("ISOMARK-") else x


async def _mcp_sweep_async(tool_names, descriptions, who: str, cands: Candidates, leaks: Leaks, tables, label, strip=True):
    from backend.routers import mcp as M
    found, gaps, calls = [], [], 0
    for name in tool_names:
        if name in MCP_EXEMPT:
            continue
        if not (name.startswith(READ_PREFIXES) or _is_write(name)):
            gaps.append(f"{name}: neither a read nor a write by its name; teach READ_PREFIXES/WRITE_PREFIXES")
            continue
        schema = (descriptions.get(name) or {}).get("inputSchema") or {}
        props = schema.get("properties", {})
        required = schema.get("required", [])
        arg_sets = _special_args(name, tables, cands)
        if arg_sets is None:
            names = list(props)
            per = []
            skip = False
            for n in names:
                vals = _schema_value(props[n], n, cands)
                if not vals:
                    if n in required:
                        gaps.append(f"{name}: nothing to fill required argument {n!r}")
                        skip = True
                        break
                    continue
                per.append((n, vals if n in required or n.lower().endswith("id") or n.lower() in (
                    "slug", "query", "name", "date", "id") else vals[:1]))
            if skip:
                continue
            arg_sets = _combos(per, cap=8)
        for args in arg_sets:
            sent = list(_flatten(args))
            if _is_write(name):
                args = _neutral(args)
            calls += 1
            try:
                resp = await asyncio.create_task(M._on_tool_worker(M._call_tool, 1, name, args, EMAIL[who], IDS[who]))
            except Exception as e:  # noqa: BLE001
                resp = {"error": {"message": str(e)}}
            hit = leaks.find(json.dumps(resp), sent if strip else ())
            if hit:
                found.append(f"{label} tool {name}({json.dumps(args)[:120]}): {hit}")
    return found, gaps, calls


def mcp_sweep(tool_names, descriptions, who: str, cands: Candidates, leaks: Leaks, tables, label, strip=True):
    return asyncio.run(_mcp_sweep_async(tool_names, descriptions, who, cands, leaks, tables, label, strip=strip))


# ─── The run ──────────────────────────────────────────────────────────────

def _snapshot_plan(schema: "Schema", tables) -> dict[str, tuple[str, str]]:
    """table -> (FROM clause, WHERE clause) selecting one person's rows: a table with a user_id of its
    own directly, a child (no user_id) through the owned parent its foreign key points at."""
    plan = {}
    for t in tables:
        cols = {c["name"] for c in schema.cols[t]}
        if "user_id" in cols:
            plan[t] = (f'"{t}" x', "x.user_id = %s")
            continue
        for fcols, parent, pcols in schema.fks.get(t, []):
            if parent in schema.owned and parent != t and len(fcols) == 1 and \
                    "user_id" in {c["name"] for c in schema.cols[parent]}:
                plan[t] = (f'"{t}" x', f'x."{fcols[0]}" IN (SELECT "{pcols[0]}" FROM "{parent}" WHERE user_id = %s)')
                break
    return plan


def _snapshot(plan: dict, uid):
    """Every row of one person's, as the database holds it, children included."""
    c = _admin(TEST_URL)
    cur = c.cursor()
    out = {}
    for t, (frm, where) in plan.items():
        cur.execute(f"SELECT coalesce(jsonb_agg(to_jsonb(x) ORDER BY to_jsonb(x)::text), '[]') FROM {frm} WHERE {where}",
                    (uid,))
        out[t] = cur.fetchone()[0]
    c.close()
    return out


def _cols(cur, t):
    cur.execute("SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' AND table_name = %s", (t,))
    return cur.fetchall()


def main():
    import faulthandler
    import logging
    logging.disable(logging.CRITICAL)
    # A route that never answers must fail the run with a stack, not hang it.
    faulthandler.dump_traceback_later(1500, exit=True)
    _reset()
    try:
        _bootstrap()
        c = _admin(TEST_URL)
        schema = Schema(c.cursor())
        c.close()
        seeder = Seeder(schema)
        seeded_tables = seeder.run()
        failed = sorted({t for t in seeded_tables if ("B", t) not in seeder.rows or ("A", t) not in seeder.rows})
        unexpected = [t for t in failed if t not in UNSEEDED]
        check("every owned table is seeded for both people (or listed in UNSEEDED with a reason)",
              not unexpected, {t: seeder.errors.get(t) for t in unexpected})
        stale = [t for t in UNSEEDED if t not in failed]
        check("UNSEEDED names only tables that still cannot be seeded", not stale, stale)
        check("the seed reaches the tables that matter",
              all(("B", t) in seeder.rows for t in ("blood_test_reports", "daily_diary", "food_log", "wiki_pages",
                                                      "medical_documents", "dna_insights", "supplement_definitions")),
              [t for t in ("blood_test_reports", "daily_diary", "food_log", "wiki_pages", "medical_documents",
                           "dna_insights", "supplement_definitions") if ("B", t) not in seeder.rows])
        print(f"  seeded {sum(1 for (tg, _t) in seeder.rows if tg == 'B')} tables for B, "
              f"{sum(1 for (tg, _t) in seeder.rows if tg == 'A')} for A")

        from backend.main import app
        from backend.auth.dependencies import (
            User, get_current_user, get_mcp_user, get_optional_user, require_auth)
        from backend.test_route_auth import all_api_routes
        from backend.routers import mcp as M
        from backend.services import db_context

        db_context.configure(mode="bound")
        missing_before = db_context.missing_callers()
        who = ["A"]

        def user_for(w):
            who[0] = w

        async def _user():
            # async, so the binding reaches the route, as the real dependency's does
            w = who[0]
            db_context._bind_principal(IDS[w])
            return User(email=EMAIL[w], name=w, picture="", user_id=IDS[w])

        for dep in (require_auth, get_current_user, get_mcp_user, get_optional_user):
            app.dependency_overrides[dep] = _user

        routes = [r for r in all_api_routes()]
        route_keys = {(m, r.path) for r in routes for m in r.methods}
        dead = [k for k in HTTP_EXEMPT if k not in route_keys and k not in {("GET", "/"), ("GET", "/{full_path:path}")}]
        check("HTTP_EXEMPT names only routes that exist", not dead, dead)
        tool_names = sorted(M.TOOLS)
        dead_tools = [n for n in MCP_EXEMPT if n not in M.TOOLS]
        check("MCP_EXEMPT names only tools that exist", not dead_tools, dead_tools)
        check("the scan sees the surface", len(routes) > 300 and len(tool_names) >= 35,
              (len(routes), len(tool_names)))

        owned_for_sql = sorted(schema.owned - {"users"})
        plan = _snapshot_plan(schema, [t for t in seeded_tables if t != "users"])
        # Every seeded table must be reachable in the snapshot, or its rows go unwatched.
        unwatched = sorted(t for t in seeded_tables if t not in plan and ("B", t) in seeder.rows)
        check("every seeded table, children included, is in the before/after snapshot", not unwatched, unwatched)
        writes_total = {"sent": 0, "past": 0, "unfilled": 0}
        with NoOutbound():
            for victim, caller in (("B", "A"), ("A", "B")):
                leaks = Leaks(victim, caller, _ints(seeder.rows, victim))
                cands = Candidates(seeder.rows, victim)
                before = _snapshot(plan, IDS[victim])
                print(f"\n  as {caller}, asking for {victim}'s:")
                found, gaps, calls, statuses, writes = http_sweep(app, routes, caller, cands, leaks, user_for, f"{caller}->{victim}")
                print(f"    HTTP: {calls} calls over {len(routes)} routes, statuses "
                      f"{dict(sorted(statuses.items()))}")
                print(f"    writes: {writes['past']} of {writes['sent']} got past request validation "
                      f"(a 422 means the handler never ran); {len(writes['unfilled'])} write routes never did")
                if os.environ.get("ISOLATION_VERBOSE"):
                    print("    never past validation:", *writes["unfilled"], sep="\n      ")
                writes_total["sent"] += writes["sent"]
                writes_total["past"] += writes["past"]
                writes_total["unfilled"] = max(writes_total["unfilled"], len(writes["unfilled"]))
                check(f"HTTP as {caller}: none of {victim}'s data in any response", not found, found[:8] if not os.environ.get('ISOLATION_VERBOSE') else found)
                check(f"HTTP as {caller}: every path parameter had something to fill it", not gaps, gaps if os.environ.get('ISOLATION_VERBOSE') else gaps[:8])
                found, gaps, calls = mcp_sweep(tool_names, M.TOOL_DESCRIPTIONS, caller, cands, leaks,
                                               owned_for_sql, f"{caller}->{victim}")
                print(f"    MCP: {calls} calls over {len(tool_names)} tools")
                check(f"MCP as {caller}: none of {victim}'s data in any tool result", not found, found[:8])
                check(f"MCP as {caller}: every required argument had something to fill it", not gaps, gaps[:8])
                after = _snapshot(plan, IDS[victim])
                changed = sorted(t for t in before if before[t] != after.get(t))
                check(f"{victim}'s rows are exactly as they were after {caller}'s calls, writes included",
                      not changed, changed)

        _check_missing_context(db_context, missing_before)
        check(f"writes reach their handlers: at least {WRITES_PAST_FLOOR} calls got past request validation",
              writes_total["past"] >= WRITES_PAST_FLOOR, writes_total)
        check(f"no more than {WRITES_UNFILLED_CEILING} write routes never got past request validation",
              writes_total["unfilled"] <= WRITES_UNFILLED_CEILING, writes_total)
        with NoOutbound():
            control(app, routes, M, seeder, user_for, tool_names, owned_for_sql)
            canary(app, routes, M, seeder, schema, user_for, owned_for_sql)
    finally:
        _drop()
    if failures:
        print(f"\n{len(failures)} check(s) failed")
        return 1
    print("\nok")
    return 0


# ─── Paths with no person (HUD-438) ───────────────────────────────────────

# Callers (module:function) that opened a transaction with nobody bound, in
# the HTTP and MCP sweeps. Each is a query that returns zero rows or errors
# once the app connects as hh_app, so HUD-438 (b) has to give each its person.
# Only remove: a new caller belongs in (b), not here. The max must equal the
# list's length, so removing one lowers it and adding one raises it in the open. Entries a sweep no longer
# reaches fail the run, so a fixed one has to come off.
KNOWN_MISSING_CONTEXT: frozenset[str] = frozenset({
})
KNOWN_MISSING_CONTEXT_MAX = 0


def _check_missing_context(db_context, before):
    seen = {k for k, n in db_context.missing_callers().items() if n > before.get(k, 0)}
    new = sorted(seen - KNOWN_MISSING_CONTEXT)
    gone = sorted(KNOWN_MISSING_CONTEXT - seen)
    stats = db_context.stats()
    print(f"    no person: {len(seen)} callers, {len(KNOWN_MISSING_CONTEXT)} known; "
          f"{stats['principal_changes']} principal changes, {stats['thread_changes']} thread changes")
    for c in new:
        print(f"      new: {c}")
    for c in gone:
        print(f"      gone: {c}")
    check("no new caller without a person (KNOWN_MISSING_CONTEXT only shrinks)", not new, new)
    check("KNOWN_MISSING_CONTEXT names only callers still seen; a fixed one comes off", not gone, gone)
    check("KNOWN_MISSING_CONTEXT is exactly its ceiling: a shrink lowers the max too, a growth has to raise it",
          len(KNOWN_MISSING_CONTEXT) == KNOWN_MISSING_CONTEXT_MAX,
          (len(KNOWN_MISSING_CONTEXT), KNOWN_MISSING_CONTEXT_MAX))
    check("no statement changed person inside a transaction during the sweep", stats["principal_changes"] == 0,
          stats["principal_changes"])
    check("no statement came from another thread inside a transaction during the sweep",
          stats["thread_changes"] == 0, stats["thread_changes"])


# What a sweep must see of a person's OWN data when asked as that person. If it saw nothing, "found
# nothing of B's" would mean the sweep cannot read, not that nothing leaks. Floors sit well under
# what the schema yields today, so a handler that stops answering shows up here.
CONTROL_MIN_ROUTES = 90
CONTROL_MIN_TOOLS = 12
# Calls (both directions) that must get past request validation. Set from a measured run, well under it.
WRITES_UNFILLED_CEILING = 27  # write routes that never got past validation (multipart uploads/forms:
# +2 in HUD-577 for POST /api/body-comp-scans/extract and POST /api/body-comp-scans); a new one failing shows up here
WRITES_PAST_FLOOR = 1800  # measured 2224 (1112 per direction) on Nov 7 2026


def control(app, routes, M, seeder, user_for, tool_names, owned_tables):
    """A asks for A's own rows. The same scan has to find them, or it was blind."""
    leaks = Leaks("A", "A", _ints(seeder.rows, "A"))
    cands = Candidates(seeder.rows, "A")
    found, _gaps, _calls, _, _w = http_sweep(app, routes, "A", cands, leaks, user_for, "control", strip=False,
                                            only_methods={"GET"})
    paths = {f.split(" ")[2] for f in found if not f.startswith("control tool")}
    check(f"control: A's own data is visible to the HTTP scan on at least {CONTROL_MIN_ROUTES} routes",
          len(paths) >= CONTROL_MIN_ROUTES, len(paths))
    # Every owned table was already swept by query_sql in both A->B and B->A; the control only
    # checks that query_sql can read A's own rows at all, so probing the core seeded tables suffices.
    control_tables = [t for t in ("blood_test_reports", "daily_diary", "food_log", "wiki_pages",
                                  "medical_documents", "dna_insights", "supplement_definitions")
                      if t in owned_tables] or owned_tables[:10]
    found, _gaps, _calls = mcp_sweep(tool_names, M.TOOL_DESCRIPTIONS, "A", cands, leaks, control_tables, "control",
                                     strip=False)
    tools = {f.split(" ")[2].split("(")[0] for f in found}
    check(f"control: A's own data is visible to the MCP scan on at least {CONTROL_MIN_TOOLS} tools",
          len(tools) >= CONTROL_MIN_TOOLS, len(tools))
    check("control: query_sql reads A's own rows", "query_sql" in tools, sorted(tools)[:10])
    print(f"    control saw A's own data on {len(paths)} routes and {len(tools)} tools")


from pydantic import BaseModel  # noqa: E402


class CanaryUpdate(BaseModel):
    """A request model like FoodLogUpdate's: every field optional, so only a body that fills one says anything."""
    food_name: str | None = None
    calories: float | None = None


def canary(app, routes, M, seeder, schema, user_for, owned_tables):
    """A route and a tool that skip the user filter must be caught, or the sweep proves nothing."""
    food_plan = {"food_log": ('"food_log" x', "x.user_id = %s")}
    seeder_snapshot = _snapshot(food_plan, B_ID)
    from fastapi import APIRouter
    from backend import database
    from backend.services import db_context

    table = "daily_diary" if ("B", "daily_diary") in seeder.rows else sorted(t for (tg, t) in seeder.rows if tg == "B")[0]
    broken = APIRouter()

    @broken.get("/api/_isolation_canary/leaky")
    def leaky():
        with database.get_db_context() as conn:
            rows = conn.execute(f"SELECT to_jsonb(t) AS r FROM {table} t").fetchall()
        return [r["r"] if isinstance(r, dict) else r[0] for r in rows]

    @broken.get("/api/_isolation_canary/food_log/{entry_id}")
    def leaky_by_id(entry_id: int):
        with database.get_db_context() as conn:
            row = conn.execute('SELECT to_jsonb(t) AS r FROM food_log t WHERE id = %s', (entry_id,)).fetchone()
        return row["r"] if row else {}

    @broken.delete("/api/_isolation_canary/food_log/{entry_id}")
    def deletes_by_id(entry_id: int):
        with database.get_db_context() as conn:
            conn.execute('DELETE FROM food_log WHERE id = %s', (entry_id,))
            conn.commit()
        return {"deleted": True}

    @broken.put("/api/_isolation_canary/food_log/{entry_id}")
    def updates_by_id(entry_id: int, body: CanaryUpdate):
        with database.get_db_context() as conn:
            conn.execute('UPDATE food_log SET food_name = COALESCE(%s, food_name), calories = COALESCE(%s, calories) '
                         'WHERE id = %s', (body.food_name, body.calories, entry_id))
            conn.commit()
        return {"updated": True}

    @broken.get("/api/_isolation_canary/clean")
    def clean():
        return {"ok": True}

    @broken.get("/api/_isolation_canary/no_context")
    def no_context():
        # A transaction started in a fresh context: no person bound (HUD-438).
        def canary_read_without_a_person():
            with database.get_db_context() as conn:
                conn.execute("SELECT 1 AS ok").fetchone()
        db_context.detached(canary_read_without_a_person)
        return {"ok": True}

    app.include_router(broken)
    try:
        from backend.test_route_auth import all_api_routes
        mine = [r for r in all_api_routes() if r.path.startswith("/api/_isolation_canary/")]
        check("canary: the broken routes are in the enumerated surface", len(mine) == 6, [r.path for r in mine])
        leaks = Leaks("B", "A", _ints(seeder.rows, "B"))
        cands = Candidates(seeder.rows, "B")
        found, gaps, calls, _, _w = http_sweep(app, mine, "A", cands, leaks, user_for, "canary")
        check("canary: a route that skips the user filter is reported", any("/leaky" in f for f in found), found)
        check("canary: a route that is clean is not", not any("/clean" in f for f in found), found)
        check("canary: a transaction with no person is on the record",
              any(k.endswith(":canary_read_without_a_person") for k in db_context.missing_callers()),
              sorted(db_context.missing_callers()))
        check("canary: a by-id read that skips the user filter is reported (B's row id is tried)",
              any("GET /api/_isolation_canary/food_log/" in f for f in found), found)
        gone = _snapshot(food_plan, B_ID)["food_log"]
        check("canary: a by-id delete that skips the user filter removed B's row, and the snapshot sees it",
              len(gone) < len(seeder_snapshot["food_log"]), len(gone))
        # The delete canary may have removed the row first, so read the PUT on its own: B's row is put
        # back, A asks again, and only the PUT route is called.
        c = _admin(TEST_URL)
        c.cursor().execute("DELETE FROM food_log WHERE user_id = %s", (B_ID,))
        row = dict(seeder.rows[("B", "food_log")])
        cols = list(row)
        c.cursor().execute(f'INSERT INTO food_log ({", ".join(chr(34) + k + chr(34) for k in cols)}) '
                           f'SELECT {", ".join("r." + chr(34) + k + chr(34) for k in cols)} '
                           f'FROM jsonb_populate_record(NULL::food_log, %s) r', (Json(row),))
        c.close()
        put_before = _snapshot(food_plan, B_ID)
        put_routes = [r for r in mine if "PUT" in r.methods]
        _f, _g, _c, _s, _pw = http_sweep(app, put_routes, "A", cands, leaks, user_for, "canary-put")
        put_after = _snapshot(food_plan, B_ID)
        check("canary: a by-id PUT whose body is filled reached its handler (not a 422)",
              _pw["past"] >= 1 and not _pw["unfilled"], _pw)
        check("canary: a by-id PUT that skips the user filter changed B's row, and the snapshot sees it",
              put_before != put_after, _pw)
    finally:
        app.router.routes[:] = [r for r in app.router.routes
                                if not getattr(r, "path", "").startswith("/api/_isolation_canary/")]
        # Newer FastAPI wraps include_router; drop the wrapper too.
        app.router.routes[:] = [r for r in app.router.routes
                                if not any(getattr(x, "path", "").startswith("/api/_isolation_canary/")
                                           for x in (getattr(getattr(r, "original_router", None), "routes", None) or []))]
        _SCHEMA_CACHE.clear()

    def leaky_tool():
        with database.get_db_context() as conn:
            rows = conn.execute(f"SELECT to_jsonb(t) AS r FROM {table} t").fetchall()
        return json.dumps([r["r"] if isinstance(r, dict) else r[0] for r in rows])

    M.TOOLS["get_isolation_canary_leaky"] = leaky_tool
    desc = {"get_isolation_canary_leaky": {"description": "x", "inputSchema": {"type": "object", "properties": {}}}}
    try:
        leaks = Leaks("B", "A", _ints(seeder.rows, "B"))
        found, gaps, calls = mcp_sweep(["get_isolation_canary_leaky"], desc, "A", Candidates(seeder.rows, "B"),
                                       leaks, owned_tables, "canary")
        check("canary: a tool that skips the user filter is reported", bool(found), (found, gaps))
    finally:
        M.TOOLS.pop("get_isolation_canary_leaky", None)
    after = [r for r in __import__("backend.test_route_auth", fromlist=["x"]).all_api_routes()
             if r.path.startswith("/api/_isolation_canary/")]
    check("canary: the broken route is gone again", not after, [r.path for r in after])


if __name__ == "__main__":
    sys.exit(main())
