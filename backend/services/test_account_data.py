#!/usr/bin/env python3
"""Export everything and delete everything, tested (HUD-34).

`python backend/services/test_account_data.py`.

Two halves.

The registry. Every table the schema has ever created — backend/database.py,
every migration, the legacy pipeline/schema.sql — and every table the SQL
tool's lists name, must be classified in services/account_data.py. A table
with an owner column (user_id, an address, a person id) must be one that
deletion erases and export writes out, or be listed as kept or not exported
with its reason. A new table that holds somebody's data fails here until
somebody decides what deleting an account does to it.

The account. On importkit's FakeDB: an account with a row in every table
the classification knows, files on disk, linked addresses, tasks, email,
wiki images shared with someone else; and a bystander with the same. Export
it and check the archive holds exactly the person's data; delete it and
find nothing of theirs left anywhere — no row with their id, no row with
their address, no file — while the bystander's data is untouched.
"""

from __future__ import annotations

import asyncio
import csv
import gzip
import io
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("JWT_SECRET_KEY", "account-test")

TMP = Path(tempfile.mkdtemp(prefix="account_data_test_"))
os.environ["UPLOAD_DIR"] = str(TMP / "uploads")
os.environ["WIKI_IMAGES_DIR"] = str(TMP / "uploads" / "wiki-images")

from backend.testing.importkit import fakedb as F  # noqa: E402
from backend.services import account_data as A  # noqa: E402
from backend.services.mail import outbox as _outbox  # noqa: E402

# The post-commit kick would start the real dispatcher against no database.
_outbox.kick_after_commit = lambda: None

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


# ─── The registry ─────────────────────────────────────────────────────

OWNER_COLUMN = re.compile(
    r"^\s*(user_id|user_email|email|owner_id|owner_email|creator_id|creator_email|"
    r"assignee_id|assignee_email|author_id|author_email|inviter_user_id|redeemed_email|"
    r"to_address|address|recipient)\s+[A-Za-z]", re.M | re.I)


def schema_tables() -> dict:
    """name -> concatenated CREATE bodies and ADD COLUMN lines, across every
    file that creates a table: database.py, the migrations, and the legacy
    pipeline schema."""
    srcs = [ROOT / "backend" / "database.py", ROOT / "pipeline" / "schema.sql"]
    srcs += sorted((ROOT / "backend" / "migrations").glob("m*.py"))
    # Some migrations run DDL kept beside the code that reads it
    # (m140 runs pgs_catalog.SELECTED_VIEW_SQL).
    srcs += sorted(p for p in (ROOT / "backend" / "services").glob("*.py") if not p.name.startswith("test_"))
    out: dict[str, str] = {}
    for f in srcs:
        text = f.read_text()
        for m in re.finditer(r"CREATE\s+(?:UNLOGGED\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?"
                             r"([a-z_][a-z0-9_]*)\s*\((.*?)\n\s*\)", text, re.S | re.I):
            out[m.group(1)] = out.get(m.group(1), "") + "\n" + m.group(2)
        for m in re.finditer(r"CREATE\s+(?:OR\s+REPLACE\s+)?(?:MATERIALIZED\s+)?VIEW\s+"
                             r"(?:IF\s+NOT\s+EXISTS\s+)?([a-z_][a-z0-9_]*)", text, re.I):
            out.setdefault(m.group(1), "")
        for m in re.finditer(r"ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?([a-z_][a-z0-9_]*)\s+ADD\s+COLUMN\s+"
                             r"(?:IF\s+NOT\s+EXISTS\s+)?([a-z_]+\s+[A-Za-z]+)", text, re.I):
            out[m.group(1)] = out.get(m.group(1), "") + "\n" + m.group(2)
    return out


def script_tables() -> set:
    """Tables scripts and the pipeline make outside the migrations: rebuild
    staging tables, and backup copies like blood_test_results_backup_hud28,
    which hold people's rows and outlive their deletion unless classified."""
    out = set()
    for base in ("scripts", "pipeline"):
        for f in sorted((ROOT / base).rglob("*")):
            if f.suffix not in (".py", ".sh", ".sql") or not f.is_file():
                continue
            text = f.read_text(errors="ignore")
            out |= set(re.findall(r"CREATE\s+(?:UNLOGGED\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([a-z_][a-z0-9_]*)\b",
                                  text, re.I))
            out |= set(re.findall(r"['\"]([a-z][a-z0-9_]*_(?:backup|staging)[a-z0-9_]*)['\"]", text))
    return out - {"for", "if", "as", "the", "a"}     # prose that says "create table for …"


def sql_tool_lists() -> dict:
    src = (ROOT / "mcp_server" / "dna_server.py").read_text()

    def block(start, end, keys=False):
        b = src[src.index(start):src.index(end, src.index(start))]
        return set(re.findall(r'"([a-z_0-9]+)"' + (":" if keys else ""), b))
    return {
        "denied": block("_SQL_DENIED_TABLES = {", "_SQL_CARRIED_TABLES"),
        "carried": block("_SQL_CARRIED_TABLES = {", "_SQL_SHARED_TABLES", keys=True),
        "shared": block("_SQL_SHARED_TABLES = {", "# A table may sit"),
        "owned": block("_SQL_OWNED_TABLES = {", "_SQL_PARENT_OWNED"),
        "parent": block("_SQL_PARENT_OWNED = {", "_SQL_TOKEN_RE", keys=True),
    }


ERASED = set(A.BY_USER_ID) | set(A.BY_PARENT) | set(A.SPECIAL) | set(A.COPIES)


def test_every_table_is_classified():
    tables = schema_tables()
    lists = sql_tool_lists()
    check("found the schema", len(tables) > 150, str(len(tables)))
    check("found the SQL tool's lists", all(len(v) >= 3 for v in lists.values()),
          str({k: len(v) for k, v in lists.items()}))
    known = A.classified()        # raises if a table is in two categories
    scripted = script_tables()
    check("found the script-made tables", {"clinvar_annotations_staging"}
          <= scripted, str(sorted(scripted)))
    # Keep deletion coverage for copies left by retired maintenance scripts.
    legacy = {"blood_test_results_backup_hud28", "blood_test_results_backup_hud81"}
    every = set(tables) | set().union(*lists.values()) | scripted | legacy
    missing = sorted(every - set(known))
    check("every table in the schema and the SQL tool's lists is classified", not missing,
          "classify in services/account_data.py: " + ", ".join(missing))
    phantoms = sorted(t for t in known if t not in every)
    check("no classified table that nothing creates or names", not phantoms, ", ".join(phantoms))


def test_every_table_with_an_owner_is_erased_or_kept():
    tables = schema_tables()
    owned_by_column = {t for t, body in tables.items() if OWNER_COLUMN.search(body)}
    check("the owner-column scan found the usual suspects",
          {"variants", "waitlist", "tasks", "email_outbox", "users"} <= owned_by_column)
    # m001's scratch copy of oauth_tokens: created and dropped in one migration.
    scratch = {"oauth_tokens_new"}
    loose = sorted(t for t in owned_by_column
                   if t not in ERASED and t not in A.KEPT and t not in scratch)
    check("every table with an owner column is erased or deliberately kept", not loose,
          ", ".join(loose))


def test_the_sql_tool_lists_agree():
    lists = sql_tool_lists()
    owned = lists["owned"] - set(A.DERIVED_VIEWS)
    check("every SQL-tool owned table is erased by user_id",
          owned <= set(A.BY_USER_ID), ", ".join(sorted(owned - set(A.BY_USER_ID))))
    for child in lists["parent"]:
        check(f"parent-owned {child} is erased through its parent", child in A.BY_PARENT)
    shared = (lists["shared"] | lists["carried"]) - set(A.NOT_PERSONAL)
    check("every shared or carried table is classified not personal", not shared, ", ".join(sorted(shared)))
    tables = schema_tables()
    denied_owned = sorted(t for t in lists["denied"]
                          if OWNER_COLUMN.search(tables.get(t, "")) and t not in ERASED and t not in A.KEPT)
    check("every denied table with an owner is erased or kept", not denied_owned, ", ".join(denied_owned))


def test_parents_and_exports_are_consistent():
    for child, (parent, _key) in A.BY_PARENT.items():
        check(f"{child}'s parent {parent} is erased by user_id", parent in A.BY_USER_ID)
    phantom = sorted(set(A.NOT_EXPORTED) - ERASED)
    check("everything left out of the export is something deletion erases", not phantom, ", ".join(phantom))
    for t, why in A.NOT_EXPORTED.items():
        check(f"{t} is left out of the export with a reason", bool(why.strip()))
    for t in A.FILE_COLUMNS:
        check(f"file table {t} is erased by user_id", t in A.BY_USER_ID)
    # SPECIAL tables are exported by name in write_export; each one is either
    # written there or left out with a reason.
    import inspect
    src = inspect.getsource(A.write_export) + inspect.getsource(A._address_tables) + inspect.getsource(A._team_tables)
    for t in A.SPECIAL:
        check(f"special table {t} is exported or excused",
              f'"{t}"' in src or t in A.NOT_EXPORTED or t in ("email_outbox", "email_preferences")
              and t in src)
    for t, why in list(A.KEPT.items()) + list(A.NOT_PERSONAL.items()) + list(A.SPECIAL.items()):
        check(f"{t} has a reason", bool(why.strip()))


