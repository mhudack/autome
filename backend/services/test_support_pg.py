#!/usr/bin/env python3
"""Support and feedback on a real Postgres (HUD-68).

The flows that only mean something against the real schema, run against a
throwaway database bootstrapped from the code (backend/database.py and every
migration):

  tenancy      person B gets the same "not found" for A's request, message,
               attachment and grant, and for every bad reference (V7, S8, S9)
  operators    without a grant the record is unreadable; with one, exactly
               its scope comes back and each read is logged and shown to the
               person (V1, V2, S6); a genome import never returns variants (S4)
  expiry       a clock moved past expires_at, a revocation and a resolution
               each stop the next read; reopening doesn't restore it (V3)
  APOE         a gated record needs `show` to be referenced; show -> hide
               after granting returns the marker; an AncestryDNA chip import
               is hidden while APOE is (V4, S5)
  limits       the 11th request in a day is refused, on a new connection too,
               and a draft sent from MCP counts (V12, S14); 200 reads (S14)
  drafts       send_feedback saves a draft and sends nothing; a wrong hash,
               an edited row and an expired draft are refused (V9, S12)
  email        both kinds, written in the transaction, deduped, with no
               message text in subject, text or HTML (V8, S15)
  screenshots  0600 in a 0700 folder, owner or operator only (V11, S13)
  deletion     the export holds all six tables and the screenshot; deletion
               leaves no row and no file, and ends the grant at once (V13, S17)
  retention    expired drafts and requests resolved 2+ years ago go (S18)

`SUPPORT_TEST_DATABASE_URL` names a superuser login on a local throwaway
cluster (CI: the `rls` job's postgres service). It creates and drops one
database, `hh_support_test`, and nothing cluster-wide. Unset under
./scripts/test.sh (FULLDNA_TEST_SUITE=1) it reports and exits 0; unset
anywhere else it fails, like test_sql_reader_rls.py.
"""

from __future__ import annotations

import io
import json
import os
import stat
import sys
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "mcp_server"))

URL = os.environ.get("SUPPORT_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs SUPPORT_TEST_DATABASE_URL; run in CI (tests.yml job 'rls')")
        sys.exit(0)
    print("FAIL: SUPPORT_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres; "
          "see the top of this file. (Under ./scripts/test.sh it reports and exits 0.)")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_support_test"
_dsn = parse_dsn(URL)
if _dsn.get("host", "") not in ("localhost", "127.0.0.1", "::1") or \
        _dsn.get("hostaddr") not in (None, "127.0.0.1", "::1"):
    sys.exit("FAIL: SUPPORT_TEST_DATABASE_URL must be a local throwaway cluster.")
for _var in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
    if os.environ.get(_var):
        sys.exit(f"FAIL: {_var} is set; unset it so the URL alone decides where this connects.")
DB_URL = (f"postgresql://{_dsn.get('user', 'postgres')}"
          + (f":{_dsn['password']}" if _dsn.get("password") else "")
          + f"@{_dsn.get('host')}:{_dsn.get('port', '5432')}/{TEST_DB}")

TMP = Path(tempfile.mkdtemp(prefix="support_pg_test_"))
os.environ["DATABASE_URL"] = DB_URL
os.environ.setdefault("JWT_SECRET_KEY", "support-test")
os.environ["UPLOAD_DIR"] = str(TMP / "uploads")
os.environ["WIKI_IMAGES_DIR"] = str(TMP / "uploads" / "wiki-images")
os.environ["EMAIL_KICK"] = "0"
os.environ.pop("FRONTEND_URL", None)
os.environ.pop("EMAIL_SITE_URL", None)
os.environ.pop("POSTHOG_ENABLED", None)

A_ID, B_ID, OP_ID = 1001, 1002, 1003
A_EMAIL, B_EMAIL, OP_EMAIL = "a@support.test", "b@support.test", "op@support.test"
SENTINEL = "SENTINEL-7f3a ferritin 12 not 120 BRCA1 metformin"

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:400]}"))
    if not cond:
        failures.append(name)


def _admin():
    c = psycopg2.connect(URL)
    c.autocommit = True
    return c


def _reset():
    c = _admin()
    c.cursor().execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    c.cursor().execute(f"CREATE DATABASE {TEST_DB}")
    c.close()


def _drop():
    c = _admin()
    c.cursor().execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    c.close()


def _bootstrap():
    import contextlib
    from backend import database
    log = io.StringIO()
    with contextlib.redirect_stdout(log):
        database._get_pool()
    bad = [l for l in log.getvalue().splitlines() if "failed" in l.lower()]
    check("schema and migrations bootstrap", not bad, bad)


def wrapped():
    from backend.database import ConnectionWrapper
    raw = psycopg2.connect(DB_URL)

    class W(ConnectionWrapper):
        def close(self):
            raw.close()
    return W(raw)


@contextmanager
def conn_ctx():
    c = wrapped()
    try:
        yield c
    finally:
        c.close()


def sql(q, params=None, fetch=True):
    c = psycopg2.connect(DB_URL)
    c.autocommit = True
    cur = c.cursor()
    cur.execute(q, params)
    out = cur.fetchall() if fetch and cur.description else None
    c.close()
    return out


def code_of(fn, *a, **kw):
    from backend.services.support import SupportError
    try:
        fn(*a, **kw)
        return None
    except SupportError as e:
        return e.code


# ─── Fixtures ─────────────────────────────────────────────────────────

S = None
REC = None
PUSHES: list = []
EVENTS: list = []
IDS: dict = {}


