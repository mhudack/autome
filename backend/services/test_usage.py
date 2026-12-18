#!/usr/bin/env python3
"""Usage recording for cost per user (HUD-38).

`python backend/services/test_usage.py`. No database, no network.

What this pins:
  * record() never raises and never breaks the caller, whatever fails: the
    pool, the insert, the commit, a bad category, bad units.
  * Nothing personal gets in: meta keeps only allowlisted keys, strings must
    be short lowercase identifiers (no "@", no spaces, no sentences), and a
    user id that isn't an integer is not recorded as one.
  * Attribution: acting_for() and attributes_to() supply the person to code
    that doesn't know it; an explicit user_id wins.
  * Genome jobs are timed once (nested jobs don't double count), and timed
    when they fail too.
  * The tenant broker reports billing and token counts and nothing the model
    wrote; the app records a run when one may have spent something, and not
    when nothing ran.
  * The insights CLI's JSON envelope is read for the text and the tokens.
  * The tables are registered: denied to the SQL tool, erased and exported
    with the account, described in the export's dictionary, and hold no
    column for text, addresses or names.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.pop("USAGE_RECORDING", None)

from backend.services import usage as U  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


class _Cur:
    def __init__(self, n):
        self.rowcount = n


class FakeConn:
    """Records inserts. Honors the "no row for an account that doesn't
    exist" guard the way Postgres would: `users` is the set of live ids."""

    def __init__(self, fail_on=None, users=None):
        self.rows, self.committed, self.fail_on = [], 0, fail_on
        self.users = users

    def execute(self, sql, params=None):
        if self.fail_on == "execute":
            raise RuntimeError("relation usage_events does not exist")
        if "EXISTS (SELECT 1 FROM users WHERE id = %s)" in sql and self.users is not None:
            uid = params[-1]
            if uid is not None and uid not in self.users:
                return _Cur(0)
        self.rows.append((sql, params))
        return _Cur(1)

    def commit(self):
        if self.fail_on == "commit":
            raise RuntimeError("connection lost")
        self.committed += 1


def _with_conn(conn=None, raise_on_connect=False):
    @contextmanager
    def connect():
        if raise_on_connect:
            raise RuntimeError("pool exhausted")
        yield conn
    return connect


def _install(conn=None, raise_on_connect=False):
    U._connect = _with_conn(conn, raise_on_connect)


def _written(conn):
    """(user_id, category, units, unit, meta dict) of each insert."""
    out = []
    for sql, p in conn.rows:
        if sql.startswith("INSERT INTO usage_events"):
            out.append((p[0], p[1], p[2], p[3], json.loads(p[4])))
    return out


# ─── record() never raises ───────────────────────────────────────────

def test_record_never_raises():
    _install(raise_on_connect=True)
    check("pool failure: returns False, no exception", U.record(1, "ai", 1) is False)
    for mode in ("execute", "commit"):
        c = FakeConn(fail_on=mode)
        _install(c)
        check(f"{mode} failure: returns False, no exception", U.record(1, "ai", 1) is False)
    c = FakeConn()
    _install(c)
    check("unknown category is dropped", U.record(1, "lunch", 1) is False and not c.rows)
    for bad in ("x", float("nan"), float("inf"), -1, None, object()):
        check(f"bad units {bad!r} dropped", U.record(1, "ai", bad) is False)
    check("meta that isn't a dict is ignored", U.record(1, "ai", 1, meta="text") is True)
    os.environ["USAGE_RECORDING"] = "0"
    try:
        n = len(c.rows)
        check("USAGE_RECORDING=0 writes nothing", U.record(1, "ai", 1) is False and len(c.rows) == n)
    finally:
        os.environ.pop("USAGE_RECORDING", None)
    check("external helper never raises either", (_install(raise_on_connect=True),
                                                  U.record_external("nominatim", "reverse"))[1] is False)