# ─── The account ──────────────────────────────────────────────────────

ME, OTHER = 7, 8
MY_EMAIL, MY_ALIAS, OTHER_EMAIL = "pat@example.com", "Pat.Work@Example.com", "sam@example.com"
MY_AID = "3b0f7c52-8a43-4f0e-9a51-0d6c2f1e9b10"
ALIAS_AID = "9e2d4a61-5c7b-4b1a-8f3e-7a0c6d5b4e21"
OTHER_AID = "c41a8e07-2f6d-4e95-b3a8-1d9f0e7c6b52"
SHARED_IMAGE, MY_IMAGE = "aaaa1111.png", "bbbb2222.png"


class Conn(F.FakeAppConn):
    """The app's connection over a FakeDB, plus the four statements of
    services/mail/forget.py and outbox.is_suppressed, which use OR — the
    fake refuses OR on purpose, so they are run here as the equivalent
    pairs. Matched on their exact text, so a change there fails here."""

    def execute(self, sql, params=None):
        flat = " ".join(sql.split())
        p = list(params or ())
        if flat.startswith("SELECT id FROM email_outbox WHERE to_address = %s OR"):
            a, uid = p[0], p[1]
            ids = {r["id"] for r in super().execute("SELECT id FROM email_outbox WHERE to_address = %s", (a,)).fetchall()}
            if uid is not None:
                ids |= {r["id"] for r in super().execute("SELECT id FROM email_outbox WHERE user_id = %s", (uid,)).fetchall()}
            return _Res([{"id": i} for i in sorted(ids)])
        if flat.startswith("DELETE FROM email_events WHERE outbox_id = ANY(%s) OR"):
            ids, a = p[0], p[1]
            gone = super().execute("DELETE FROM email_events WHERE outbox_id = ANY(%s) RETURNING id", (ids,)).fetchall()
            if a:
                gone += super().execute("DELETE FROM email_events WHERE recipient = %s RETURNING id", (a,)).fetchall()
            return _Res(gone)
        if flat.startswith("DELETE FROM email_preferences WHERE (%s <> '' AND address = %s) OR"):
            a, uid = p[0], p[2]
            gone = []
            if a:
                gone += super().execute("DELETE FROM email_preferences WHERE address = %s RETURNING id", (a,)).fetchall()
            if uid is not None:
                gone += super().execute("DELETE FROM email_preferences WHERE user_id = %s RETURNING id", (uid,)).fetchall()
            return _Res(gone)
        if flat.startswith("SELECT to_regprocedure(%s) IS NOT NULL AS ok"):
            return _Res([{"ok": False}])      # no hh_admin here: the owner's plain statements
        if flat.startswith("SELECT 1 FROM email_suppressions WHERE address = %s AND (expires_at IS NULL OR"):
            return super().execute("SELECT 1 FROM email_suppressions WHERE address = %s", (p[0],))
        return super().execute(sql, params)