def _seed():
    for uid, email in ((A_ID, A_EMAIL), (B_ID, B_EMAIL), (OP_ID, OP_EMAIL)):
        sql("INSERT INTO users (id, email) VALUES (%s, %s)", (uid, email), fetch=False)
        sql("INSERT INTO user_identities (user_id, provider, email, is_primary) VALUES (%s, 'google', %s, TRUE)",
            (uid, email), fetch=False)
    for uid in (A_ID, B_ID):
        tag = "a" if uid == A_ID else "b"
        sql("INSERT INTO upload_jobs (id, user_id, job_type, status, filename, file_path, created_at, "
            "file_sha256) VALUES (%s, %s, 'blood_test', 'completed', 'x.pdf', '/secret/path.pdf', now()::text, %s)",
            (f"job-{tag}", uid, f"sha-{tag}"), fetch=False)
        IDS[f"report_{tag}"] = sql("INSERT INTO blood_test_reports (user_id, test_date, lab_name, file_sha256) "
                                   "VALUES (%s, '2026-08-14', 'Lab', %s) RETURNING id", (uid, f"sha-{tag}"))[0][0]
        IDS[f"result_{tag}"] = sql("INSERT INTO blood_test_results (report_id, biomarker_name, value, unit) "
                                   "VALUES (%s, 'Ferritin', 12, 'ug/L') RETURNING id",
                                   (IDS[f"report_{tag}"],))[0][0]
        sql("INSERT INTO blood_test_results (report_id, biomarker_name, value, unit) "
            "VALUES (%s, 'Hemoglobin', 14, 'g/dL')", (IDS[f"report_{tag}"],), fetch=False)
        IDS[f"nut_{tag}"] = sql("INSERT INTO nutrition_imports (user_id, job_id, vendor, status) "
                                "VALUES (%s, %s, 'cronometer', 'done') RETURNING id",
                                (uid, f"job-{tag}"))[0][0]
        IDS[f"food_{tag}"] = sql("INSERT INTO food_log (user_id, log_date, meal, food_name, import_id) "
                                 "VALUES (%s, '2026-08-14', 'lunch', 'oats', %s) RETURNING id",
                                 (uid, IDS[f"nut_{tag}"]))[0][0]
        sql("INSERT INTO food_log (user_id, log_date, meal, food_name, import_id) "
            "VALUES (%s, '2026-08-15', 'lunch', 'rice', %s)", (uid, IDS[f"nut_{tag}"]), fetch=False)
        IDS[f"src_{tag}"] = sql("INSERT INTO genome_sources (user_id, kind, vendor, job_id, counts) "
                                "VALUES (%s, 'wgs_vcf', NULL, %s, '{\"records\": 3}'::jsonb) RETURNING id",
                                (uid, f"job-{tag}"))[0][0]
        IDS[f"var_{tag}"] = sql("INSERT INTO variants (user_id, chrom, pos, ref, alt, genotype, rsid, source_id) "
                                "VALUES (%s, 'chr1', 1000, 'A', 'G', '0/1', 'rs1000', %s) RETURNING id",
                                (uid, IDS[f"src_{tag}"]))[0][0]
        IDS[f"apoe_{tag}"] = sql("INSERT INTO variants (user_id, chrom, pos, ref, alt, genotype, rsid, source_id) "
                                 "VALUES (%s, 'chr19', 44908684, 'T', 'C', '0/1', 'rs429358', %s) RETURNING id",
                                 (uid, IDS[f"src_{tag}"]))[0][0]
        IDS[f"anc_{tag}"] = sql("INSERT INTO genome_sources (user_id, kind, vendor, counts, coverage) "
                                "VALUES (%s, 'array', 'ancestry', '{}'::jsonb, "
                                "'{\"apoe_withheld\": true}'::jsonb) RETURNING id", (uid,))[0][0]
        IDS[f"ancvar_{tag}"] = sql("INSERT INTO variants (user_id, chrom, pos, ref, alt, genotype, rsid, source_id) "
                                   "VALUES (%s, 'chr2', 2000, 'C', 'T', '0/1', 'rs2000', %s) RETURNING id",
                                   (uid, IDS[f"anc_{tag}"]))[0][0]
        IDS[f"workout_{tag}"] = sql("INSERT INTO manual_workouts (user_id, name, start_time) "
                                    "VALUES (%s, 'Run', now()) RETURNING id", (uid,))[0][0]


def _setup_module():
    global S, REC
    from backend.auth.config import auth_config
    auth_config.operators = [OP_EMAIL]
    from backend.services import support as _S
    from backend.services import support_records as _REC
    S, REC = _S, _REC
    S._push = lambda uid, title, body, url: PUSHES.append((uid, title, body, url))
    S._capture = lambda did, ev, props: EVENTS.append((did, ev, props))
    S._kick = lambda: None


def _meta(**kw):
    m = {"app_version": "1.4.2", "app_commit": "fcbe326", "platform": "web",
         "platform_version": "Safari 18.1", "route_template": "/blood-tests/:id"}
    m.update(kw)
    return m


def _new(uid=A_ID, kind="problem", msg=None, entry="menu", table=None, rid=None, **meta):
    with conn_ctx() as c:
        return S.create_request(c, uid, kind, msg or f"{SENTINEL} <b>bold</b>", entry, _meta(**meta),
                                table, rid).id


# ─── Tests ────────────────────────────────────────────────────────────


def test_create_and_metadata():
    for kind, entry in (("problem", "menu"), ("question", "cmdk"), ("idea", "menu"), ("other", "cmdk")):
        rid = _new(kind=kind, entry=entry)
        row = sql("SELECT kind, entry, status FROM support_requests WHERE id = %s", (rid,))[0]
        check(f"{kind} from {entry} stored", row == (kind, entry, "open"), row)
    rid = _new(entry="record", table="blood_test_results", rid=IDS["result_a"],
               route_template="/blood-tests/42?x=1")
    IDS["req_record"] = rid
    row = sql("SELECT app_version, app_commit, platform, platform_version, route_template, ref_table, ref_id "
              "FROM support_requests WHERE id = %s", (rid,))[0]
    check("record reference and exactly the listed fields arrive",
          row == ("1.4.2", "fcbe326", "web", "Safari 18.1", "/blood-tests/:id", "blood_test_results",
                  IDS["result_a"]), row)
    body = sql("SELECT body FROM support_messages WHERE request_id = %s", (rid,))[0][0]
    check("HTML is stripped before it is stored", "<b>" not in body and "bold" in body, body)
    check("a record entry without a reference is refused",
          code_of(lambda: _new(entry="record")) == "no_reference")
    check("'mcp' can't be claimed by a session", code_of(lambda: _new(entry="mcp")) == "bad_entry")
    out = sql("SELECT kind, to_address, dedupe_key, user_id, subject, text, html FROM email_outbox "
              "WHERE dedupe_key = %s", (f"support:new:{rid}",))
    check("operator alert queued in the same transaction", len(out) == 1, out)
    k, to, key, uid, subject, text, html = out[0]
    check("alert goes to OPERATORS, carries the owner's id for forget_address",
          k == "support_request_operator" and to == OP_EMAIL and uid == A_ID)
    check("alert subject is exactly the spec's",
          subject == f"New support request #{rid} from user {A_ID} (Something's wrong)", subject)
    check("alert has no message text", all("SENTINEL" not in x and "ferritin" not in x.lower()
                                            for x in (subject, text, html)))
    check("analytics: support_request_sent with kind and entry only, for the user id (HUD-125)",
          EVENTS[-1] == (A_ID, "support_request_sent", {"kind": "problem", "entry": "record"}), EVENTS[-1])
    pushed = [p for p in PUSHES if p[0] == OP_ID]
    check("operators get the alert as a push, same wording, no text",
          pushed and all("SENTINEL" not in p[2] for p in pushed) and pushed[-1][3] == f"/operator/support/{rid}",
          pushed[-1:])