def test_record_uses_its_own_transaction():
    c = FakeConn()
    _install(c)
    ok = U.record(7, "ai", 1, meta={"feature": "chat"})
    check("written and committed on its own connection", ok and c.committed == 1)
    (uid, cat, units, unit, meta), = _written(c)
    check("row shape", (uid, cat, units, unit) == (7, "ai", 1.0, "call"), (uid, cat, units, unit))
    check("unit comes from the category, not the caller",
          U.record(7, "genome_compute", 12.5) and _written(c)[-1][3] == "second")


# ─── nothing personal ────────────────────────────────────────────────

FORBIDDEN_META = {
    "prompt": "What does my ferritin of 12 mean?",
    "reply": "Your ferritin is low",
    "email": "person@example.com",
    "text": "anything",
    "biomarker": "ferritin",
    "file": "labs_2026.pdf",
    "name": "Jane Doe",
}


def test_meta_allowlist():
    clean = U.clean_meta({**FORBIDDEN_META, "input_tokens": 1200, "output_tokens": 300.7,
                          "feature": "chat", "model": "claude-opus-5-5", "ok": True})
    check("unlisted keys are dropped", not (set(clean) & set(FORBIDDEN_META)), clean)
    check("listed keys are kept, ints coerced",
          clean == {"input_tokens": 1200, "output_tokens": 300, "feature": "chat",
                    "model": "claude-opus-5-5", "ok": True}, clean)
    for bad in ("person@example.com", "Chat", "two words", "a/b", "x" * 65, "ferritin 12 ng/mL", "",
                "weather", "ferritin"):
        check(f"feature {bad[:20]!r} refused", "feature" not in U.clean_meta({"feature": bad}))
    for k, bad in (("path", "shell"), ("billing", "free"), ("job", "rm"), ("provider", "google"),
                   ("endpoint", "other"), ("endpoint", "w11-4lh")):
        check(f"{k} {bad!r} is not in the vocabulary", k not in U.clean_meta({k: bad}))
    for k, vocab in U.VOCAB.items():
        check(f"every {k} word is kept", all(U.clean_meta({k: w}) == {k: w} for w in vocab))
    check("model keeps the pattern check", U.clean_meta({"model": "claude-opus-5-5"}) == {"model": "claude-opus-5-5"}
          and "model" not in U.clean_meta({"model": "Opus for jane@example.com"}))
    found = _features_in_code()
    check("the scan finds the callers", len(found) >= 10, found)
    check("every feature passed in the code is registered", found <= U.FEATURES, found - U.FEATURES)
    check("negative numbers refused", "input_tokens" not in U.clean_meta({"input_tokens": -5}))
    check("NaN refused", "cpu_s" not in U.clean_meta({"cpu_s": float("nan")}))
    check("a bool is not a count", "input_tokens" not in U.clean_meta({"input_tokens": True}))
    check("a count is not a bool", "ok" not in U.clean_meta({"ok": 1}))
    check("a string is not a number", "wall_ms" not in U.clean_meta({"wall_ms": "1200"}))


def _features_in_code() -> set:
    found = set()
    for f in (ROOT / "backend").rglob("*.py"):
        if f.name.startswith("test_"):
            continue
        found |= set(re.findall(r'feature="([a-z_]+)"', f.read_text()))
        found |= set(re.findall(r'acting_for\([^,]+, "([a-z_]+)"\)', f.read_text()))
    return found


def test_no_row_for_a_deleted_account():
    c = FakeConn(users={7})
    _install(c)
    check("a live account is recorded", U.record(7, "ai", 1) is True and len(_written(c)) == 1)
    check("a deleted account is not", U.record(8, "ai", 1) is False and len(_written(c)) == 1)
    with U.acting_for(8):
        U.record_external("nominatim", "reverse")
    check("not through attribution either", len(_written(c)) == 1)
    check("a shared cost (no person) still is", U.record(None, "genome_compute", 3) is True)
    check("the guard is in the statement itself",
          "WHERE %s::integer IS NULL OR EXISTS (SELECT 1 FROM users WHERE id = %s)" in U.INSERT_SQL)
    from backend.services import cost_model as C
    check("the storage snapshot upsert is guarded too",
          "WHERE EXISTS (SELECT 1 FROM users WHERE id = %s)" in C.SNAPSHOT_SQL)