class _Res:
    def __init__(self, rows):
        self._rows, self.rowcount = list(rows), len(rows)

    def fetchall(self):
        return list(self._rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None


def catalog_responder(fks=()):
    def respond(flat, params, db):
        if flat.startswith("SELECT c.relname AS table_name"):
            rows = []
            for name in db.tables(committed=False):
                cols = sorted({k for r in db.rows(name, committed=False) for k in r} | {"id"})
                rows.append((name, "r", cols))
            rows.append(("variant_density_1mb", "m", ["user_id", "chrom"]))
            return rows, ["table_name", "kind", "columns"]
        if flat.startswith("SELECT cl.relname AS child"):
            return [tuple(x) for x in fks], ["child", "parent"]
        return None
    return respond


# Extra columns some tables need beyond user_id, so the jobs have
# something to read.
EXTRA = {
    "variants": lambda uid, i: {"chrom": "chr1", "pos": 1000 + i, "ref": "A", "alt": "G",
                                "genotype": "0/1", "rsid": f"rs{uid}{i}", "qual": 50.0,
                                "filter": "PASS", "depth": 30, "genotype_quality": 99},
    "genome_sources": lambda uid, i: {"build_out": "GRCh38", "is_primary": True},
    "user_identities": lambda uid, i: {"email": {ME: MY_ALIAS, OTHER: OTHER_EMAIL}[uid]},
    "wiki_pages": lambda uid, i: {"title": f"Page {uid}", "content": f"Notes of {uid}"},
    "daily_diary": lambda uid, i: {"entry_date": "2026-10-01", "content": f"Diary of {uid}"},
    "oauth_tokens": lambda uid, i: {"service": "oura", "access_token": f"oura-secret-{uid}"},
    "oauth_clients": lambda uid, i: {"client_id": f"c{uid}", "client_secret": f"hush-{uid}", "name": "App"},
    "mcp_tokens": lambda uid, i: {"client_name": "Claude", "revoked_at": None},
    "oauth_refresh_tokens": lambda uid, i: {"revoked_at": None},
    "medical_documents": lambda uid, i: {"file_path": None},
}


def seed(db: F.FakeDB, tmp: Path) -> dict:
    """Two people with a row in every classified table, and files."""
    n = 0
    for t in sorted(A.BY_USER_ID):
        rows = []
        for uid in (ME, OTHER):
            n += 1
            r = {"id": n, "user_id": uid}
            r.update(EXTRA.get(t, lambda u, i: {})(uid, n))
            rows.append(r)
        db.seed(t, rows)
    db.seed("wiki_images", [{"filename": MY_IMAGE, "user_id": ME}, {"filename": SHARED_IMAGE, "user_id": ME},
                            {"filename": SHARED_IMAGE, "user_id": OTHER}])
    db.seed("oauth_tokens", [{"user_id": ME, "service": "withings", "access_token": "w-secret"}])
    for child, (parent, key) in A.BY_PARENT.items():
        rows = []
        for r in db.rows(parent):
            n += 1
            rows.append({"id": n, key: r["id"], "note": f"child of {r['user_id']}"})
        db.seed(child, rows)
    # HUD-125: the account and its own waitlist row and grants predate the
    # analytics id (legacy: PostHog may hold a person under the address).
    # The alias joined the waitlist after it, so its row has an analytics id
    # of its own and isn't legacy.
    db.seed("users", [{"id": ME, "email": MY_EMAIL, "name": "Pat", "analytics_id": MY_AID,
                       "analytics_id_legacy": True},
                      {"id": OTHER, "email": OTHER_EMAIL, "name": "Sam", "analytics_id": OTHER_AID,
                       "analytics_id_legacy": True}])
    db.seed("waitlist", [{"id": 1, "email": MY_EMAIL, "analytics_id": MY_AID, "analytics_id_legacy": True},
                         {"id": 2, "email": MY_ALIAS, "analytics_id": ALIAS_AID, "analytics_id_legacy": False},
                         {"id": 3, "email": OTHER_EMAIL, "analytics_id": OTHER_AID, "analytics_id_legacy": True}])
    # Revoked grants first, so the by-address lookups below see the live one.
    db.seed("access_grants", [{"id": 4, "email": MY_EMAIL, "revoked_at": "2026-01-02T00:00:00+00:00",
                               "inviter_user_id": None, "analytics_id": MY_AID, "analytics_id_legacy": True},
                              {"id": 5, "email": MY_ALIAS, "revoked_at": "2026-01-03T00:00:00+00:00",
                               "inviter_user_id": None, "analytics_id": ALIAS_AID, "analytics_id_legacy": False},
                              {"id": 1, "email": MY_EMAIL, "revoked_at": None, "inviter_user_id": None,
                               "analytics_id": MY_AID, "analytics_id_legacy": True},
                              {"id": 2, "email": OTHER_EMAIL, "revoked_at": None, "inviter_user_id": ME,
                               "analytics_id": OTHER_AID, "analytics_id_legacy": True}])
    db.seed("invite_codes", [{"id": 1, "code": "MINE", "inviter_user_id": ME, "redeemed_email": OTHER_EMAIL},
                             {"id": 2, "code": "THEIRS", "inviter_user_id": OTHER, "redeemed_email": MY_EMAIL}])
    db.seed("task_projects", [{"id": 1, "owner_id": ME}, {"id": 2, "owner_id": OTHER}])
    db.seed("tasks", [{"id": 1, "project_id": 1, "creator_id": OTHER, "assignee_id": OTHER},   # in my project
                      {"id": 2, "project_id": 2, "creator_id": ME, "assignee_id": OTHER},
                      {"id": 3, "project_id": 2, "creator_id": OTHER, "assignee_id": ME},
                      {"id": 4, "project_id": 2, "creator_id": OTHER, "assignee_id": OTHER}])
    db.seed("task_labels", [{"id": 1, "owner_id": ME}, {"id": 2, "owner_id": OTHER}])
    db.seed("task_label_links", [{"id": 1, "task_id": 4, "label_id": 1}, {"id": 2, "task_id": 4, "label_id": 2},
                                 {"id": 3, "task_id": 2, "label_id": 2}])
    db.seed("task_comments", [{"id": 1, "task_id": 4, "author_id": ME}, {"id": 2, "task_id": 2, "author_id": OTHER},
                              {"id": 3, "task_id": 4, "author_id": OTHER}])
    db.seed("email_outbox", [{"id": 1, "user_id": ME, "to_address": MY_EMAIL, "subject": "s"},
                             {"id": 2, "user_id": None, "to_address": MY_ALIAS.lower(), "subject": "s"},
                             {"id": 3, "user_id": OTHER, "to_address": OTHER_EMAIL, "subject": "s"}])
    db.seed("email_events", [{"id": 1, "outbox_id": 1, "recipient": MY_EMAIL, "type": "delivered",
                              "received_at": "2026-10-01T00:00:00+00:00", "payload": "{}"},
                             {"id": 2, "outbox_id": 3, "recipient": OTHER_EMAIL, "type": "delivered",
                              "received_at": "2026-10-01T00:00:00+00:00", "payload": "{}"}])
    db.seed("email_preferences", [{"id": 1, "user_id": ME, "address": MY_EMAIL, "category": "digest"},
                                  {"id": 2, "user_id": OTHER, "address": OTHER_EMAIL, "category": "digest"}])
    db.seed("email_suppressions", [{"id": 1, "address": MY_EMAIL, "reason": "bounce"}])
    db.seed("account_deletions", [])
    # A table no list knows, holding rows by user_id: the live sweep's case.
    db.seed("mystery_scratch", [{"id": 1, "user_id": ME}, {"id": 2, "user_id": OTHER}])
    # The mcp token the app holds, for the auth check.
    db.seed("mcp_tokens", [{"id": 900001, "user_id": ME, "client_name": "iOS App", "revoked_at": None,
                            "native_app": True},
                           {"id": 900002, "user_id": ME, "client_name": "Claude", "revoked_at": None,
                            "native_app": False},
                           # Named like the app, minted the old way: not the app.
                           {"id": 900003, "user_id": ME, "client_name": "iOS App", "revoked_at": None,
                            "native_app": False}])

    # Files.
    up = Path(os.environ["UPLOAD_DIR"])
    if up.exists():
        shutil.rmtree(up)
    mine = up / A.user_hash(MY_EMAIL)
    alias = up / A.user_hash(MY_ALIAS.lower())
    theirs = up / A.user_hash(OTHER_EMAIL)
    for d in (mine / "medical_documents", mine / "progress_photos", mine / "exports", alias, theirs):
        d.mkdir(parents=True, exist_ok=True)
    (mine / "medical_documents" / "letter.pdf").write_bytes(b"%PDF my letter")
    (mine / "progress_photos" / "front.jpg").write_bytes(b"jpeg")
    (mine / "23andme_raw.txt").write_text("# SYNTHETIC raw array upload\n")
    (mine / "chunked_abc.part").write_bytes(b"half")
    (mine / "exports" / "old.zip").write_bytes(b"zip")
    (alias / "from-the-other-address.txt").write_text("alias file")
    (theirs / "sam.pdf").write_bytes(b"%PDF sam")
    wiki = Path(os.environ["WIKI_IMAGES_DIR"])
    wiki.mkdir(parents=True, exist_ok=True)
    (wiki / MY_IMAGE).write_bytes(b"png mine")
    (wiki / SHARED_IMAGE).write_bytes(b"png shared")
    outside = tmp / "outside.txt"
    outside.write_text("not under the upload root")
    # Row-referenced files: one inside my dir, one outside the root.
    for r in db.committed["medical_documents"].rows:
        if r["user_id"] == ME:
            r["file_path"] = str(mine / "medical_documents" / "letter.pdf")
    for r in db.committed["progress_photos"].rows:
        if r["user_id"] == ME:
            r["file_path"] = str(mine / "progress_photos" / "front.jpg")
    for r in db.committed["upload_jobs"].rows:
        if r["user_id"] == ME:
            r["file_path"] = str(mine / "23andme_raw.txt")     # a raw array upload
    db.seed("genome_reads", [{"id": 9999, "user_id": ME, "path": str(outside)}])
    # Ended sessions: kept through deletion, they keep old cookies dead.
    db.seed("revoked_sessions", [{"id": 1, "jti": "old-jti", "user_id": ME, "expires_at": "2099-01-01"}])
    # Script-made backup copies, keyed by the copied row's id (P1).
    copies = [{"id": r["id"], "value": r["note"]} for r in db.rows("blood_test_results")]
    db.seed("blood_test_results_backup_hud28", copies)
    db.seed("blood_test_results_backup_hud81", copies)
    # And one nobody has classified.
    db.seed("lab_results_backup_adhoc", [{"id": 1, "value": "5.1"}])
    db.working = __import__("copy").deepcopy(db.committed)
    return {"mine": mine, "alias": alias, "theirs": theirs, "outside": outside, "wiki": wiki}


def fresh(fks=()):
    db = F.FakeDB(responder=catalog_responder(fks))
    paths = seed(db, TMP)
    return db, paths


def factory(db):
    from contextlib import contextmanager

    @contextmanager
    def get_conn():
        c = Conn(db)
        try:
            yield c
        finally:
            db.rollback()       # like returning a pooled connection
    return get_conn


class Recorder:
    def __init__(self, fail_tenant=False, fail_views=False):
        self.calls = []
        self.fail_tenant = fail_tenant
        self.fail_views = fail_views

    def effects(self):
        return A.Effects(
            revoke_provider=lambda s, tok: (self.calls.append(("revoke", s, tok)),
                                            "revoked" if s == "oura" else "manual")[1],
            disconnect_tenant=lambda uid: (self.calls.append(("tenant", uid)),
                                           "error" if self.fail_tenant else "removed")[1],
            drop_reader_role=lambda uid: (self.calls.append(("role", uid)), "dropped")[1],
            delete_analytics_person=lambda d: (self.calls.append(("analytics", d)), "not_configured")[1],
            # All three genome views, one of them failing when asked: a
            # deletion must fail if ANY view didn't rebuild (QA Q9).
            refresh_views=lambda: (self.calls.append(("views",)),
                                   {"variant_density_1mb": 0.1,
                                    "user_clinvar_variants": None if self.fail_views else 0.2,
                                    "genome_clinvar_hits": 0.3})[1],
            alert=lambda m: self.calls.append(("alert", m)),
        )


OWNER_COLS = ("user_id", "owner_id", "creator_id", "assignee_id", "author_id", "inviter_user_id")


def leftovers(db) -> list:
    """Anything of mine still anywhere: a row naming my id in an owner
    column, a row holding one of my addresses, a child of a row of mine."""
    mine_addr = {MY_EMAIL, MY_ALIAS.lower()}
    found = []
    for t in db.tables():
        if t in A.KEPT or t == "lab_results_backup_adhoc":
            continue
        for r in db.rows(t):
            if t == "email_outbox" and r.get("kind") == "account_deleted":
                continue      # the notice that it's done: the one email record left
            if t == "users" and r.get("id") == ME:
                found.append((t, "id"))
            for c in OWNER_COLS:
                if r.get(c) == ME:
                    found.append((t, c))
            for c, v in r.items():
                if isinstance(v, str) and v.lower() in mine_addr:
                    found.append((t, c))
                if isinstance(v, str) and ("child of 7" == v):
                    found.append((t, c))
    return found


def test_export_is_everything_and_only_that():
    db, paths = fresh()
    buf = io.BytesIO()
    conn = Conn(db)
    manifest = A.write_export(conn, ME, buf)
    zf = zipfile.ZipFile(io.BytesIO(buf.getvalue()))
    names = set(zf.namelist())

    def table(name):
        with zf.open(f"tables/{name}.csv") as fh:
            return list(csv.DictReader(io.TextIOWrapper(fh, "utf-8")))

    expected = (set(A.BY_USER_ID) - set(A.NOT_EXPORTED)) | {"mystery_scratch"}
    missing = sorted(t for t in expected if f"tables/{t}.csv" not in names)
    check("every owned table is in the archive", not missing, ", ".join(missing))
    leaked = []
    for t in expected:
        if f"tables/{t}.csv" in names:
            for r in table(t):
                if r.get("user_id") not in (str(ME), None):
                    leaked.append(t)
    check("every owned table holds only the person's rows", not leaked, ", ".join(sorted(set(leaked))))
    for child in A.BY_PARENT:
        if child in A.NOT_EXPORTED:
            check(f"{child} (credentials) is not in the archive", f"tables/{child}.csv" not in names)
            continue
        rows = table(child)
        check(f"{child} is exported through its parent, only the person's",
              rows and all(r["note"] == f"child of {ME}" for r in rows), str(rows[:2]))
    for t in A.NOT_EXPORTED:
        check(f"{t} is not in the archive", f"tables/{t}.csv" not in names)
    check("the manifest names what was left out and why",
          manifest["not_exported"].get("oauth_tokens") == A.NOT_EXPORTED["oauth_tokens"])
    clients = table("oauth_clients")
    check("secret columns are stripped", clients and "client_secret" not in clients[0], str(clients))
    raw = buf.getvalue()
    check("no credential value anywhere in the archive",
          b"oura-secret" not in raw and b"hush-" not in raw
          and not any(b"secret" in zf.read(n) for n in names if n.startswith("tables/")))
    check("the account row is exported", table("users")[0]["email"] == MY_EMAIL)
    check("waitlist rows for both addresses", sorted(r["email"] for r in table("waitlist")) == sorted([MY_EMAIL, MY_ALIAS]))
    check("the email I was sent", sorted(r["id"] for r in table("email_outbox")) == ["1", "2"])
    check("tasks I created, projects and labels I own",
          [r["id"] for r in table("tasks")] == ["2"] and [r["id"] for r in table("task_projects")] == ["1"]
          and [r["id"] for r in table("task_labels")] == ["1"] and [r["id"] for r in table("task_comments")] == ["1"])
    check("the unclassified table is exported and named", "mystery_scratch" in manifest["unregistered_tables"])

    vcf = gzip.decompress(zf.read("genome/variants.vcf.gz")).decode().splitlines()
    body = [l for l in vcf if not l.startswith("#")]
    check("the genome is a VCF", vcf[0] == "##fileformat=VCFv4.2" and "##reference=GRCh38" in vcf
          and any(l.startswith("#CHROM\tPOS\tID\tREF\tALT") for l in vcf))
    check("with the person's calls only", len(body) == 1 and body[0].split("\t")[2].startswith(f"rs{ME}")
          and body[0].endswith("0/1:30:99"), str(body))
    check("the manifest counts the VCF", manifest["genome"]["records"] == 1)
    check("wiki pages as Markdown", any(n.startswith("wiki/") and zf.read(n).startswith(b"# Page 7") for n in names))
    check("journal entries as Markdown", zf.read("journal/2026-10-01.md").startswith(b"Diary of 7"))
    for want in ("files/medical_documents/letter.pdf", "files/progress_photos/front.jpg",
                 "files/23andme_raw.txt", f"files/wiki-images/{MY_IMAGE}", f"files/wiki-images/{SHARED_IMAGE}"):
        check(f"original file {want}", want in names)
    check("only files a row points at: not a folder's other contents (S3)",
          not any("chunked_" in n or n.startswith("files/exports/") or "from-the-other-address" in n
                  for n in names), str(sorted(n for n in names if n.startswith("files/"))))
    check("email events reduced to type and time",
          [sorted(r) for r in table("email_events")] == [["received_at", "type"]], str(table("email_events")))
    from backend.services.mail.render import reply_to_address
    home = manifest["not_exported"].get("claude_home", "")
    check("the Claude home: counsel's line, with the policy's contact",
          "Not included here. Ask us and we'll send it within one month" in home
          and home.endswith(reply_to_address()), home)
    src = (ROOT / "backend" / "services" / "account_data.py").read_text()
    check("no personal address written into the copy", "alice@example.com" not in src)
    check("a data dictionary line for every table in the archive",
          all(manifest["dictionary"].get(t) for t in manifest["tables"]))
    exportable = (set(A.BY_USER_ID) | set(A.BY_PARENT) | set(A.SPECIAL) | {"email_suppressions"}) \
        - set(A.NOT_EXPORTED)
    undescribed = sorted(t for t in exportable if A.describe(t) == A.UNDESCRIBED)
    check("every exportable table is described in the dictionary", not undescribed, ", ".join(undescribed))
    check("and the conventions", "user_id" in manifest["conventions"])
    check("not the other person's file, nor one outside the root",
          not any(n.endswith("sam.pdf") or n.endswith("outside.txt") for n in names))
    check("a README and a manifest", "README.txt" in names and "manifest.json" in names)


def test_export_job_streams_once_and_expires():
    db, paths = fresh()
    from backend.services.mail import outbox
    saved = outbox.kick_after_commit
    outbox.kick_after_commit = lambda: None
    try:
        get_conn = factory(db)
        with get_conn() as c:
            eid = A.start_export(c, ME)
            again = A.start_export(c, ME)
        check("one export at a time", eid == again)
        A.run_export(get_conn, eid)
    finally:
        outbox.kick_after_commit = saved
    row = [r for r in db.rows("account_exports") if r["id"] == eid][0]
    check("the job is ready", row["status"] == "ready", str(row))
    p = Path(row["path"])
    check("the archive is in the person's upload dir", p.parent == paths["mine"] / "exports", str(p))
    check("readable by the server only (0600)", stat.S_IMODE(p.stat().st_mode) == 0o600, oct(p.stat().st_mode))
    check("its directory is 0700", stat.S_IMODE(p.parent.stat().st_mode) == 0o700)
    notices = [r for r in db.rows("email_outbox") if r.get("kind") == "export_ready"]
    check("an export-ready notice is queued, in the same commit", len(notices) == 1, str(notices))
    if notices:
        n = notices[0]
        check("the notice carries no data", "letter" not in (n["text"] + n["html"]) and n["to_address"] == MY_EMAIL)
    with Conn(db) as c:
        check("the status says ready", A.export_status(c, ME, eid)["status"] == "ready")
        check("someone else can't see it", A.export_status(c, OTHER, eid) is None)
        check("someone else can't claim it", A.claim_download(c, OTHER, eid) is None)
        got = A.claim_download(c, ME, eid)
        check("the owner gets it once", got == p)
        check("and only once", A.claim_download(c, ME, eid) is None)
        A.sweep_exports(c)
        check("a just-claimed archive is left for its download", p.exists())
    for r in db.committed["account_exports"].rows:
        if r["id"] == eid:
            r["downloaded_at"] = "2020-01-01T00:00:00+00:00"
    db.working = __import__("copy").deepcopy(db.committed)
    with Conn(db) as c:
        A.sweep_exports(c)
    check("an archive a cut-short download left behind is swept", not p.exists())

    # Expiry: a ready archive past its time is removed by the sweep.
    db2, _ = fresh()
    get_conn = factory(db2)
    from backend.services.mail import outbox as ob
    ob.kick_after_commit, saved = (lambda: None), ob.kick_after_commit
    try:
        with get_conn() as c:
            eid2 = A.start_export(c, ME)
        A.run_export(get_conn, eid2, notify=False)
    finally:
        ob.kick_after_commit = saved
    for r in db2.committed["account_exports"].rows:
        if r["id"] == eid2:
            r["expires_at"] = "2020-01-01T00:00:00+00:00"
            path2 = Path(r["path"])
    db2.working = __import__("copy").deepcopy(db2.committed)
    with Conn(db2) as c:
        A.sweep_exports(c)
    check("an expired archive is deleted", not path2.exists())
    check("and marked expired", [r for r in db2.rows("account_exports") if r["id"] == eid2][0]["status"] == "expired")
    # A crashed job: running at startup.
    db2.seed("account_exports", [{"id": "777777", "user_id": ME, "status": "running",
                                  "path": str(paths["mine"] / "exports" / "crashed.zip")}])
    with Conn(db2) as c:
        A.sweep_exports(c)
        check("a running job is left alone outside startup",
              [r for r in db2.rows("account_exports", committed=False) if r["id"] == "777777"][0]["status"] == "running")
        A.sweep_exports(c, startup=True)
    check("at startup a job a restart interrupted is failed",
          [r for r in db2.rows("account_exports") if r["id"] == "777777"][0]["status"] == "failed")


def test_deletion_leaves_nothing():
    fks = [("food_log", "nutrition_imports"), ("chat_messages", "chat_conversations"),
           ("nutrition_import_days", "nutrition_imports")]
    db, paths = fresh(fks)
    before_other = {t: [r for r in db.rows(t) if r.get("user_id") == OTHER] for t in db.tables()}
    get_conn = factory(db)
    rec = Recorder()
    with get_conn() as c:
        did = A.request_deletion(c, ME)
        check("a second request returns the open deletion", A.request_deletion(c, ME) == did)

    # Phase one: every door shut, nothing deleted yet.
    grants = {r["email"]: r for r in db.rows("access_grants")}
    check("the access grant is revoked at once", grants[MY_EMAIL]["revoked_at"] is not None)
    check("someone else's grant is not", grants[OTHER_EMAIL]["revoked_at"] is None)
    check("bearer tokens are revoked at once",
          all(r["revoked_at"] for r in db.rows("mcp_tokens") if r["user_id"] == ME)
          and not any(r["revoked_at"] for r in db.rows("mcp_tokens") if r["user_id"] == OTHER))
    check("OAuth consents are gone at once", not [r for r in db.rows("oauth_client_consents") if r["user_id"] == ME])
    check("the data is still there until the job runs", any(r["user_id"] == ME for r in db.rows("variants")))

    steps = A.run_deletion(get_conn, did, rec.effects())
    left = leftovers(db)
    check("nothing of the person is left in any table", not left, str(sorted(set(left))[:20]))
    for t, rows in before_other.items():
        if t in ("access_grants",):
            continue
        now = [r for r in db.rows(t) if r.get("user_id") == OTHER]
        if t == "email_outbox":
            continue
        check(f"{t}: the other person's rows are untouched", now == rows, f"{rows} -> {now}")
    check("the other person's account row stays", [r["id"] for r in db.rows("users")] == [OTHER])
    check("children of the other person's rows stay",
          all(any(r.get("note") == f"child of {OTHER}" for r in db.rows(c)) for c in A.BY_PARENT))
    check("a task assigned to me by someone else stays, unassigned",
          [r for r in db.rows("tasks") if r["id"] == 3][0]["assignee_id"] is None)
    check("tasks in my project go, theirs stay", sorted(r["id"] for r in db.rows("tasks")) == [3, 4])
    check("my label's links go, theirs stay", sorted(r["id"] for r in db.rows("task_label_links")) == [2])
    check("my comments go, theirs on their tasks stay", sorted(r["id"] for r in db.rows("task_comments")) == [3])
    check("an invite I redeemed no longer names me",
          [r for r in db.rows("invite_codes") if r["code"] == "THEIRS"][0]["redeemed_email"] is None)
    check("codes I minted are gone", not [r for r in db.rows("invite_codes") if r["code"] == "MINE"])
    check("a grant I issued keeps the grantee, loses me",
          [r for r in db.rows("access_grants") if r["email"] == OTHER_EMAIL][0]["inviter_user_id"] is None)
    check("the do-not-email list keeps the address (the stated exception)",
          [r["address"] for r in db.rows("email_suppressions")] == [MY_EMAIL])
    check("email records to both addresses are gone",
          sorted(r["id"] for r in db.rows("email_outbox") if r.get("kind") != "account_deleted") == [3]
          and [r["id"] for r in db.rows("email_events")] == [2])
    notice = [r for r in db.rows("email_outbox") if r.get("kind") == "account_deleted"]
    check("an account-deleted notice is queued, to the account's address, with no user id",
          len(notice) == 1 and notice[0]["to_address"] == MY_EMAIL and notice[0]["user_id"] is None
          and steps["notice"] == "queued", str(notice))
    if notice:
        check("the notice says nothing about the data", all(w not in (notice[0]["text"] + notice[0]["html"]).lower()
                                                           for w in ("genome", "blood", "variant", "mood")))
    check("revoked sessions are kept, so old cookies stay dead (S2)",
          [r["jti"] for r in db.rows("revoked_sessions")] == ["old-jti"])
    check("an unclassified live table is alerted on, owner column or not (P1)",
          steps["unclassified_tables"] == ["lab_results_backup_adhoc", "mystery_scratch"]
          and any(c[0] == "alert" and "lab_results_backup_adhoc" in c[1] for c in rec.calls),
          str(steps["unclassified_tables"]))
    for copy_ in A.COPIES:
        rows = db.rows(copy_)
        check(f"{copy_}: my copied rows are gone, theirs stay",
              rows and all(r["value"] == f"child of {OTHER}" for r in rows), str(rows))
    check("the record keeps a total, not per-table counts (P2)",
          set(steps["db"]) == {"rows", "unregistered"} and steps["db"]["rows"] > 100
          and "mood_phq9_responses" not in json.dumps(steps), str(steps["db"]))
    check("provider outcomes are counts, not which providers",
          steps["providers"] == {"manual": 1, "revoked": 1}, str(steps["providers"]))
    check("the unclassified table was erased too, and named",
          not [r for r in db.rows("mystery_scratch") if r["user_id"] == ME]
          and steps["db"]["unregistered"] == ["mystery_scratch"])

    # Children before parents, by the live foreign keys.
    order = [w.table for w in db.writes if w.op == "delete" and w.before]
    check("a referencing table is deleted before the table it references",
          order.index("food_log") < order.index("nutrition_imports")
          and order.index("nutrition_import_days") < order.index("nutrition_imports"), str(order[:12]))
    check("the account row goes last", order[-1] == "users" or order.index("users") > order.index("variants"))

    # Files.
    check("the upload folder is gone (uploads, the raw array file, exports)", not paths["mine"].exists())
    check("so is the other address's dir", not paths["alias"].exists())
    check("the other person's files stay", (paths["theirs"] / "sam.pdf").exists())
    check("my wiki image is gone", not (paths["wiki"] / MY_IMAGE).exists())
    check("a wiki image someone else also uses stays", (paths["wiki"] / SHARED_IMAGE).exists())
    check("a referenced file outside the upload root is left and counted",
          paths["outside"].exists() and steps["files"]["outside_root"] == 1)

    # Everything outside the database.
    check("Oura's grant is revoked with the provider", ("revoke", "oura", f"oura-secret-{ME}") in rec.calls)
    check("Withings has no revoke API: manual", ("revoke", "withings", "w-secret") in rec.calls)
    check("the per-person Claude home is removed", ("tenant", ME) in rec.calls and steps["tenant"] == "removed")
    check("the SQL reader role is dropped", ("role", ME) in rec.calls and steps["reader_role"] == "dropped")
    check("the analytics person, by every analytics id of mine, and by address only where a row predates "
          "HUD-125 (my account's address, not the alias that joined after)",
          {c[1] for c in rec.calls if c[0] == "analytics"} == {MY_AID, ALIAS_AID, MY_EMAIL},
          str([c for c in rec.calls if c[0] == "analytics"]))
    mine = {MY_EMAIL, MY_ALIAS.lower()}
    check("every access grant for my addresses is gone, revoked ones included",
          not [r for r in db.rows("access_grants") if (r.get("email") or "").lower() in mine])
    check("someone else's grant stays", [r["id"] for r in db.rows("access_grants")] == [2])
    check("no row anywhere still holds one of my analytics ids, so a new account at my address "
          "can't inherit one",
          not [(t, r) for t in db.tables() for r in db.rows(t)
               if t != "account_deletions" and {MY_AID, ALIAS_AID} & {v for v in r.values() if isinstance(v, str)}])
    check("never someone else's analytics id", ("analytics", OTHER_AID) not in rec.calls)
    check("the genome views are refreshed", ("views",) in rec.calls)
    d = [r for r in db.rows("account_deletions") if r["id"] == did][0]
    check("the deletion is done", d["status"] == "done", str(d))
    check("and keeps no address or path", d["context"] is None
          and MY_EMAIL not in json.dumps(A._json(d["steps"])) and "uploads" not in json.dumps(A._json(d["steps"])))
    check("running it again changes nothing", A.run_deletion(get_conn, did, rec.effects()) == A._json(d["steps"]))


def test_an_account_from_after_hud125_sends_posthog_no_address():
    """HUD-125 privacy review: the deletion asks PostHog by address only for
    rows from before the analytics id. An account, waitlist row and grants
    made after it are deleted by analytics id alone."""
    import copy
    db, _ = fresh()
    for t in ("users", "waitlist", "access_grants"):
        for r in db.committed[t].rows:
            r["analytics_id_legacy"] = False
    db.working = copy.deepcopy(db.committed)
    get_conn = factory(db)
    rec = Recorder()
    with get_conn() as c:
        did = A.request_deletion(c, ME)
    A.run_deletion(get_conn, did, rec.effects())
    keys = {c[1] for c in rec.calls if c[0] == "analytics"}
    check("deleted by analytics id only", keys == {MY_AID, ALIAS_AID}, str(keys))
    check("no address sent to PostHog", not any("@" in k for k in keys))


def test_a_failed_erase_commits_nothing_and_resumes():
    db, paths = fresh()
    get_conn = factory(db)
    with get_conn() as c:
        did = A.request_deletion(c, ME)
    rec = Recorder()
    eff = rec.effects()
    real = eff.revoke_provider

    def fail_soon(s, tok):
        db.fail_at_write = db._write_n + 4     # the context write, then a few deletes in
        return real(s, tok)
    eff.revoke_provider = fail_soon
    try:
        A.run_deletion(get_conn, did, eff)
        check("an injected failure surfaces", False)
    except F.InjectedFailure:
        check("an injected failure surfaces", True)
    db.fail_at_write = None
    check("no row was deleted", any(r["user_id"] == ME for r in db.rows("variants"))
          and any(r["id"] == ME for r in db.rows("users")))
    check("the deletion is marked failed", [r for r in db.rows("account_deletions") if r["id"] == did][0]["status"] == "failed")
    check("files are untouched", paths["mine"].exists())

    # Resume: a later run (startup) finishes it. A tenant that can't be
    # removed leaves it failed, with the rows gone, and the next run
    # finishes only what's left.
    rec2 = Recorder(fail_tenant=True)
    A.resume_open_deletions(get_conn, rec2.effects())
    d = [r for r in db.rows("account_deletions") if r["id"] == did][0]
    check("rows are gone even though the tenant step failed", not leftovers(db), str(leftovers(db)[:5]))
    check("the deletion stays failed, naming the step", d["status"] == "failed" and "tenant" in (d["error"] or ""))
    check("and keeps what it needs to finish", A._json(d["context"]) and A._json(d["context"]).get("addresses"))
    rec3 = Recorder()
    A.resume_open_deletions(get_conn, rec3.effects())
    d = [r for r in db.rows("account_deletions") if r["id"] == did][0]
    check("the next run finishes it", d["status"] == "done" and d["context"] is None, str(d))
    check("without redoing the erase or the files",
          not any(c[0] == "revoke" for c in rec3.calls) and ("tenant", ME) in rec3.calls)


def test_who_may_ask():
    from fastapi import HTTPException
    from fastapi.security import HTTPAuthorizationCredentials
    from backend.auth.dependencies import User
    from backend.auth import token_manager as TM
    from backend.routers import account as R

    db, _ = fresh()
    saved_db, saved_decode, saved_rev = R.get_db_context, TM.token_manager.decode_token, \
        TM.token_manager.session_is_revoked
    from contextlib import contextmanager

    @contextmanager
    def ctx():
        yield Conn(db)

    class P:
        def __init__(self, kind, jti, email=MY_EMAIL):
            self.token_type, self.jti, self.email = kind, jti, email

    tokens = {"app": P("mcp", "900001"), "claude": P("mcp", "900002"), "named-app": P("mcp", "900003"), "oauth": P("mcp", None),
              "cookie": P("session", "s1"), "other-cookie": P("session", "s2", OTHER_EMAIL)}
    R.get_db_context = ctx
    TM.token_manager.decode_token = lambda t: tokens.get(t)
    TM.token_manager.session_is_revoked = lambda j: False
    me = User(email=MY_EMAIL, name="Pat", picture="", user_id=ME, login_email=MY_EMAIL)

    def allowed(cookie=None, bearer=None):
        creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials=bearer) if bearer else None
        try:
            asyncio.run(R.require_account_owner(me, cookie, creds))
            return True
        except HTTPException as e:
            assert e.status_code == 403
            return False
    try:
        check("the web session may", allowed(cookie="cookie"))
        check("the iOS app's own token may", allowed(bearer="app"))
        check("a Claude connector token may not", not allowed(bearer="claude"))
        check("a token merely named \"iOS App\" may not (S1)", not allowed(bearer="named-app"))
        check("an OAuth client access token may not", not allowed(bearer="oauth"))
        check("a cookie for someone else doesn't count", not allowed(cookie="other-cookie", bearer="claude"))
        # Typed confirmation.
        try:
            R.delete_account(R.DeleteRequest(confirm="pat@exampel.com"), None, None, me)
            check("a mistyped address refuses", False)
        except HTTPException as e:
            check("a mistyped address refuses", e.status_code == 400)
        check("nothing was recorded for a refusal", not db.rows("account_deletions"))
    finally:
        R.get_db_context = saved_db
        TM.token_manager.decode_token = saved_decode
        TM.token_manager.session_is_revoked = saved_rev