def test_tenancy_and_references():
    rid = IDS["req_record"]
    with conn_ctx() as c:
        for name, fn in (("thread", lambda: S.get_thread(c, B_ID, rid)),
                         ("reply", lambda: S.add_person_message(c, B_ID, rid, "hi")),
                         ("grant", lambda: S.grant(c, B_ID, rid, "record")),
                         ("revoke", lambda: S.revoke(c, B_ID, rid)),
                         ("attachment", lambda: S.attachment_file(c, rid, 1, B_ID))):
            check(f"B: A's {name} is not_found", code_of(fn) == "not_found")
        check("B's list has none of A's", all(r["id"] != rid for r in S.list_requests(c, B_ID)))
        mine = next(r for r in S.list_requests(c, A_ID) if r["id"] == rid)
        check("the person's list carries a preview of the first message, plain text",
              mine["preview"].startswith("SENTINEL-7f3a") and "<b>" not in mine["preview"], mine["preview"])
        theirs = [r for r in S.list_requests(c, B_ID)]
        check("B's list never shows A's text", all("SENTINEL" not in (r.get("preview") or "") for r in theirs))
        op = next(r for r in S.inbox(c) if r["id"] == rid)
        check("the inbox carries the same preview", op["preview"] == mine["preview"])
        check("a preview is the first message, not a later reply",
              all(r["preview"] is None or not r["preview"].startswith("reply") for r in S.inbox(c)))
        bad = {
            "another person's row": ("food_log", IDS["food_a"]),
            "a missing row": ("food_log", 999999),
            "an unlisted table": ("users", A_ID),
            "a non-integer id": ("food_log", "1 OR 1=1"),
            "a float id": ("food_log", 1.5),
            "someone else's parent row": ("blood_test_results", IDS["result_a"]),
            "a file-path table": ("upload_jobs", "job-a"),
        }
        codes = {n: code_of(lambda t=t, i=i: S.create_request(c, B_ID, "problem", "x", "record", _meta(), t, i))
                 for n, (t, i) in bad.items()}
        check("every bad reference gets the same refusal", set(codes.values()) == {"not_found"}, codes)
        check("the preview refuses the same way",
              code_of(lambda: S.reference_preview(c, B_ID, "food_log", IDS["food_a"])) == "not_found")
        prev = S.reference_preview(c, A_ID, "blood_test_reports", IDS["report_a"])
        check("the person's own preview names the record (en-US date)",
              prev["record_label"] == "this blood test from Aug 14, 2026" and prev["import_available"], prev)
        prev = S.reference_preview(c, A_ID, "blood_test_results", IDS["result_a"])
        check("a result is labeled by its name: 'Ferritin on Aug 14, 2026'",
              prev["record_label"] == "Ferritin on Aug 14, 2026", prev)
        check("an import grant says what the upload holds, with counts",
              prev["import_description"] == "a blood test report, 2 results"
              and prev["import_label"] == "the whole upload it came from (a blood test report, 2 results)", prev)
        prev = S.reference_preview(c, A_ID, "food_log", IDS["food_a"])
        check("a nutrition import is counted too",
              prev["import_description"] == "a nutrition import, 2 food log entries over 2 days", prev)
        prev = S.reference_preview(c, A_ID, "variants", IDS["var_a"])
        check("a variant is labeled by its rsID; its import says no variant rows",
              prev["record_label"] == "rs1000" and "no variant rows" in prev["import_description"], prev)


def test_operator_reads_need_a_grant():
    rid = IDS["req_record"]
    with conn_ctx() as c:
        check("no grant: refused", code_of(lambda: S.granted_read(c, OP_ID, rid)) == "no_grant")
        check("no grant: nothing logged",
              sql("SELECT count(*) FROM support_access_log WHERE request_id = %s", (rid,))[0][0] == 0)
        t = S.operator_thread(c, rid)
        check("operator thread: reference is table, id and noun only",
              t["reference"] == {"table": "blood_test_results", "id": IDS["result_a"], "noun": "blood test result",
                                 "masked": False},
              t["reference"])
        check("operator thread has the message", SENTINEL in t["messages"][0]["body"])
        check("missing request is not_found", code_of(lambda: S.granted_read(c, OP_ID, 999999)) == "not_found")
        g = S.grant(c, A_ID, rid, "record")
        check("grant lasts 7 days", sql("SELECT expires_at - created_at FROM support_grants WHERE id = %s",
                                        (g["id"],))[0][0].days == 7)
        check("grant label is the person's scope", g["label"] == "Ferritin on Aug 14, 2026", g)
        out = S.granted_read(c, OP_ID, rid)
        rows = out["data"].get("blood_test_results") or []
        check("with a grant: exactly the record", out["outcome"] == "read" and list(out["data"]) ==
              ["blood_test_results"] and [r["id"] for r in rows] == [IDS["result_a"]], out)
        check("resolver returns no file path or raw JSON",
              not any("path" in k or "json" in k for r in rows for k in r))
        log = sql("SELECT author_operator_id, table_name, record_id, row_count, outcome FROM support_access_log "
                  "WHERE request_id = %s", (rid,))
        check("the read is logged: operator, table, id, rows",
              log == [(OP_ID, "blood_test_results", str(IDS["result_a"]), 1, "read")], log)
        th = S.get_thread(c, A_ID, rid)
        check("the person sees the read in the thread", len(th["access_log"]) == 1
              and th["access_log"][0]["operator_id"] == OP_ID and th["grant"]["scope"] == "record")
        g2 = S.grant(c, A_ID, rid, "import")
        check("a second grant replaces the first",
              sql("SELECT count(*) FROM support_grants WHERE request_id = %s AND revoked_at IS NULL",
                  (rid,))[0][0] == 1 and g2["import_table"] == "upload_jobs")
        out = S.granted_read(c, OP_ID, rid)
        check("import scope: the job, the report and its results",
              set(out["data"]) == {"upload_jobs", "blood_test_reports", "blood_test_results"}
              and len(out["data"]["blood_test_results"]) == 2, out["data"].keys())
        check("the upload job comes without its file path",
              "file_path" not in out["data"]["upload_jobs"][0] and "/secret" not in json.dumps(out))