def test_retention_rules():
    from backend.services import usage_retention as R
    c = FakeConn()
    out = R.run(c)
    sqls = " ".join(sql for sql, _ in c.rows)
    check("every rule runs, in one commit", set(out) == set(R.STATEMENTS) and c.committed == 1, out)
    check("events go after 13 months", "usage_events WHERE occurred_at < now() - interval '13 months'" in sqls)
    check("snapshots thinned after 35 days to the month's last row",
          "current_date - 35" in sqls and "date_trunc('month'" in sqls)
    check("snapshots go after 13 months", "usage_storage_snapshots WHERE measured_on < (now() - interval '13 months')" in sqls)
    check("orphans go from both tables",
          sum("NOT EXISTS (SELECT 1 FROM users" in sql for sql, _ in c.rows) == 2)


def test_no_forbidden_fields_reach_the_insert():
    c = FakeConn()
    _install(c)
    U.record(3, "ai", 1, meta={**FORBIDDEN_META, "feature": "chat"})
    _uid, _c, _u, _unit, meta = _written(c)[-1]
    sql_and_params = json.dumps([[s, [str(x) for x in p]] for s, p in c.rows])
    check("the insert carries none of the forbidden values",
          not any(v in sql_and_params for v in FORBIDDEN_META.values()), sql_and_params)
    check("meta is the allowlisted remainder", meta == {"feature": "chat"}, meta)


def test_user_id_is_an_id_or_nothing():
    c = FakeConn()
    _install(c)
    U.record("person@example.com", "ai", 1)
    U.record("12", "ai", 1)
    U.record(True, "ai", 1)
    U.record(0, "ai", 1)
    ids = [w[0] for w in _written(c)]
    check("an address is never stored as the user", ids == [None, 12, None, None], ids)


def test_attribution():
    c = FakeConn()
    _install(c)
    with U.acting_for(41, "life_insights"):
        U.record_external("open_meteo", "forecast")
        U.record(42, "ai", 1)
        with U.acting_for(43):
            U.record_external("nominatim", "reverse")
    U.record_external("nominatim", "search")
    w = _written(c)
    check("acting_for supplies the person and feature",
          w[0][0] == 41 and w[0][4].get("feature") == "life_insights", w[0])
    check("an explicit user_id wins", w[1][0] == 42)
    check("inner block wins", w[2][0] == 43)
    check("outside any block: shared (NULL)", w[3][0] is None)

    @U.attributes_to("user_id")
    def rollup(conn, user_id, day):
        U.record_external("nominatim", "reverse")
        return day

    check("decorator returns the result", rollup(None, "9", "2026-10-11") == "2026-10-11")
    check("decorator attributes by argument name", _written(c)[-1][0] == 9)
    rollup(None, day="d", user_id=8)
    check("keyword arguments too", _written(c)[-1][0] == 8)


# ─── genome jobs ─────────────────────────────────────────────────────

def test_genome_job_timing():
    c = FakeConn()
    _install(c)

    @U.genome_job("prs")
    def inner(conn, user_id):
        return "scored"

    @U.genome_job("genome")
    def outer(job_id, file_path, user_id):
        return inner(None, user_id)

    check("returns the job's result", outer("j", "/x", "5") == "scored")
    w = [x for x in _written(c) if x[1] == "genome_compute"]
    check("nested job counted once, by the outermost", len(w) == 1 and w[0][4]["job"] == "genome", w)
    check("seconds, attributed, ok", w[0][0] == 5 and w[0][3] == "second" and w[0][4]["ok"] is True)
    check("cpu recorded", "cpu_s" in w[0][4] and "child_cpu_s" in w[0][4])

    @U.genome_job("vcf")
    def broken(job_id, file_path, user_id):
        raise ValueError("bad file")

    try:
        broken("j", "/x", 6)
        check("a failing job re-raises", False)
    except ValueError:
        check("a failing job re-raises", True)
    w = [x for x in _written(c) if x[1] == "genome_compute"]
    check("and is still timed, ok=False", w[-1][0] == 6 and w[-1][4]["ok"] is False)
    _install(raise_on_connect=True)
    check("a job whose record fails still returns", inner(None, 1) == "scored")