def test_posthog_delete_without_a_key_is_a_logged_no_op():
    from backend.services import analytics
    saved = {k: os.environ.pop(k, None) for k in ("POSTHOG_PERSONAL_API_KEY", "POSTHOG_PROJECT_ID")}
    try:
        class Boom:
            def __getattr__(self, n):
                raise AssertionError("no request without a key")
        check("no key: not_configured, and no request", analytics.delete_person(MY_EMAIL, client=Boom()) == "not_configured")
        os.environ["POSTHOG_PERSONAL_API_KEY"], os.environ["POSTHOG_PROJECT_ID"] = "phx_test", "42"
        calls = []

        class Res:
            def __init__(self, code, body=None):
                self.status_code, self._b = code, body or {}

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise RuntimeError(self.status_code)

            def json(self):
                return self._b

        class Client:
            def get(self, url, **kw):
                calls.append(("get", url, kw["params"]))
                return Res(200, {"results": [{"id": "p-uuid"}]})

            def delete(self, url, **kw):
                calls.append(("delete", url, kw["params"]))
                return Res(204)
        check("with a key: deleted", analytics.delete_person("Pat@Example.com", client=Client()) == "deleted")
        check("looked up by the lowercased distinct id, deleted with events",
              calls[0][2] == {"distinct_id": MY_EMAIL} and calls[1][1].endswith("/persons/p-uuid/")
              and calls[1][2] == {"delete_events": "true"}, str(calls))
    finally:
        for k, v in saved.items():
            os.environ.pop(k, None)
            if v is not None:
                os.environ[k] = v