def test_genome_and_food_imports():
    with conn_ctx() as c:
        rid = S.create_request(c, A_ID, "problem", "variant", "record", _meta(), "variants", IDS["var_a"]).id
        S.grant(c, A_ID, rid, "import")
        out = S.granted_read(c, OP_ID, rid)
        check("genome import: source and job, never variant rows",
              set(out["data"]) == {"genome_sources", "upload_jobs"} and "variants" not in out["data"], out["data"])
        check("genome import carries the counts", out["data"]["genome_sources"][0]["counts"] == {"records": 3})
        S.grant(c, A_ID, rid, "record")
        out = S.granted_read(c, OP_ID, rid)
        check("a variant is granted one record at a time", [r["id"] for r in out["data"]["variants"]] == [IDS["var_a"]])
        rid = S.create_request(c, A_ID, "problem", "food", "record", _meta(), "food_log", IDS["food_a"]).id
        S.grant(c, A_ID, rid, "import")
        out = S.granted_read(c, OP_ID, rid)
        check("nutrition import: the import, its job and its entries",
              set(out["data"]) == {"nutrition_imports", "upload_jobs", "food_log"}
              and len(out["data"]["food_log"]) == 2, out["data"].keys())
        rid = S.create_request(c, A_ID, "problem", "run", "record", _meta(), "manual_workouts",
                               IDS["workout_a"]).id
        check("a record with no import can't grant one", code_of(lambda: S.grant(c, A_ID, rid, "import")) == "no_import")
        check("an unknown scope is refused", code_of(lambda: S.grant(c, A_ID, rid, "everything")) == "bad_scope")


def test_expiry_revocation_resolution():
    with conn_ctx() as c:
        rid = S.create_request(c, A_ID, "problem", "x", "record", _meta(), "food_log", IDS["food_a"]).id
        g = S.grant(c, A_ID, rid, "record")
        check("live grant reads", S.granted_read(c, OP_ID, rid)["outcome"] == "read")
        sql("UPDATE support_grants SET expires_at = now() - interval '1 second' WHERE id = %s", (g["id"],), fetch=False)
        check("clock past expires_at: refused", code_of(lambda: S.granted_read(c, OP_ID, rid)) == "no_grant")
        S.grant(c, A_ID, rid, "record")
        S.revoke(c, A_ID, rid)
        check("revoked: refused", code_of(lambda: S.granted_read(c, OP_ID, rid)) == "no_grant")
        S.grant(c, A_ID, rid, "record")
        S.operator_update(c, rid, status="resolved")
        check("resolved: refused", code_of(lambda: S.granted_read(c, OP_ID, rid)) == "no_grant")
        check("resolving revoked the grant", sql("SELECT revoked_reason FROM support_grants WHERE request_id = %s "
                                                 "ORDER BY id DESC LIMIT 1", (rid,))[0][0] == "resolved")
        S.add_person_message(c, A_ID, rid, "still broken")
        check("a reply reopens the request", sql("SELECT status FROM support_requests WHERE id = %s",
                                                 (rid,))[0][0] == "open")
        check("reopening doesn't restore the grant", code_of(lambda: S.granted_read(c, OP_ID, rid)) == "no_grant")
        sql("UPDATE support_requests SET status = 'resolved' WHERE id = %s", (rid,), fetch=False)
        check("granting on a resolved request is refused", code_of(lambda: S.grant(c, A_ID, rid, "record")) == "resolved")


def _pref(uid, value):
    sql("DELETE FROM user_preferences WHERE user_id = %s AND key = 'genome.apoe_disclosure'", (uid,), fetch=False)
    if value:
        sql("INSERT INTO user_preferences (user_id, key, value) VALUES (%s, 'genome.apoe_disclosure', %s)",
            (uid, json.dumps(value)), fetch=False)


def test_apoe():
    with conn_ctx() as c:
        _pref(A_ID, None)
        check("an APOE record can't be referenced while hidden ('ask')",
              code_of(lambda: S.create_request(c, A_ID, "problem", "x", "record", _meta(), "variants",
                                               IDS["apoe_a"])) == "not_found")
        _pref(A_ID, "show")
        rid = S.create_request(c, A_ID, "problem", "x", "record", _meta(), "variants", IDS["apoe_a"]).id
        S.grant(c, A_ID, rid, "record")
        check("while shown, the operator reads it", S.granted_read(c, OP_ID, rid)["outcome"] == "read")
        _pref(A_ID, "hide")
        hidden = S.granted_read(c, OP_ID, rid)
        check("show -> hide after granting: the operator gets 'gone', no row, nothing naming it",
              hidden["outcome"] == "gone" and hidden["data"] == {} and hidden["table"] is None
              and hidden["record_id"] is None and "rs429358" not in json.dumps(hidden), hidden)
        check("the person's log keeps the true outcome",
              sql("SELECT outcome, row_count FROM support_access_log WHERE request_id = %s ORDER BY id DESC LIMIT 1",
                  (rid,))[0] == ("hidden_by_preference", 0))
        t = S.operator_thread(c, rid)
        check("operator thread: an APOE reference is its noun only",
              t["reference"] == {"table": None, "id": None, "noun": "variant", "masked": True}
              and t["request"]["ref_table"] is None and t["request"]["ref_id"] is None
              and t["grant"]["ref_table"] is None and t["grant"]["ref_id"] is None, t["reference"])
        check("operator thread: the log shows 'gone', not the preference",
              all(e["outcome"] in ("read", "gone") for e in t["access_log"])
              and all(e["table_name"] is None for e in t["access_log"]), t["access_log"])
        row = next(r for r in S.inbox(c) if r["id"] == rid)
        check("inbox: an APOE reference is its noun only",
              row["ref_table"] is None and row["ref_id"] is None and row["ref_noun"] == "variant"
              and row["ref_masked"] is True, row)
        # An APOE variant and a plain one look identical to an operator: the
        # mask is by table, so it says nothing about the record.
        _pref(A_ID, "show")
        pair = []
        for vid in (IDS["apoe_a"], IDS["var_a"]):
            r_ = S.create_request(c, A_ID, "problem", "same", "record", _meta(), "variants", vid).id
            S.grant(c, A_ID, r_, "record")
            check("(each is read once, under the grant)", S.granted_read(c, OP_ID, r_)["outcome"] == "read")
            pair.append(r_)
        _pref(A_ID, "hide")

        def view(r_):
            noisy = {"id", "request_id", "grant_id", "created_at", "updated_at", "expires_at", "resolved_at"}
            def clean(v):
                if isinstance(v, dict):
                    return {k: clean(x) for k, x in v.items() if k not in noisy}
                if isinstance(v, list):
                    return [clean(x) for x in v]
                return v
            t_ = S.operator_thread(c, r_)
            inbox_row = next(x for x in S.inbox(c) if x["id"] == r_)
            return clean({"inbox": inbox_row, "request": t_["request"], "reference": t_["reference"],
                          "grant": t_["grant"], "log": t_["access_log"]})
        va, vp = view(pair[0]), view(pair[1])
        check("APOE and plain variant references are identical in inbox, thread, grant and log",
              va == vp and va["reference"]["masked"] is True and va["inbox"]["ref_table"] is None, (va, vp))
        # A deleted record reads exactly like a hidden one.
        wid = sql("INSERT INTO manual_workouts (user_id, name, start_time) VALUES (%s, 'Swim', now()) "
                  "RETURNING id", (A_ID,))[0][0]
        grid = S.create_request(c, A_ID, "problem", "x", "record", _meta(), "manual_workouts", wid).id
        S.grant(c, A_ID, grid, "record")
        sql("DELETE FROM manual_workouts WHERE id = %s", (wid,), fetch=False)
        gone = S.granted_read(c, OP_ID, grid)
        strip = lambda d: {k: v for k, v in d.items() if k not in ("request_id", "grant", "access_log_id")}
        check("a deleted record and an APOE-hidden one get the identical answer", strip(gone) == strip(hidden),
              (strip(gone), strip(hidden)))
        rid = S.create_request(c, A_ID, "problem", "x", "record", _meta(), "variants", IDS["ancvar_a"]).id
        S.grant(c, A_ID, rid, "import")
        out = S.granted_read(c, OP_ID, rid)
        check("an AncestryDNA import is hidden while APOE is, as 'gone'", out["outcome"] == "gone"
              and out["data"] == {} and "apoe_withheld" not in json.dumps(out), out)
        _pref(A_ID, "show")
        out = S.granted_read(c, OP_ID, rid)
        check("shown: the import, without the apoe_withheld marker",
              out["outcome"] == "read" and "apoe_withheld" not in json.dumps(out), out)
        _pref(A_ID, None)