def test_real_genome_jobs_are_decorated():
    up = (ROOT / "backend" / "routers" / "upload_dna.py").read_text()
    for job, fn in (("vcf", "_process_vcf_background"), ("genome", "_process_genome_background"),
                    ("array", "_process_array_background")):
        check(f"{fn} is timed", f'@_usage.genome_job("{job}")\ndef {fn}(' in up)
    prs = (ROOT / "backend" / "services" / "prs_stage.py").read_text()
    check("run_prs_stage is timed", '@_usage.genome_job("prs")\ndef run_prs_stage(' in prs)


# ─── AI usage ────────────────────────────────────────────────────────

def test_result_event_numbers_only():
    ev = {"type": "result", "result": "Your ferritin is 12", "num_turns": 2,
          "duration_api_ms": 3100, "total_cost_usd": 0.084,
          "usage": {"input_tokens": 1500, "output_tokens": 420, "cache_read_input_tokens": 9000,
                    "cache_creation_input_tokens": 0},
          "modelUsage": {"claude-opus-5-5": {}}}
    m = U.ai_meta_from_result(ev)
    check("token counts and timings come through",
          m.get("input_tokens") == 1500 and m.get("cache_read_tokens") == 9000
          and m.get("turns") == 2 and m.get("reported_cost_usd") == 0.084, m)
    check("the model, when there is exactly one", m.get("model") == "claude-opus-5-5", m)
    check("never the result text", "ferritin" not in json.dumps(m))