def test_the_job_tables_are_denied_to_the_sql_tool():
    lists = sql_tool_lists()
    check("account_exports and account_deletions are denied",
          {"account_exports", "account_deletions"} <= lists["denied"])


# ─── Review fixes (security S1–S4, privacy P1–P2 and the should-fixes) ──


def test_s1_a_token_cannot_mint_an_app_token():
    from fastapi import HTTPException
    from backend.auth import token_manager as TM
    from backend.auth.dependencies import User
    from backend.routers import auth as AUTH

    me = User(email=MY_EMAIL, name="Pat", picture="", user_id=ME, login_email=MY_EMAIL)

    class Req:
        def __init__(self, cookies):
            self.cookies = cookies

    class P:
        def __init__(self, kind, email=MY_EMAIL):
            self.token_type, self.email, self.jti = kind, email, "j"
    minted = []
    saved = (TM.token_manager.decode_token, TM.token_manager.create_mcp_token,
             TM.token_manager.session_is_revoked)
    TM.token_manager.decode_token = lambda t: {"cookie": P("session"), "bearer": P("mcp")}.get(t)
    TM.token_manager.session_is_revoked = lambda j: False
    TM.token_manager.create_mcp_token = lambda **kw: (minted.append(kw), ("tok", "id"))[1]
    from backend.auth.config import auth_config

    def call(cookies, name=None):
        try:
            asyncio.run(AUTH.create_mcp_token(Req(cookies), me, name))
            return 200
        except HTTPException as e:
            return e.status_code
    try:
        check("a bearer token can't mint a token", call({}) == 403)
        check("nor a cookie that isn't a session", call({auth_config.cookie_name: "bearer"}) == 403)
        check("the reserved app names are refused",
              call({auth_config.cookie_name: "cookie"}, "iOS App") == 400
              and call({auth_config.cookie_name: "cookie"}, " mobile app ") == 400)
        check("the web session can mint one, never marked as the app",
              call({auth_config.cookie_name: "cookie"}, "My laptop") == 200
              and minted and not minted[-1].get("native_app"))
    finally:
        TM.token_manager.decode_token, TM.token_manager.create_mcp_token, \
            TM.token_manager.session_is_revoked = saved
    src = (ROOT / "backend" / "routers" / "auth.py").read_text()
    # One native sign-in route since HUD-105 retired /mobile/token, which
    # now mints nothing (auth/test_signin_gate.py).
    check("the native sign-in route marks its token", src.count("native_app=True") == 1
          and src.index("native_app=True") > src.index("def mobile_redeem"))
    tenants = (ROOT / "backend" / "services" / "claude_tenants.py").read_text()
    check("per-run tenant tokens are not marked", "native_app" not in tenants)
    check("m174 adds the column", "native_app BOOLEAN NOT NULL DEFAULT FALSE" in
          (ROOT / "backend" / "migrations" / "m174_mcp_tokens_native_app.py").read_text())