def test_rate_limits():
    sql("DELETE FROM support_requests WHERE user_id = %s", (B_ID,), fetch=False)
    with conn_ctx() as c:
        for i in range(9):
            S.create_request(c, B_ID, "idea", f"idea {i}", "menu", _meta())
        d = S.create_draft(c, B_ID, "idea", "from my AI")
        S.send_draft(c, B_ID, d["id"], d["content_hash"], _meta())
    with conn_ctx() as c2:     # a new connection: nothing held in the process
        check("the 11th request in 24 hours is refused, MCP's included",
              code_of(lambda: S.create_request(c2, B_ID, "idea", "one more", "menu", _meta())) == "rate_limited")
        d = S.create_draft(c2, B_ID, "idea", "and another")
        check("a draft over the limit can't be sent either",
              code_of(lambda: S.send_draft(c2, B_ID, d["id"], d["content_hash"], _meta())) == "rate_limited")
        sql("UPDATE support_requests SET created_at = now() - interval '25 hours' WHERE user_id = %s", (B_ID,),
            fetch=False)
        sql("UPDATE support_messages SET created_at = now() - interval '25 hours' WHERE user_id = %s", (B_ID,),
            fetch=False)
        check("the window rolls", S.create_request(c2, B_ID, "idea", "next day", "menu", _meta()).id > 0)
        sql("UPDATE support_drafts SET created_at = now() WHERE user_id = %s", (B_ID,), fetch=False)
        for i in range(DRAFTS_LEFT()):
            S.create_draft(c2, B_ID, "idea", f"d{i}")
        check("the 21st draft in a day is refused",
              code_of(lambda: S.create_draft(c2, B_ID, "idea", "too many")) == "rate_limited")
        rid = IDS["req_record"]
        S.grant(c2, A_ID, rid, "record")
        sql("INSERT INTO support_access_log (user_id, request_id, grant_id, author_operator_id, table_name, "
            "record_id, row_count) SELECT %s, %s, (SELECT id FROM support_grants WHERE request_id = %s "
            "AND revoked_at IS NULL), %s, 't', '1', 0 FROM generate_series(1, 200)",
            (A_ID, rid, rid, OP_ID), fetch=False)
        check("the 201st read of a request is refused", code_of(lambda: S.granted_read(c2, OP_ID, rid)) == "read_limit")


def DRAFTS_LEFT():
    n = sql("SELECT count(*) FROM support_drafts WHERE user_id = %s AND created_at > now() - interval '24 hours'",
            (B_ID,))[0][0]
    return S.DRAFTS_PER_DAY - n


def test_drafts_and_send_feedback():
    import backend.routers.mcp as M
    before = sql("SELECT count(*) FROM support_requests")[0][0]
    resp = M._call_tool(1, "send_feedback", {"message": SENTINEL, "kind": "question"}, A_EMAIL, A_ID)
    text = resp["result"]["content"][0]["text"]
    out = json.loads(text)
    check("send_feedback saves a draft and says it wasn't sent",
          out["status"] == "draft_saved_not_sent" and out["sent"] is False and out["confirm_url"].endswith(out["draft_id"]))
    check("no request, so no operator sees it and no alert goes out",
          sql("SELECT count(*) FROM support_requests")[0][0] == before
          and not sql("SELECT 1 FROM email_outbox WHERE text LIKE %s", ("%SENTINEL%",)))
    with conn_ctx() as c:
        check("drafts aren't in the inbox", len(S.inbox(c, limit=500)) == before)
        did = out["draft_id"]
        d = S.get_draft(c, A_ID, did)
        check("B can't see A's draft", code_of(lambda: S.get_draft(c, B_ID, did)) == "not_found")
        check("a token echoed by the model proves nothing (wrong hash)",
              code_of(lambda: S.send_draft(c, A_ID, did, "0" * 64, _meta())) == "draft_changed")
        sql("UPDATE support_drafts SET body = 'edited' WHERE id = %s", (did,), fetch=False)
        check("an edited draft is refused, even with its stored hash",
              code_of(lambda: S.send_draft(c, A_ID, did, d["content_hash"], _meta())) == "draft_changed")
        sql("UPDATE support_drafts SET body = %s WHERE id = %s", (SENTINEL, did), fetch=False)
        sql("UPDATE support_drafts SET expires_at = now() - interval '1 second' WHERE id = %s", (did,), fetch=False)
        check("an expired draft is refused",
              code_of(lambda: S.send_draft(c, A_ID, did, d["content_hash"], _meta())) == "draft_expired")
        sql("UPDATE support_drafts SET expires_at = now() + interval '1 hour' WHERE id = %s", (did,), fetch=False)
        sent = S.send_draft(c, A_ID, did, d["content_hash"], _meta())
        check("the person's send makes an mcp request whose page is 'Your AI'",
              sql("SELECT entry, kind, route_template FROM support_requests WHERE id = %s", (sent.id,))[0]
              == ("mcp", "question", "Your AI"))
        check("a draft sends once", code_of(lambda: S.send_draft(c, A_ID, did, d["content_hash"], _meta())) == "draft_used")
    resp = M._call_tool(2, "send_feedback", {"message": "SECRET-MSG", "kind": "nonsense"}, A_EMAIL, A_ID)
    err_text = resp["result"]["content"][0]["text"]
    check("a refused draft returns isError=True without echoing message text",
          resp["result"].get("isError") is True and err_text.startswith("Error:") and "SECRET-MSG" not in err_text,
          resp)