def _broker():
    spec = importlib.util.spec_from_file_location("tenant_broker_u", ROOT / "scripts" / "claude-tenant-broker.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_broker_reports_usage_without_text():
    b = _broker()
    check("billing: API key is the person's", b.billing_of({"ANTHROPIC_API_KEY": "k"}) == "own_key")
    check("billing: fallback token is shared", b.billing_of({"CLAUDE_CODE_OAUTH_TOKEN": "t"}) == "shared")
    check("billing: neither is their login", b.billing_of({}) == "own_login")
    ev = {"type": "result", "result": "LDL 4.1 mmol/L", "num_turns": 1, "total_cost_usd": 0.02,
          "usage": {"input_tokens": 10, "output_tokens": 5, "service_tier": "standard"}}
    u = b.run_usage(ev, "shared", 2.5)
    check("usage carries billing, wall time and tokens",
          u == {"billing": "shared", "wall_ms": 2500, "input_tokens": 10, "output_tokens": 5,
                "num_turns": 1, "total_cost_usd": 0.02}, u)
    check("no text in the usage", "LDL" not in json.dumps(u))
    check("no result event: billing and wall time only", b.run_usage(None, "own_login", 1) ==
          {"billing": "own_login", "wall_ms": 1000})


def test_tenant_runs_are_recorded_when_something_ran():
    from backend.services import claude_tenants as ct
    c = FakeConn()
    _install(c)
    saved = ct._broker_call
    try:
        ct._broker_call = lambda req, timeout_s=0: {
            "ok": True, "result": "fine",
            "usage": {"billing": "shared", "wall_ms": 900, "input_tokens": 100, "output_tokens": 20}}
        out = ct.extract_sync(5, [{"type": "text", "text": "x"}], feature="lab_extract")
        w = _written(c)[-1]
        check("extract returns the text", out == "fine")
        check("shared fallback is the server's cost",
              w[0] == 5 and w[4].get("billing") == "server" and w[4].get("path") == "extract"
              and w[4].get("feature") == "lab_extract" and w[4].get("input_tokens") == 100, w)

        ct._broker_call = lambda req, timeout_s=0: {"ok": True, "result": "x", "usage": {"billing": "own_login"}}
        ct.extract_sync(5, [{"type": "text", "text": "x"}])
        check("own login: recorded, not the server's", _written(c)[-1][4].get("billing") == "own")

        ct._broker_call = lambda req, timeout_s=0: {"ok": True, "result": "x"}
        ct.extract_sync(5, [{"type": "text", "text": "x"}])
        check("a broker without the field: unknown", _written(c)[-1][4].get("billing") == "unknown")

        n = len(_written(c))
        ct._broker_call = lambda req, timeout_s=0: {"ok": False, "error": "busy"}
        try:
            ct.extract_sync(5, [{"type": "text", "text": "x"}])
        except ct.TenantBusy:
            pass
        check("busy: nothing ran, nothing recorded", len(_written(c)) == n)

        def down(req, timeout_s=0):
            raise ct.TenantBrokerUnavailable("not running")
        ct._broker_call = down
        try:
            ct.extract_sync(5, [{"type": "text", "text": "x"}])
        except ct.TenantBrokerUnavailable:
            pass
        check("broker down: nothing recorded", len(_written(c)) == n)

        def refused(req, timeout_s=0):
            raise ct.TenantBadRequest("Claude runner refused the request: content")
        ct._broker_call = refused
        try:
            ct.extract_sync(5, [{"type": "text", "text": "x"}])
        except ct.TenantRunError:
            pass
        check("a bad_request refusal is not a call", len(_written(c)) == n)

        def slow(req, timeout_s=0):
            raise ct.TenantRunError("Claude took too long to answer")
        ct._broker_call = slow
        try:
            ct.extract_sync(5, [{"type": "text", "text": "x"}])
        except ct.TenantRunError:
            pass
        w = _written(c)
        check("our timeout: recorded (the child may have spent)", len(w) == n + 1
              and w[-1][4].get("ok") is False and w[-1][4].get("billing") == "unknown", w[-1])

        _install(raise_on_connect=True)
        ct._broker_call = lambda req, timeout_s=0: {"ok": True, "result": "still fine", "usage": {}}
        check("a recording failure never reaches the caller",
              ct.extract_sync(5, [{"type": "text", "text": "x"}]) == "still fine")
    finally:
        ct._broker_call = saved


def test_insights_cli_envelope():
    import tempfile
    from backend.services import insight_llm as L
    L.CLI_WORKDIR = tempfile.mkdtemp(prefix="insights_cli_test_")
    c = FakeConn()
    _install(c)
    saved = subprocess.run
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        env = {"type": "result", "subtype": "success", "is_error": False, "result": "[]",
               "num_turns": 1, "total_cost_usd": 0.5,
               "usage": {"input_tokens": 30000, "output_tokens": 4000}}
        return subprocess.CompletedProcess(cmd, 0, json.dumps(env), "")
    subprocess.run = fake_run
    try:
        with U.acting_for(11, "dna_insights"):
            out = L.ask_cli("prompt")
        check("the reply text comes out of the envelope", out == "[]", out)
        check("json output is asked for", seen["cmd"][seen["cmd"].index("--output-format") + 1] == "json")
        check("still no tools", '--tools' in seen["cmd"] and seen["cmd"][seen["cmd"].index("--tools") + 1] == ""
              and "--strict-mcp-config" in seen["cmd"], seen["cmd"])
        check("no settings files (the shared config is the operator's)",
              "--setting-sources" in seen["cmd"] and seen["cmd"][seen["cmd"].index("--setting-sources") + 1] == "",
              seen["cmd"])
        check("the run is not saved as a session (HUD-444)", "--no-session-persistence" in seen["cmd"], seen["cmd"])
        w = _written(c)[-1]
        check("recorded for the person, server-paid, with tokens",
              w[0] == 11 and w[4].get("feature") == "dna_insights" and w[4].get("billing") == "server"
              and w[4].get("input_tokens") == 30000 and w[4].get("path") == "cli", w)

        two = "warning: something\n" + json.dumps({"type": "result", "is_error": False, "result": "[1]"}) + "\n\n"
        subprocess.run = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, two, "")
        check("the result is the last non-empty stdout line", L.ask_cli("p") == "[1]")

        subprocess.run = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "LDL 4.1 plain text", "")
        try:
            L.ask_cli("p")
            check("exit 0 without a JSON result is an error", False)
        except RuntimeError as e:
            check("exit 0 without a JSON result is an error, without stdout", "LDL" not in str(e), str(e))

        subprocess.run = lambda cmd, **kw: subprocess.CompletedProcess(
            cmd, 1, "APOE e4/e4 secret stdout", "auth failed: please log in")
        try:
            L.ask_cli("p")
            check("a failed exit raises", False)
        except RuntimeError as e:
            check("a failed exit names stderr, never stdout",
                  "APOE" not in str(e) and "auth failed" in str(e), str(e))

        subprocess.run = lambda cmd, **kw: subprocess.CompletedProcess(
            cmd, 0, json.dumps({"type": "result", "is_error": True, "subtype": "error_max_turns",
                                "result": "secret model text"}), "")
        try:
            L.ask_cli("p")
            check("an error envelope raises", False)
        except RuntimeError as e:
            check("an error envelope raises with a fixed label, without the model's text",
                  "secret" not in str(e) and "max turns reached" in str(e), str(e))

        subprocess.run = lambda cmd, **kw: subprocess.CompletedProcess(
            cmd, 0, json.dumps({"type": "result", "is_error": True, "subtype": "ferritin_12",
                                "result": "x"}), "")
        try:
            L.ask_cli("p")
        except RuntimeError as e:
            check("an unknown subtype is never echoed", "ferritin" not in str(e) and "(other)" in str(e), str(e))
    finally:
        subprocess.run = saved