def test_s2_old_credentials_stay_dead():
    from datetime import datetime, timedelta, timezone
    from backend.auth import dependencies as dep
    from backend.auth import token_manager as TM
    from backend.auth.dependencies import User

    # A bearer token whose row is gone is no token.
    db = F.FakeDB()
    db.seed("mcp_tokens", [{"id": 1, "user_id": ME, "revoked_at": None}])
    from contextlib import contextmanager

    @contextmanager
    def ctx():
        yield F.FakeAppConn(db)

    class P:
        token_type = "mcp"

        def __init__(self, jti):
            self.jti = jti
    saved = (TM.get_db_context, TM.token_manager.decode_token)
    TM.get_db_context = ctx
    TM.token_manager.decode_token = lambda t: P(t)
    try:
        check("a token with its row is valid", TM.token_manager.validate_mcp_token("1") is not None)
        check("a token whose row was deleted is refused", TM.token_manager.validate_mcp_token("2") is None)
    finally:
        TM.get_db_context, TM.token_manager.decode_token = saved

    # A credential issued before the account at its address existed.
    created = datetime(2026, 10, 10, 12, 0, tzinfo=timezone.utc)
    new = User(email=MY_EMAIL, name="", picture="", user_id=99, account_created_at=created)
    check("issued before the account: refused",
          dep.issued_before_account(created - timedelta(days=3), new))
    check("issued after it: fine", not dep.issued_before_account(created + timedelta(seconds=5), new))
    check("a little clock skew is tolerated", not dep.issued_before_account(created - timedelta(seconds=30), new))
    check("a naive created_at is read in the database's zone",
          dep._aware(datetime(2026, 10, 10, 13, 0), "Europe/London") == created)

    class S:
        token_type, jti, email, name, picture = "session", "j", MY_EMAIL, "", ""
        iat = created - timedelta(days=3)

    async def fake_resolve(email, name="", picture=""):
        return new

    async def fake_admit(u):
        return u
    saved2 = (dep.token_manager.decode_token, dep.token_manager.session_is_revoked, dep._resolve, dep._admit)
    dep.token_manager.decode_token = lambda t: S()
    dep.token_manager.session_is_revoked = lambda j: False
    dep._resolve, dep._admit = fake_resolve, fake_admit
    try:
        check("a deleted account's cookie doesn't open the new account",
              asyncio.run(dep._session_user("old-cookie")) is None)
        S.iat = created + timedelta(minutes=1)
        check("the new account's own cookie does", asyncio.run(dep._session_user("new-cookie")) is new)
    finally:
        (dep.token_manager.decode_token, dep.token_manager.session_is_revoked,
         dep._resolve, dep._admit) = saved2
    main = (ROOT / "backend" / "main.py").read_text()
    body = main[main.index("async def rolling_session_refresh"):]
    body = body[:body.index("response.set_cookie")]
    check("the rolling refresh won't re-issue an old cookie", "issued_before_account" in body)
    check("revocation rows are kept, not erased", "revoked_sessions" in A.KEPT
          and "revoked_sessions" not in A.BY_USER_ID)