def _outbox(mid):
    return sql("SELECT kind, to_address, user_id, subject, text, html, status FROM email_outbox "
               "WHERE dedupe_key = %s", (f"support:reply:{mid}",))


def test_reply_email_and_push():
    from backend.services import support_email as SE
    rid = IDS["req_record"]
    with conn_ctx() as c:
        check("off by default", SE.status(c, A_ID)["enabled"] is False and not SE.enabled(c, A_ID))
        m = S.add_operator_message(c, OP_ID, rid, f"{SENTINEL} reply", status="waiting")
        row = _outbox(m["id"])
        check("reply email queued, deduped on the message id", len(row) == 1)
        k, to, uid, subject, text, html, _st = row[0]
        check("without the opt-in: the notice, to the owner", k == "support_reply" and to == A_EMAIL and uid == A_ID)
        check("subject names the request, nothing else", subject == f"Support request #{rid}: new reply", subject)
        check("links to the thread", f"https://example.com/support/{rid}" in text)
        check("no reply text in the notice", all("SENTINEL" not in x for x in (subject, text, html)))
        check("no unsubscribe on an account notice", "unsubscribe" not in (text + html).lower())
        check("push: same wording, no text",
              PUSHES[-1] == (A_ID, "Autome", "You have a reply to your support request", f"/support/{rid}"))
        check("status set with the reply", sql("SELECT status FROM support_requests WHERE id = %s", (rid,))[0][0] == "waiting")
        lst = S.list_requests(c, A_ID)
        check("the person's list shows it unread", next(r for r in lst if r["id"] == rid)["unread"] == 1)
        S.get_thread(c, A_ID, rid)
        check("reading the thread clears it", S.unread_count(c, A_ID) == 0)
        check("the operator view says the reply won't be emailed in full",
              S.operator_thread(c, rid)["email_in_full"] is False)

        # Opting in (HUD-118): the wording version must be the current one.
        try:
            SE.set_enabled(c, A_ID, True, "support-email-full-v0")
            check("an old wording version is refused", False)
        except ValueError:
            check("an old wording version is refused", not SE.enabled(c, A_ID))
        st = SE.set_enabled(c, A_ID, True, SE.CONSENT_VERSION)
        check("opted in, with when and which wording",
              st["enabled"] and st["consented_at"] and st["version"] == SE.CONSENT_VERSION)
        SE.set_enabled(c, A_ID, True, SE.CONSENT_VERSION)
        check("opting in twice keeps one live consent",
              sql("SELECT count(*) FROM support_email_consents WHERE user_id = %s AND enabled", (A_ID,))[0][0] == 1)
        check("B is unaffected", not SE.enabled(c, B_ID))
        check("the operator view says it will be", S.operator_thread(c, rid)["email_in_full"] is True)

        m2 = S.add_operator_message(c, OP_ID, rid, f"{SENTINEL} second reply")
        k, to, uid, subject, text, html, _st = _outbox(m2["id"])[0]
        check("with the opt-in: the thread email, to the owner",
              k == "support_reply_thread" and to == A_EMAIL and uid == A_ID)
        check("the subject still names only the request", subject == f"Support request #{rid}: new reply")
        check("the reply text is in the email", f"{SENTINEL} second reply" in text and f"{SENTINEL} second reply" in html)
        first = sql("SELECT body FROM support_messages WHERE request_id = %s ORDER BY id LIMIT 1", (rid,))[0][0]
        check("the earlier messages follow the reply, oldest first",
              "Earlier in this thread" in text
              and text.index(f"{SENTINEL} second reply") < text.index("> " + first)
              < text.index(f"> {SENTINEL} reply"))
        check("this reply isn't repeated as an earlier message", text.count(f"{SENTINEL} second reply") == 1)
        check("no text in any operator alert",
              not sql("SELECT 1 FROM email_outbox WHERE kind = 'support_request_operator' AND "
                      "(subject LIKE '%%SENTINEL%%' OR text LIKE '%%SENTINEL%%' OR html LIKE '%%SENTINEL%%')"))
        check("no text in any support subject",
              not sql("SELECT 1 FROM email_outbox WHERE kind LIKE 'support%%' AND subject LIKE '%%SENTINEL%%'"))
        check("no preview text in any push", all("SENTINEL" not in " ".join(map(str, p_)) for p_ in PUSHES))

        # Withdrawn before it goes: the dispatcher sends the notice instead,
        # and the text leaves the outbox.
        m3 = S.add_operator_message(c, OP_ID, rid, f"{SENTINEL} third reply")
        check("queued as the thread email while opted in", _outbox(m3["id"])[0][0] == "support_reply_thread")
        st = SE.set_enabled(c, A_ID, False)
        check("opted out", st["enabled"] is False and not SE.enabled(c, A_ID))
        check("the consent is kept, marked withdrawn",
              sql("SELECT count(*) FROM support_email_consents WHERE user_id = %s AND withdrawn_at IS NOT NULL",
                  (A_ID,))[0][0] == 1)

    from backend.services.mail import dispatcher as D
    from backend.services.mail.providers import SendResult
    sent = []

    class P:
        name = "test"

        def send(self, msg):
            sent.append(msg)
            return SendResult("sent", message_id=f"t-{msg.outbox_id}")
    D.dispatch(get_conn=conn_ctx, provider=P())
    by_id = {msg.outbox_id: msg for msg in sent}
    third = sql("SELECT id, kind, status, subject, text, html FROM email_outbox WHERE dedupe_key = %s",
                (f"support:reply:{m3['id']}",))[0]
    msg = by_id.get(third[0])
    check("withdrawn before send: the notice went, not the thread",
          msg is not None and msg.kind == "support_reply" and "SENTINEL" not in msg.text + msg.html + msg.subject)
    check("and the row was rewritten, so the outbox holds no text",
          third[1] == "support_reply" and third[2] == "sent" and "SENTINEL" not in (third[3] + third[4] + third[5]))
    second = sql("SELECT id FROM email_outbox WHERE dedupe_key = %s", (f"support:reply:{m2['id']}",))[0][0]
    check("one queued before the opt-out but sent after it is the notice too",
          by_id[second].kind == "support_reply" and "SENTINEL" not in by_id[second].text)
    with conn_ctx() as c:
        SE.set_enabled(c, A_ID, True, SE.CONSENT_VERSION)
        m4 = S.add_operator_message(c, OP_ID, rid, f"{SENTINEL} fourth reply")
    D.dispatch(get_conn=conn_ctx, provider=P())
    fourth = sql("SELECT id FROM email_outbox WHERE dedupe_key = %s", (f"support:reply:{m4['id']}",))[0][0]
    got = {msg.outbox_id: msg for msg in sent}.get(fourth)
    check("still opted in at send: the thread email goes as queued",
          got is not None and got.kind == "support_reply_thread" and f"{SENTINEL} fourth reply" in got.text)
    check("opting in again is a new consent row; the history stays",
          sql("SELECT count(*) FROM support_email_consents WHERE user_id = %s", (A_ID,))[0][0] == 2)

    # The drop path: queued in full, the opt-in withdrawn and the message
    # gone before it is sent. Nothing goes, and the text is cleared at once.
    with conn_ctx() as c:
        m5 = S.add_operator_message(c, OP_ID, rid, f"{SENTINEL} fifth reply")
        SE.set_enabled(c, A_ID, False)
    sql("DELETE FROM support_messages WHERE id = %s", (m5["id"],), fetch=False)
    before = len(sent)
    D.dispatch(get_conn=conn_ctx, provider=P())
    fifth = sql("SELECT id, kind, status, html, text, last_error FROM email_outbox WHERE dedupe_key = %s",
                (f"support:reply:{m5['id']}",))[0]
    check("dropped: nothing sent for it", all(msg.outbox_id != fifth[0] for msg in sent[before:]))
    check("dropped: suppressed, saying why", fifth[2] == "suppressed" and "gone" in (fifth[5] or ""), fifth)
    check("dropped: html and text cleared in the same fenced update", fifth[3] == "" and fifth[4] == "")