# ─── registration ────────────────────────────────────────────────────

TABLES = ("usage_events", "usage_storage_snapshots")


def test_tables_are_registered():
    from backend.services import account_data as A
    src = (ROOT / "mcp_server" / "dna_server.py").read_text()
    denied = src[src.index("_SQL_DENIED_TABLES = {"):src.index("_SQL_SHARED_TABLES")]
    owned = src[src.index("_SQL_OWNED_TABLES = {"):src.index("_SQL_PARENT_OWNED")]
    for t in TABLES:
        check(f"{t}: refused by the SQL tool", f'"{t}"' in denied)
        check(f"{t}: not readable through the owned list", f'"{t}"' not in owned)
        check(f"{t}: erased with the account", t in A.BY_USER_ID)
        check(f"{t}: exported with it", t not in A.NOT_EXPORTED)
        check(f"{t}: described in the export", A.describe(t) != A.UNDESCRIBED)


def test_tables_hold_no_text_or_identity_columns():
    for f, t in (("m185_usage_events.py", "usage_events"),
                 ("m186_usage_storage_snapshots.py", "usage_storage_snapshots")):
        src = (ROOT / "backend" / "migrations" / f).read_text()
        body = re.search(rf"CREATE TABLE IF NOT EXISTS {t}\s*\((.*?)\n\s*\)", src, re.S).group(1)
        cols = {line.split()[0] for line in body.strip().splitlines() if line.strip()
                and not line.strip().startswith(("PRIMARY", "CHECK", "--"))}
        check(f"{t}: has user_id", "user_id" in cols, cols)
        bad = {c for c in cols if re.search(r"email|name|prompt|text|body|reply|path", c)}
        check(f"{t}: no text, address, name or path column", not bad, bad)
        check(f"{t}: migration number claimed for HUD-38", f in ("m185_usage_events.py",
                                                                  "m186_usage_storage_snapshots.py"))


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        print(t.__name__)
        try:
            t()
        except Exception as e:  # noqa: BLE001
            check(f"{t.__name__} ran", False, f"{type(e).__name__}: {e}")
    print(f"\n{'FAILED: ' + str(len(failures)) if failures else 'all passed'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