def test_s3_a_shared_upload_folder():
    """Two addresses hash to one folder. Deleting one person removes their
    referenced files and leaves the folder; the other's export never picks
    up what the first left there."""
    db, paths = fresh()
    saved = A.user_hash
    A.user_hash = lambda a: "shared00" if a.lower() in (MY_EMAIL, OTHER_EMAIL) else saved(a)
    try:
        shared = Path(os.environ["UPLOAD_DIR"]) / "shared00"
        (shared / "medical_documents").mkdir(parents=True)
        mine = shared / "medical_documents" / "pat.pdf"
        theirs = shared / "medical_documents" / "sam.pdf"
        orphan = shared / "pat-orphan.pdf"
        for f in (mine, theirs, orphan):
            f.write_bytes(b"%PDF")
        for r in db.committed["medical_documents"].rows:
            r["file_path"] = str(mine if r["user_id"] == ME else theirs)
        db.working = __import__("copy").deepcopy(db.committed)
        get_conn = factory(db)
        with get_conn() as c:
            person = A.load_person(c, ME)
            plan = A.plan_files(c, person, A.read_catalog(c))
            check("a shared folder is never removed whole", str(shared) not in plan.dirs)
            did = A.request_deletion(c, ME)
        A.run_deletion(get_conn, did, Recorder().effects())
        check("the person's referenced file is deleted", not mine.exists())
        check("the other person's file stays", theirs.exists())
        buf = io.BytesIO()
        A.write_export(Conn(db), OTHER, buf)
        names = zipfile.ZipFile(io.BytesIO(buf.getvalue())).namelist()
        check("the other's export has their file and not the leftover",
              "files/medical_documents/sam.pdf" in names and not any("orphan" in n or "pat.pdf" in n for n in names),
              str([n for n in names if n.startswith("files/")]))
    finally:
        A.user_hash = saved


def test_folder_names_follow_the_routers():
    """routers/upload.py hashes the address as stored; a mixed-case one has
    its own folder, and deletion finds it."""
    db, paths = fresh()
    for r in db.committed["users"].rows:
        if r["id"] == ME:
            r["email"] = "Pat@Example.com"
    db.working = __import__("copy").deepcopy(db.committed)
    folder = Path(os.environ["UPLOAD_DIR"]) / A.user_hash("Pat@Example.com")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "x.pdf").write_bytes(b"%PDF")
    with Conn(db) as c:
        person = A.load_person(c, ME)
        check("the stored form is a folder candidate", A.user_hash("Pat@Example.com") in person.folder_names())
        check("so is the lowercase form", A.user_hash(MY_EMAIL) in person.folder_names())
        check("and deletion takes it", str(folder) in A.plan_files(c, person, A.read_catalog(c)).dirs)


def test_s4_no_export_outlives_a_deletion():
    db, paths = fresh()
    get_conn = factory(db)
    with get_conn() as c:
        eid = A.start_export(c, ME)
    A.run_export(get_conn, eid, notify=False)
    ready = Path([r for r in db.rows("account_exports") if r["id"] == eid][0]["path"])
    check("an export is ready", ready.exists())
    with get_conn() as c:
        eid2 = A.start_export(c, ME)
        A.request_deletion(c, ME)
    check("asking to delete removes a ready archive", not ready.exists())
    rows = {r["id"]: r for r in db.rows("account_exports")}
    check("and fails the ready and the pending export",
          rows[eid]["status"] == "failed" and rows[eid2]["status"] == "failed" and rows[eid]["path"] is None)
    check("a pending export doesn't run after the request", A.run_export(get_conn, eid2) == {})

    # Deletion asked for while the archive is being written.
    db, paths = fresh()
    get_conn = factory(db)
    with get_conn() as c:
        eid = A.start_export(c, ME)
    real = A.write_export

    def racing(conn, uid, dest, cat=None, by_address=None):
        out = real(conn, uid, dest, cat, by_address=by_address)
        with Conn(db) as other:
            A.request_deletion(other, ME)
        return out
    A.write_export = racing
    try:
        got = A.run_export(get_conn, eid)
    finally:
        A.write_export = real
    row = [r for r in db.rows("account_exports") if r["id"] == eid][0]
    check("an archive finished after the request is thrown away", got == {} and row["status"] == "failed")
    check("no archive is left on disk",
          not list((paths["mine"] / "exports").glob(f"{eid}*")) if paths["mine"].exists() else True)
    check("and no export-ready notice is queued",
          not [r for r in db.rows("email_outbox") if r.get("kind") == "export_ready"])


def test_failed_deletions_are_retried_hourly_with_an_alert():
    db, paths = fresh()
    get_conn = factory(db)
    with get_conn() as c:
        did = A.request_deletion(c, ME)
    with get_conn() as c:
        c.execute("INSERT INTO account_deletions (user_id, status) VALUES (%s, %s)", (OTHER, "pending"))
        c.commit()
    rec = Recorder(fail_tenant=True)
    A.run_deletion(get_conn, did, rec.effects())
    alerts = [c[1] for c in rec.calls if c[0] == "alert"]
    check("an incomplete deletion alerts, by user id only",
          any(f"user {ME}" in a and "tenant" in a for a in alerts)
          and not any(MY_EMAIL in a for a in alerts), str(alerts))
    rec2 = Recorder()
    ids = A.resume_open_deletions(get_conn, rec2.effects(), startup=False)
    check("the hourly pass retries the failed one only", ids == [did], str(ids))
    check("and finishes it", [r for r in db.rows("account_deletions") if r["id"] == did][0]["status"] == "done")
    check("a pending one (its thread may be running) is left to its thread",
          [r for r in db.rows("account_deletions") if r["user_id"] == OTHER][0]["status"] == "pending")
    main = (ROOT / "backend" / "main.py").read_text()
    check("the hourly loop runs it", "resume_open_deletions(get_db_context, startup=startup)" in main
          and "prune_deletion_records" in main)


def test_a_failed_view_refresh_fails_the_deletion():
    """HUD-438 (finding 7): the genome matviews hold the person's rows until
    they rebuild, so a refresh that failed must not let the deletion finish."""
    db, paths = fresh()
    get_conn = factory(db)
    with get_conn() as c:
        did = A.request_deletion(c, ME)
    rec = Recorder(fail_views=True)
    A.run_deletion(get_conn, did, rec.effects())
    row = [r for r in db.rows("account_deletions") if r["id"] == did][0]
    check("one of three genome views failing leaves the deletion failed, not done",
          row["status"] == "failed" and "views" in (row.get("error") or ""), (row["status"], row.get("error")))
    alerts = [c[1] for c in rec.calls if c[0] == "alert"]
    check("and alerts an operator, naming the views step", any("views" in a for a in alerts), str(alerts))
    rec2 = Recorder()
    A.resume_open_deletions(get_conn, rec2.effects(), startup=False)
    check("the retry refreshes the views again", ("views",) in rec2.calls, str(rec2.calls))
    check("and then finishes", [r for r in db.rows("account_deletions") if r["id"] == did][0]["status"] == "done")

    class Raising(Recorder):
        def effects(self):
            e = super().effects()
            e.refresh_views = lambda: (_ for _ in ()).throw(RuntimeError("refresh down"))
            return e
    db, paths = fresh()
    get_conn = factory(db)
    with get_conn() as c:
        did = A.request_deletion(c, ME)
    A.run_deletion(get_conn, did, Raising().effects())
    check("a refresh that raises fails the deletion too",
          [r for r in db.rows("account_deletions") if r["id"] == did][0]["status"] == "failed")


def test_p2_deletion_records_expire_after_three_years():
    from datetime import datetime, timezone
    db = F.FakeDB()
    db.seed("account_deletions", [
        {"id": 1, "user_id": 1, "status": "done", "completed_at": "2022-01-01T00:00:00+00:00"},
        {"id": 2, "user_id": 2, "status": "done", "completed_at": "2026-01-01T00:00:00+00:00"},
        {"id": 3, "user_id": 3, "status": "failed", "completed_at": None}])
    with Conn(db) as c:
        n = A.prune_deletion_records(c, now=datetime(2026, 10, 10, tzinfo=timezone.utc))
    check("records older than 3 years go; recent and open ones stay",
          n == 1 and sorted(r["id"] for r in db.rows("account_deletions")) == [2, 3])