def _png_with_gps() -> bytes:
    from PIL import Image
    img = Image.new("RGB", (64, 48), (200, 10, 10))
    exif = Image.Exif()
    exif[0x8825] = {2: (51.0, 30.0, 0.0), 1: "N"}     # GPSInfo
    exif[0x010F] = "SecretPhoneMaker"
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif.tobytes())
    return buf.getvalue()


def test_screenshots():
    from backend.services.account_data import upload_root
    rid = IDS["req_record"]
    with conn_ctx() as c:
        a = S.add_attachment(c, A_ID, rid, _png_with_gps())
        path, ctype = S.attachment_file(c, rid, a["id"], A_ID)
        check("stored under upload_root/<hash>/support", str(path).startswith(str(upload_root()))
              and path.parent.name == "support")
        check("file 0600, folder 0700", stat.S_IMODE(path.stat().st_mode) == 0o600
              and stat.S_IMODE(path.parent.stat().st_mode) == 0o700)
        data = path.read_bytes()
        check("GPS and maker gone", b"SecretPhoneMaker" not in data and b"GPS" not in data and b"Exif" not in data)
        check("B gets 404 for it", code_of(lambda: S.attachment_file(c, rid, a["id"], B_ID)) == "not_found")
        check("an operator can open it", S.attachment_file(c, rid, a["id"], None)[1] == "image/jpeg")
        check("another person can't attach to it", code_of(lambda: S.add_attachment(c, B_ID, rid, _png_with_gps()))
              == "not_found")
        check("an SVG is refused", code_of(lambda: S.add_attachment(c, A_ID, rid, b"<svg xmlns='x'/>")) == "unsupported_type")
        IDS["attachment_path"] = path


def test_deletion_and_export():
    from backend.services import account_data as AD
    rid = IDS["req_record"]
    with conn_ctx() as c:
        S.grant(c, A_ID, rid, "record")
        S.create_draft(c, A_ID, "other", "draft before deletion")
    with conn_ctx() as c:
        cat = AD.read_catalog(c)
        dest = TMP / "export.zip"
        AD.write_export(c, A_ID, str(dest), cat)
    z = zipfile.ZipFile(dest)
    names = z.namelist()
    for t in ("support_requests", "support_messages", "support_attachments", "support_grants",
              "support_access_log", "support_drafts", "support_email_consents"):
        check(f"export has {t}", f"tables/{t}.csv" in names)
    check("export has the screenshot", any(n.startswith("files/") and n.endswith(".jpg") for n in names), names)
    check("export has none of B's", "b@support.test" not in z.read("tables/support_requests.csv").decode())
    with conn_ctx() as c:
        did = AD.request_deletion(c, A_ID)
        check("deletion ends the live grant at once",
              sql("SELECT count(*) FROM support_grants WHERE user_id = %s AND revoked_at IS NULL", (A_ID,))[0][0] == 0)
        check("an operator read in between finds no grant",
              code_of(lambda: S.granted_read(c, OP_ID, rid)) == "no_grant")
    fx = AD.Effects(revoke_provider=lambda *a: "skipped", disconnect_tenant=lambda u: "ok",
                    drop_reader_role=lambda u: "ok", delete_analytics_person=lambda d: "ok",
                    refresh_views=lambda: {}, alert=lambda m: None, notify=False)
    AD.run_deletion(conn_ctx, did, fx)
    for t in ("support_requests", "support_messages", "support_attachments", "support_grants",
              "support_access_log", "support_drafts", "support_email_consents"):
        check(f"no {t} row of A's left", sql(f"SELECT count(*) FROM {t} WHERE user_id = %s", (A_ID,))[0][0] == 0)
    check("the screenshot file is gone", not IDS["attachment_path"].exists())
    check("A's outbox rows went through forget_address",
          sql("SELECT count(*) FROM email_outbox WHERE user_id = %s", (A_ID,))[0][0] == 0)
    check("B's requests are untouched", sql("SELECT count(*) FROM support_requests WHERE user_id = %s",
                                            (B_ID,))[0][0] > 0)


def test_retention():
    sql("UPDATE support_requests SET created_at = now() - interval '30 hours' WHERE user_id = %s", (B_ID,), fetch=False)
    old = sql("SELECT id FROM support_requests WHERE user_id = %s ORDER BY id LIMIT 1", (B_ID,))[0][0]
    recent = sql("SELECT id FROM support_requests WHERE user_id = %s ORDER BY id DESC LIMIT 1", (B_ID,))[0][0]
    sql("UPDATE support_requests SET status = 'resolved', resolved_at = now() - interval '731 days' WHERE id = %s",
        (old,), fetch=False)
    sql("UPDATE support_requests SET status = 'resolved', resolved_at = now() - interval '700 days' WHERE id = %s",
        (recent,), fetch=False)
    sql("UPDATE support_drafts SET expires_at = now() - interval '1 minute' WHERE user_id = %s", (B_ID,), fetch=False)
    with conn_ctx() as c:
        out = S.prune(c)
    check("a request resolved over 2 years ago goes, with its messages",
          not sql("SELECT 1 FROM support_requests WHERE id = %s", (old,))
          and not sql("SELECT 1 FROM support_messages WHERE request_id = %s", (old,)))
    check("one resolved under 2 years ago stays", bool(sql("SELECT 1 FROM support_requests WHERE id = %s", (recent,))))
    check("expired drafts go", sql("SELECT count(*) FROM support_drafts WHERE user_id = %s", (B_ID,))[0][0] == 0
          and out["drafts"] > 0, out)