def test_redo_deletions_after_a_restore():
    db, paths = fresh()
    get_conn = factory(db)
    out = A.redo_deletions(get_conn, [ME, 4242], Recorder().effects())
    check("an account a restore brought back is deleted again; a missing one is absent",
          out == {ME: "deleted", 4242: "absent"}, str(out))
    check("and nothing of it is left", not leftovers(db))
    src = (ROOT / "scripts" / "redo-deletions.py").read_text()
    check("the script dry-runs by default and doesn't send the notice twice",
          "--yes" in src and "notify=False" in src)


def test_the_deletion_notice_goes_after_30_days():
    from datetime import datetime, timezone
    db = F.FakeDB()
    db.seed("account_deletions", [{"id": 5, "user_id": 1, "status": "done", "steps": json.dumps({"db": {"rows": 3}})},
                                  {"id": 6, "user_id": 2, "status": "done", "steps": json.dumps({})}])
    db.seed("email_outbox", [
        {"id": 1, "kind": "account_deleted", "dedupe_key": "account_deleted:5", "status": "sent",
         "to_address": MY_EMAIL, "subject": "s", "sent_at": "2026-09-01T00:00:00+00:00",
         "updated_at": "2026-09-01T00:00:00+00:00"},
        {"id": 2, "kind": "account_deleted", "dedupe_key": "account_deleted:6", "status": "suppressed",
         "to_address": OTHER_EMAIL, "subject": "s", "sent_at": None, "updated_at": "2026-09-02T00:00:00+00:00"},
        {"id": 3, "kind": "account_deleted", "dedupe_key": "account_deleted:7", "status": "sent",
         "to_address": "new@example.com", "subject": "s", "sent_at": "2026-10-05T00:00:00+00:00",
         "updated_at": "2026-10-05T00:00:00+00:00"},
        {"id": 4, "kind": "account_deleted", "dedupe_key": "account_deleted:8", "status": "pending",
         "to_address": "queued@example.com", "subject": "s", "sent_at": None,
         "updated_at": "2026-08-01T00:00:00+00:00"},
        {"id": 5, "kind": "waitlist_approved", "dedupe_key": "w", "status": "sent",
         "to_address": "w@example.com", "subject": "s", "sent_at": "2026-08-01T00:00:00+00:00",
         "updated_at": "2026-08-01T00:00:00+00:00"}])
    db.seed("email_events", [{"id": 1, "outbox_id": 1, "recipient": MY_EMAIL, "type": "delivered"}])
    with Conn(db) as c:
        n = A.prune_deletion_notices(c, now=datetime(2026, 10, 10, tzinfo=timezone.utc))
    left = sorted(r["id"] for r in db.rows("email_outbox"))
    check("final notices older than 30 days are deleted, with their events",
          n == 2 and left == [3, 4, 5] and not db.rows("email_events"), str(left))
    steps = {r["id"]: A._json(r["steps"]) for r in db.rows("account_deletions")}
    check("the deletion record keeps whether it went",
          steps[5] == {"db": {"rows": 3}, "notice": "sent"} and steps[6] == {"notice": "suppressed"}, str(steps))
    check("a recent or unsent notice, and other mail, are left to their own rules", left == [3, 4, 5])
    main = (ROOT / "backend" / "main.py").read_text()
    check("the hourly loop prunes them", "prune_deletion_notices" in main)


def test_backup_copies_have_a_drop_date():
    check("every copy table has a drop plan", set(A.COPY_DROP_PLAN) == set(A.COPIES))
    if (ROOT / "docs" / "account-deletion-runbook.md").exists():
        run = (ROOT / "docs" / "account-deletion-runbook.md").read_text()
        for t in A.COPIES:
            check(f"the runbook gives {t} a drop date", t in run and "7 days after" in run)
    db, paths = fresh()
    get_conn = factory(db)
    with get_conn() as c:
        did = A.request_deletion(c, ME)
    steps = A.run_deletion(get_conn, did, Recorder().effects())
    check("a deletion records which copies were present", steps["copies_present"] == sorted(A.COPIES))


def test_file_guard_refuses_an_empty_read():
    """An empty answer would read as 'this folder is all theirs'."""
    import contextlib
    from types import SimpleNamespace

    class Empty:
        def execute(self, *a, **k):
            return SimpleNamespace(fetchall=lambda: [], fetchone=lambda: None, rowcount=0)

    @contextlib.contextmanager
    def conn():
        yield Empty()
    try:
        A.read_file_guard(conn, 5)
        check("an empty guard read refuses to plan files", False)
    except RuntimeError as e:
        check("an empty guard read refuses to plan files", "refusing" in str(e), e)


def _guard_over(users, identities, images):
    """read_file_guard over these three answers, in its query order."""
    import contextlib
    from types import SimpleNamespace
    answers = {"users": users, "user_identities": identities, "wiki_images": images}

    class Narrowed:
        def execute(self, sql, *a, **k):
            rows = answers[sql.split(" FROM ")[1].split()[0]]
            return SimpleNamespace(fetchall=lambda: list(rows), fetchone=lambda: rows[0] if rows else None,
                                   rowcount=len(rows))

    @contextlib.contextmanager
    def conn():
        yield Narrowed()
    return A.read_file_guard(conn, ME)


def test_file_guard_refuses_a_narrowed_read():
    """QA finish-b-rest, finding 2: a policy slip that leaves the guard seeing
    only the person going reads as "nothing here is shared"."""
    me = {"id": ME, "email": MY_EMAIL, "kind": "person"}
    other = {"id": OTHER, "email": OTHER_EMAIL, "kind": "person"}
    for label, users, identities in (
            ("users that show only the person going", [me], []),
            ("users that miss an identity's account", [me, {"id": 1, "email": "team@x.invalid", "kind": "team"}],
             [{"user_id": OTHER, "email": OTHER_EMAIL}])):
        try:
            _guard_over(users, identities, [])
            check(f"the guard refuses {label}", False)
        except RuntimeError as e:
            check(f"the guard refuses {label}", "refusing" in str(e), e)
    g = _guard_over([me, other], [{"user_id": OTHER, "email": OTHER_EMAIL}], [])
    check("a full read still plans", OTHER_EMAIL in g.others)
    # The guard read no images, but the person's own read finds two.
    db, _paths = fresh()
    with Conn(db) as c:
        person = A.load_person(c, ME)
        try:
            A.plan_files(c, person, A.read_catalog(c), guard=g)
            check("a guard that can't see the person's own wiki images refuses", False)
        except RuntimeError as e:
            check("a guard that can't see the person's own wiki images refuses", "wiki image" in str(e), e)
        full = A.FileGuard(set(), {SHARED_IMAGE: {ME, OTHER}, MY_IMAGE: {ME}})
        plan = A.plan_files(c, person, A.read_catalog(c), guard=full)
        check("one that sees them keeps the shared one", sorted(plan.wiki_images) == sorted(
            [(str(A.wiki_images_dir() / MY_IMAGE), False), (str(A.wiki_images_dir() / SHARED_IMAGE), True)]),
            plan.wiki_images)


def test_reader_role_drop_before_m245():
    """QA finish-b-rest, finding 3: a boot whose m245 timed out has no
    hh_admin.drop_reader. The drop takes the pre-m245 path, not an hourly
    "incomplete: reader_role" alert."""
    import contextlib
    from backend import database
    from types import SimpleNamespace
    log = []

    def fake(has_fn, role_exists):
        class C:
            def execute(self, sql, params=None):
                log.append(" ".join(sql.split()))
                if sql.startswith("SELECT to_regprocedure"):
                    row = {"ok": has_fn}
                elif "hh_admin.drop_reader" in sql:
                    row = {"r": "dropped"}
                elif "FROM pg_roles" in sql:
                    row = {"?": 1} if role_exists else None
                else:
                    row = None
                return SimpleNamespace(fetchone=lambda: row, fetchall=lambda: [row] if row else [])

            def commit(self):
                log.append("COMMIT")

        @contextlib.contextmanager
        def ctx():
            yield C()
        return ctx
    saved = database.get_db_context
    try:
        database.get_db_context = fake(False, True)
        out = A._drop_reader_role(ME)
        check("without the function the role is dropped directly", out == "dropped"
              and f"DROP ROLE IF EXISTS hh_reader_{ME}" in log and not any("hh_admin.drop_reader" in q for q in log),
              (out, log))
        log.clear()
        database.get_db_context = fake(False, False)
        check("and a role that isn't there reads absent", A._drop_reader_role(ME) == "absent", log)
        log.clear()
        database.get_db_context = fake(True, True)
        out = A._drop_reader_role(ME)
        check("with it, the function drops it", out == "dropped" and any("hh_admin.drop_reader" in q for q in log)
              and not any(q.startswith("DROP ROLE") for q in log), (out, log))
    finally:
        database.get_db_context = saved


def _run():
    try:
        for name, fn in list(globals().items()):
            if name.startswith("test_") and callable(fn):
                print(f"\n{name}")
                fn()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures[:20])}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