def test_close_and_auto_resolve():
    with conn_ctx() as c:
        rid = S.create_request(c, A_ID, "problem", "x", "record", _meta(), "food_log", IDS["food_a"]).id
        S.grant(c, A_ID, rid, "record")
        check("B can't close A's request", code_of(lambda: S.close_request(c, B_ID, rid)) == "not_found")
        out = S.close_request(c, A_ID, rid)
        check("the person closes it: resolved", out["status"] == "resolved" and out["resolved_at"])
        check("closing revokes the grant", code_of(lambda: S.granted_read(c, OP_ID, rid)) == "no_grant"
              and sql("SELECT revoked_reason FROM support_grants WHERE request_id = %s ORDER BY id DESC LIMIT 1",
                      (rid,))[0][0] == "resolved")
        idle = S.create_request(c, A_ID, "question", "x", "record", _meta(), "food_log", IDS["food_a"]).id
        S.grant(c, A_ID, idle, "record")
        fresh = S.create_request(c, A_ID, "question", "y", "menu", _meta()).id
        sql("UPDATE support_requests SET updated_at = now() - interval '91 days' WHERE id = %s", (idle,), fetch=False)
        sql("UPDATE support_requests SET updated_at = now() - interval '80 days' WHERE id = %s", (fresh,), fetch=False)
        out = S.prune(c)
        st = dict(sql("SELECT id, status FROM support_requests WHERE id IN (%s, %s)", (idle, fresh)))
        check("90 days without activity: resolved by the prune", st[idle] == "resolved" and out["auto_resolved"] >= 1,
              (st, out))
        check("80 days: still open", st[fresh] == "open")
        check("auto-resolving revokes the grant", code_of(lambda: S.granted_read(c, OP_ID, idle)) == "no_grant")
        check("and starts the 2-year clock", sql("SELECT resolved_at IS NOT NULL FROM support_requests WHERE id = %s",
                                                 (idle,))[0][0] is True)


def test_operator_dependency_with_real_tokens():
    import asyncio
    from fastapi import HTTPException
    from fastapi.security import HTTPAuthorizationCredentials
    from backend.auth import dependencies as DEP
    from backend.auth.token_manager import token_manager as TM
    connector, _ = TM.create_access_token_for_client("connector-1", OP_EMAIL, "mcp")
    mcp, _ = TM.create_mcp_token(OP_ID, OP_EMAIL, "op", client_name="Claude")
    native, _ = TM.create_mcp_token(OP_ID, OP_EMAIL, "op", client_name="iOS App", native_app=True)
    forged, _ = TM.create_mcp_token(OP_ID, OP_EMAIL, "op", client_name="iOS App")

    def status(token):
        creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
        try:
            bearer = asyncio.run(DEP.get_mcp_user(creds))
            check(f"(the token resolves to the operator: {token[:8]})", bearer is not None and bearer.user_id == OP_ID)
            asyncio.run(DEP.require_operator_hidden(None, bearer, creds))
            return 200
        except HTTPException as e:
            return e.status_code
    check("an operator's OAuth connector token: 404", status(connector) == 404)
    check("an operator's MCP token: 404", status(mcp) == 404)
    check("an MCP token named 'iOS App' but not native: 404", status(forged) == 404)
    check("the operator's native iOS token: through", status(native) == 200)


def test_trends_and_pgx_carry_ids():
    from backend.auth.dependencies import User
    from backend.routers import blood_tests as BT
    from backend.routers import genome as G
    u = User(email=B_EMAIL, name="", picture="", user_id=B_ID)
    trends = BT.get_all_trends(None, user=u)
    pts = [p for t in trends for p in t["data_points"]]
    check("/blood/trends points carry result_id", pts and all(isinstance(p.get("result_id"), int) for p in pts), pts[:2])
    one = BT.get_biomarker_trend("Ferritin", user=u)
    check("/blood/trends/{name} points carry result_id",
          [p["result_id"] for p in one["data_points"]] == [IDS["result_b"]], one["data_points"])
    pid = sql("INSERT INTO pharmcat_diplotypes (user_id, gene, diplotype, phenotype, status) "
              "VALUES (%s, 'CYP2C19', '*1/*2', 'Intermediate Metabolizer', 'called') RETURNING id", (B_ID,))[0][0]
    out = G.get_pharmcat(user=u)
    check("/genome/pharmcat genes carry their id, not the owner's",
          [g.get("id") for g in out["genes"]] == [pid] and "user_id" not in out["genes"][0], out["genes"])
    with conn_ctx() as c:
        prev = S.reference_preview(c, B_ID, "pharmcat_diplotypes", pid)
    check("a gene result can be referenced by that id", prev["noun"] == "gene result"
          and prev["record_label"].startswith("CYP2C19"), prev)


def _run():
    _reset()
    try:
        _bootstrap()
        _seed()
        _setup_module()
        for name in ("test_create_and_metadata", "test_tenancy_and_references", "test_operator_reads_need_a_grant",
                     "test_genome_and_food_imports", "test_expiry_revocation_resolution", "test_apoe",
                     "test_rate_limits", "test_drafts_and_send_feedback", "test_reply_email_and_push",
                     "test_screenshots", "test_close_and_auto_resolve", "test_operator_dependency_with_real_tokens",
                     "test_trends_and_pgx_carry_ids", "test_deletion_and_export", "test_retention"):
            print(f"\n{name}")
            # Each test starts a fresh day for A, so one test's requests
            # don't spend the next one's daily limit.
            for t in ("support_requests", "support_messages", "support_drafts"):
                sql(f"UPDATE {t} SET created_at = created_at - interval '25 hours' WHERE user_id = %s",
                    (A_ID,), fetch=False)
            try:
                globals()[name]()
            except Exception as e:  # noqa: BLE001 — a crash is a failure
                import traceback
                traceback.print_exc()
                check(f"{name} raised", False, repr(e))
    finally:
        try:
            from backend import database
            if database._pool is not None:
                database._pool.closeall()
                database._pool = None
        except Exception:  # noqa: BLE001
            pass
        try:
            import dna_server as D
            if D._pg_conn is not None:
                D._pg_conn.close()
        except Exception:  # noqa: BLE001
            pass
        _drop()
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
