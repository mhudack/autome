#!/usr/bin/env python3
"""The cost dashboard (HUD-38): pricing, user types, and who may see it.

`python backend/routers/test_costs.py`. No database, no network.

  * build_summary prices only what the server pays: a person's own Claude
    login costs nothing; tokens are priced at the rate table; a run with no
    tokens is an estimate, kept apart from measured cost.
  * The typical free / paid / genome user follows the stated definitions;
    operators are never typical; shared (no-person) costs are overhead.
  * The answer names people by user id only: no address anywhere in it.
  * GET /api/admin/costs and POST /api/admin/costs/snapshot are 404 to a
    signed-in non-operator and to nobody; the cron door is 404 off loopback.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.pop("COST_RATES_JSON", None)

from backend.services import cost_model as C  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


def ai(uid, billing="server", **meta):
    return {"user_id": uid, "category": "ai", "units": 1,
            "meta": {"billing": billing, "feature": meta.pop("feature", "chat"), **meta}}


def test_pricing():
    r = C.rates()
    m, est, at = C.price_ai({"model": "claude-opus-5-5", "input_tokens": 1_000_000,
                             "output_tokens": 100_000}, r)
    check("opus 5.5: $4/M in, $20/M out", abs(m - 6.0) < 1e-9 and est == 0 and abs(at - 6.0) < 1e-9, m)
    m, _, _ = C.price_ai({"input_tokens": 1_000_000}, r)
    check("no model named: priced as the default model", abs(m - 4.0) < 1e-9)
    m, _, _ = C.price_ai({"cache_read_tokens": 1_000_000}, r)
    check("cache reads at the cache price", abs(m - 0.20) < 1e-9)
    m, _, _ = C.price_ai({"cache_write_tokens": 1_000_000, "cache_write_1h_tokens": 400_000}, r)
    check("1-hour cache writes at 2x input, the rest at 1.25x", abs(m - (0.6 * 5.0 + 0.4 * 8.0)) < 1e-9, m)
    m, _, _ = C.price_ai({"model": "claude-haiku-5-5", "input_tokens": 50_000, "output_tokens": 1_000_000}, r)
    check("haiku under 100k tokens: base price", abs(m - (0.05 * 0.10 + 0.50)) < 1e-9, m)
    m, _, _ = C.price_ai({"model": "claude-haiku-5-5", "input_tokens": 200_000, "output_tokens": 1_000_000}, r)
    check("haiku over 100k tokens: the long-context price", abs(m - (0.2 * 0.50 + 2.50)) < 1e-9, m)
    m, est, at = C.price_ai({"reported_cost_usd": 0.31, "input_tokens": 10_000}, r)
    check("the CLI's own cost is preferred over list price", abs(m - 0.31) < 1e-9 and abs(at - 0.04) < 1e-9)
    m, est, _ = C.price_ai({}, r)
    check("nothing reported: estimated, not measured", m == 0 and est > 0, (m, est))
    m, est, _ = C.price_ai({"path": "api", "ok": False}, r)
    check("a failed API request isn't billed", m == 0 and est == 0)
    check("own login is not the server's", not C.ai_paid_by_server({"billing": "own"}))
    check("unknown counts as the server's", C.ai_paid_by_server({"billing": "unknown"}))
    check("cash: only the API key is billed per request",
          C.cash_ai({"path": "api"}, 1.0) == 1.0 and C.cash_ai({"path": "cli"}, 1.0) == 0
          and C.cash_ai({"path": "tenant"}, 1.0) == 0)
    check("rates are labeled as list prices", r["label"] == "list prices, not checked against an invoice")
    check("sonnet 5.5 cache reads at 0.05x input", r["ai_models"]["claude-sonnet-5-5"]["cache_read"] == 0.10)
    m, _, _ = C.price_ai({"model": "claude-haiku-5-5", "input_tokens": 300_000, "turns": 6,
                          "output_tokens": 1_000_000}, r)
    check("haiku's long-prompt tier is per turn, not the run's sum", abs(m - (0.3 * 0.10 + 0.50)) < 1e-9, m)
    check("db machines and replication per finance",
          r["fixed_usd_per_month"]["db_machines"] == 102.13 and r["db_replication_factor"] == 2)
    os.environ["COST_RATES_JSON"] = json.dumps({"machine_usd_per_month": 1.0,
                                                "ai_models": {"claude-opus-5-5": {"input": 1, "output": 1}}})
    try:
        r2 = C.rates()
        check("overrides merge over the defaults", r2["machine_usd_per_month"] == 1.0
              and r2["ai_models"]["claude-opus-5-5"]["input"] == 1 and "claude-sonnet-5-5" in r2["ai_models"])
    finally:
        os.environ.pop("COST_RATES_JSON", None)
    os.environ["COST_RATES_JSON"] = "{not json"
    try:
        check("bad overrides fall back to the defaults", C.rates()["as_of"] == C.DEFAULT_RATES["as_of"])
    finally:
        os.environ.pop("COST_RATES_JSON", None)


def test_fixed_costs():
    r = C.rates()
    f = C.fixed_costs(r)
    check("unset items are named, not zero", set(f["not_set"]) == {"claude_subscription", "snapshots"}, f)
    check("volumes default to the Nov 2 sizes: app 20, db 40, none unattached",
          r["provisioned_volume_gb"] == {"app": 20, "db": 40, "unattached": 0})
    check("known total is the set items",
          abs(f["known_usd"] - (156.61 + 102.13 + (20 + 40) * 0.15)) < 1e-6, f)
    r["provisioned_volume_gb"] = {"app": 100, "db": 40, "unattached": 10}
    r["snapshot_gb"] = 30
    f = C.fixed_costs(r)
    check("volumes at the provisioned price, unattached included",
          f["items"]["volume_unattached"] == 1.5 and f["items"]["volume_app"] == 15.0)
    check("snapshots: first 10 GB free, then $0.08", f["items"]["snapshots"] == 1.6)


AT = "2026-10-05T12:00:00+00:00"


def _events():
    return [
        # 1-5, 8, 10: free. 6: heavy. 7: genome. 9: operator. 11: not active.
        ai(1, input_tokens=10_000, output_tokens=1_000, path="tenant"),
        ai(2, billing="own", input_tokens=50_000),
        ai(3), ai(4, input_tokens=1000), ai(10, input_tokens=1000),
        *[ai(6, input_tokens=20_000, output_tokens=2_000, feature="food_photo", path="tenant") for _ in range(10)],
        ai(7, feature="dna_insights", input_tokens=300_000, output_tokens=40_000, path="api"),
        {"user_id": 7, "category": "genome_compute", "units": 1800, "meta": {"job": "genome", "ok": True}},
        {"user_id": 7, "category": "genome_compute", "units": 60, "meta": {"job": "prs", "ok": True}},
        ai(9, path="operator_session", feature="dna_insights"),
        {"user_id": 9, "category": "genome_compute", "units": 900, "meta": {"job": "vcf", "ok": True}},
        {"user_id": None, "category": "genome_compute", "units": 60, "meta": {"job": "prs"}},
        {"user_id": 5, "category": "ai", "units": 1, "meta": json.dumps({"billing": "server",
                                                                          "input_tokens": 5})},
        # The 04:00 weather loop: a cost, but it doesn't make 11 active.
        {"user_id": 11, "category": "external_api", "units": 1, "occurred_at": AT,
         "meta": {"provider": "open_meteo", "endpoint": "forecast"}},
        *[{"user_id": 7, "category": "external_api", "units": 1, "occurred_at": AT,
           "meta": {"provider": "nominatim", "endpoint": "reverse"}} for _ in range(3)],
    ]


ACTIVE = {1, 2, 3, 4, 5, 6, 7, 8, 9, 10}


def _summary(events=None, since="2026-10-01T00:00:00+00:00"):
    snaps = [{"user_id": 7, "measured_on": "2026-10-10", "db_bytes_genome": 3 * C.GB,
              "db_bytes_other": 0, "file_bytes_genome": 2 * C.GB, "file_bytes_other": 0},
             {"user_id": 1, "measured_on": "2026-10-10", "db_bytes_genome": None,
              "db_bytes_other": C.GB // 10, "file_bytes_genome": 0, "file_bytes_other": 0}]
    return C.build_summary("2026-10", _events() if events is None else events, snaps,
                           active=ACTIVE, genome={7}, operators={9}, recording_since=since)


def test_summary_types_and_costs():
    s = _summary()
    by = {u["user_id"]: u for u in s["users"]}
    check("operator is typed operator", by[9]["type"] == "operator")
    check("genome user is typed genome", by[7]["type"] == "genome")
    check("the busiest is heavy (paid proxy)", by[6]["type"] == "heavy", by[6]["type"])
    check("the rest are free", all(by[u]["type"] == "free" for u in (1, 2, 3, 4, 5, 8, 10)),
          {u: by[u]["type"] for u in by})
    check("background work doesn't make anyone active", by[11]["type"] == "inactive" and not by[11]["active"])
    check("own login costs the server nothing", by[2]["ai_usd"] == 0 and by[2]["ai_calls_own"] == 1)
    check("tokens priced", abs(by[1]["ai_usd"] - (10_000 * 4 + 1_000 * 20) / 1e6) < 1e-6, by[1])
    check("measured and estimated kept apart",
          by[3]["measured_usd"] == 0 and by[3]["estimated_usd"] > 0)
    check("meta stored as a JSON string is read", by[5]["ai_calls_server"] == 1)
    mult, dbr = C.DEFAULT_RATES["storage_effective_multiplier"], 0.15 * 2
    check("storage: db at 2 copies, files at the volume price, x the multiplier",
          abs(by[7]["storage_usd"] - (3 * dbr + 2 * 0.15) * mult) < 1e-6, by[7])
    check("a partly measured snapshot is marked", by[1]["storage_complete"] is False)
    check("no per-person array marker", all("array" not in u for u in s["users"]))
    check("cash per person: only API-key AI", by[7]["cash_usd"] > 0 and by[6]["cash_usd"] == 0)


def test_one_time_kept_out_of_the_monthly_figure():
    s = _summary()
    by = {u["user_id"]: u for u in s["users"]}
    check("DNA insights are not in the monthly AI", by[7]["ai_usd"] == 0 and by[7]["ai_calls_server"] == 0)
    check("genome processing is not in the monthly figure",
          abs(by[7]["measured_usd"] - by[7]["storage_usd"] - by[7]["external_usd"]) < 1e-9)
    imports = {i["user_id"]: i for i in s["one_time"]["imports"]}
    machine_s = C.DEFAULT_RATES["machine_usd_per_month"] / C.SECONDS_PER_MONTH
    check("one-time: imports counted (the PRS re-run is not an import)", imports[7]["imports"] == 1)
    check("one-time: processing and insights priced",
          abs(imports[7]["compute_usd"] - 1860 * machine_s) < 1e-3 and imports[7]["insights_usd"] > 0)
    check("operators included and labeled", imports[9]["operator"] is True and imports[9]["imports"] == 1
          and imports[9]["insights_usd_estimated"] > 0)
    check("fewer than five imports: no median", s["one_time"]["too_few"] and s["one_time"]["median_import_usd"] is None)
    feats = {f["feature"]: f for f in s["by_feature"]}
    check("the feature table marks one-time work", feats["dna_insights"]["one_time"] is True)


def test_typical_rules():
    s = _summary()
    t = s["typical"]
    check("free: a median with n", t["free"]["n"] == 7 and t["free"]["median_measured_usd"] is not None, t["free"])
    check("measured and estimated medians are separate fields",
          "median_estimated_usd" in t["free"] and "median_measured_usd" in t["free"])
    for k in ("heavy", "genome"):
        check(f"{k}: fewer than five is 'too few', with the report's estimate",
              t[k]["too_few"] and t[k]["median_measured_usd"] is None and t[k]["doc_estimate"], t[k])
    check("operators in no group", sum(t[k]["n"] for k in t) == 9)
    s2 = _summary(since=None)
    check("nothing recorded yet: no typical figure, not $0",
          not s2["recorded"] and all(g["not_recorded"] and g["median_measured_usd"] is None
                                     for g in s2["typical"].values()))
    s3 = _summary(since="2026-11-03T00:00:00+00:00")
    check("a month before recording started is not recorded", not s3["recorded"])
    check("the summary says when recording started", s["recording_since"].startswith("2026-10-01"))


def test_two_views_never_added():
    s = _summary()
    cash = s["cash"]
    check("cash: fixed known plus metered",
          abs(cash["known_total_usd"] - (cash["fixed"]["known_usd"] + cash["metered_usd"])) < 0.01)
    check("cash per active user excludes operators", cash["active_users"] == 9)
    check("metered cash is only API-key spend", cash["metered_usd"] > 0)
    check("unit economics and cash are separate keys", "typical" in s and "cash" in s
          and "total_usd" not in s)
    check("shared costs are a row of their own, not a person",
          s["shared"] and s["shared"]["one_time"]["compute_seconds"] == 60
          and None not in {u["user_id"] for u in s["users"]})
    rv = s["reported_vs_tokens"]
    check("the reported-vs-list-price difference is reported", set(rv) == {"reported_usd", "at_list_price_usd",
                                                                           "difference_usd"})


def test_flags_are_data_driven():
    s = _summary()
    by = {f["key"]: f for f in s["flags"]}
    check("open-meteo busiest day against 10,000",
          by["open_meteo"]["value"] == 1 and by["open_meteo"]["limit"] == 10_000 and by["open_meteo"]["on"] == "2026-10-05")
    check("nominatim busiest second against 1", by["nominatim"]["value"] == 3 and by["nominatim"]["limit"] == 1)
    check("unmetered and partial storage are flagged", "unmetered_ai" in by and "storage_incomplete" in by)
    check("no standing paragraphs", not ({"subscription_ai", "broker_slots", "genome_machine",
                                         "volume_provisioned", "variants_table"} & set(by)))
    check("definitions shipped with the numbers", {"heavy", "active", "measured", "estimated"} <= set(s["definitions"]))
    check("on-screen copy has no internal identifiers",
          not any(re.search(r"\b[a-z]+_[a-z_]+\b", v) for v in s["definitions"].values()))


def test_no_addresses_in_the_answer():
    s = json.dumps(_summary(), default=str)
    check("no '@' anywhere in the summary", "@" not in s)


class _SnapConn:
    """Enough of a connection for snapshot_storage: two per-person tables,
    one of which (variants) times out."""

    def __init__(self):
        self.sql, self.writes, self.committed = [], [], 0

    def execute(self, sql, params=None):
        self.sql.append(sql)
        rows, rowcount = [], None
        if sql.startswith("SELECT c.relname"):
            rows = [{"name": "variants"}, {"name": "food_log"}]
        elif "pg_total_relation_size" in sql:
            rows = [{"b": 1000}]
        elif 'FROM public."variants"' in sql:
            raise RuntimeError("canceling statement due to statement timeout")
        elif 'FROM public."food_log"' in sql:
            rows = [{"user_id": 1, "n": 3}, {"user_id": 2, "n": 1}]
        elif sql.startswith("SELECT id, email FROM users"):
            rows = [{"id": 1, "email": "one@example.test"}, {"id": 2, "email": "two@example.test"}]
        elif sql.startswith("SELECT user_id, email FROM user_identities"):
            rows = []
        elif sql.startswith("INSERT INTO usage_storage_snapshots"):
            if params[0] in getattr(self, "deleted", set()):
                rowcount = 0
            else:
                self.writes.append(params)
                rowcount = 1

        class R:
            def fetchall(self_inner):
                return rows

            def fetchone(self_inner):
                return rows[0] if rows else None
        r = R()
        r.rowcount = rowcount
        return r

    def rollback(self):
        self.sql.append("ROLLBACK")

    def commit(self):
        self.committed += 1


def test_snapshot_records_failure_not_zero():
    conn = _SnapConn()
    saved = C.file_bytes_for
    C.file_bytes_for = lambda c, person: (_ for _ in ()).throw(OSError("unreadable")) \
        if person.user_id == 2 else {"file_bytes_genome": 0, "file_bytes_other": 10}
    try:
        out = C.snapshot_storage(conn)
    finally:
        C.file_bytes_for = saved
    by = {w[0]: w for w in conn.writes}
    check("a timed-out genome table leaves genome bytes NULL, not 0", by[1][2] is None and by[2][2] is None, by)
    check("other tables still measured", by[1][3] == 750 and by[2][3] == 250, by)
    check("row count NULL when any table failed", by[1][4] is None)
    check("an unreadable folder is NULL for that person only",
          by[2][5] is None and by[2][6] is None and by[1][6] == 10, by)
    check("the result counts failures", out["tables_failed"] == 1 and out["files_failed"] == 1, out)
    check("counts run under a statement timeout, reset afterwards",
          any(q.startswith("SET statement_timeout") for q in conn.sql)
          and any(q == "RESET statement_timeout" for q in conn.sql))
    check("addresses read once, not per person",
          sum(q.startswith("SELECT id, email FROM users") for q in conn.sql) == 1)


class _AddrConn:
    """users and user_identities, answering both load_person's queries and
    people_for_files'."""

    def __init__(self, users, identities):
        self.users, self.identities, self.reads = users, identities, []

    def execute(self, sql, params=None):
        self.reads.append(sql)
        if sql.startswith("SELECT id, email FROM users WHERE id"):
            rows = [{"id": i, "email": e} for i, e in self.users if i == params[0]]
        elif sql.startswith("SELECT email FROM user_identities WHERE user_id"):
            rows = [{"email": e} for u, e in self.identities if u == params[0]]
        elif sql.startswith("SELECT id, email FROM users"):
            rows = [{"id": i, "email": e} for i, e in self.users]
        elif sql.startswith("SELECT user_id, email FROM user_identities"):
            rows = [{"user_id": u, "email": e} for u, e in self.identities]
        else:
            raise AssertionError(sql)

        class R:
            def fetchall(self_inner):
                return rows
        return R()


def test_people_for_files_matches_load_person():
    from backend.services import account_data as A
    users = [(1, "Alex@Example.test"), (2, "alex@example.test"), (3, "jo@example.test"),
             (4, " padded@example.test "), (5, "")]
    identities = [(3, "shared@example.test"), (4, "shared@example.test"),
                  (1, "ALICE@example.test"), (3, "jo@example.test")]
    conn = _AddrConn(users, identities)
    fast = C.people_for_files(conn)
    for uid, _ in users:
        slow = A.load_person(_AddrConn(users, identities), uid)
        p = fast[uid]
        check(f"user {uid}: same addresses as load_person",
              (p.addresses, p.stored) == (slow.addresses, slow.stored), (p.addresses, slow.addresses))
        check(f"user {uid}: same 'someone else's' addresses",
              p.other_addresses == slow.other_addresses,
              (sorted(p.other_addresses ^ slow.other_addresses)))
        check(f"user {uid}: same upload folders", p.folder_names() == slow.folder_names())
    check("case-only twins: 1's folders are not taken as wholly 1's when 2 hashes the same",
          A.user_hash("alex@example.test") in {A.user_hash(a) for a in fast[1].other_addresses})


def test_snapshot_counts_rows_written():
    conn = _SnapConn()
    conn.deleted = {2}
    saved = C.file_bytes_for
    C.file_bytes_for = lambda c, person: {"file_bytes_genome": 0, "file_bytes_other": 0}
    try:
        out = C.snapshot_storage(conn)
    finally:
        C.file_bytes_for = saved
    check("an account deleted mid-snapshot isn't counted", out["people"] == 1, out)


def test_month_bounds():
    a, b = C.month_bounds("2026-12")
    check("December rolls into January", (a.year, a.month, b.year, b.month) == (2026, 12, 2027, 1))
    for bad in ("2026-13", "2026-1", "26-10", "x", "2026-10-01"):
        try:
            C.month_bounds(bad)
            check(f"{bad!r} refused", False)
        except ValueError:
            check(f"{bad!r} refused", True)


def test_genome_table_split():
    check("variants is genome", C.is_genome_table("variants"))
    check("derived genome tables are genome", all(C.is_genome_table(t) for t in
          ("user_allele_matches", "prs_scores", "pharmcat_diplotypes", "genome_sources")))
    check("food_log is not", not C.is_genome_table("food_log"))


# ─── the routes ──────────────────────────────────────────────────────

def _client(email):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.auth import dependencies as D
    from backend.auth.config import auth_config
    from backend.routers import costs as R
    app = FastAPI()
    app.include_router(R.router)
    if email:
        app.dependency_overrides[D.get_current_user_hidden] = lambda: D.User(
            email=email, name="", picture="", user_id=1)
    else:
        app.dependency_overrides[D.get_current_user_hidden] = lambda: None
    app.dependency_overrides[D.get_mcp_user_hidden] = lambda: None
    auth_config.is_operator = lambda e: e == "op@example.test"
    return TestClient(app), R


def test_routes_are_operator_only():
    from backend.auth.config import auth_config
    saved = auth_config.is_operator
    try:
        for who in (None, "person@example.test"):
            c, R = _client(who)
            label = who and "a signed-in non-operator" or "nobody"
            check(f"GET costs: 404 to {label}", c.get("/api/admin/costs").status_code == 404)
            check(f"POST snapshot: 404 to {label}", c.post("/api/admin/costs/snapshot").status_code == 404)
        c, R = _client("op@example.test")
        import backend.services.cost_model as CM
        seen = {}
        real_load = CM.load_summary

        class _Ctx:
            def __enter__(self):
                return object()

            def __exit__(self, *a):
                return False

        import backend.database as DB
        real_ctx = DB.get_db_context
        DB.get_db_context = lambda: _Ctx()
        CM.load_summary = lambda conn, m: {"month": seen.setdefault("month", m)}
        try:
            r = c.get("/api/admin/costs?month=2026-09")
            check("operator: 200", r.status_code == 200 and seen.get("month") == "2026-09", r.text)
            check("operator: the snapshot's state rides along",
                  set(r.json().get("snapshot", {})) == {"running", "finished_at", "error", "result"}, r.text)
            check("operator: a malformed month is a 400",
                  c.get("/api/admin/costs?month=sept").status_code == 400)
        finally:
            CM.load_summary = real_load
            DB.get_db_context = real_ctx
        for path in ("/api/internal/costs/snapshot", "/api/internal/costs/retention"):
            check(f"cron door {path}: 404 off loopback", c.post(path).status_code == 404)
        deps = {getattr(d.call, "__name__", "") for route in R.router.routes
                if getattr(route, "path", "").startswith("/api/admin/costs")
                for d in route.dependant.dependencies}
        check("admin routes depend on require_operator_hidden", "require_operator_hidden" in deps, deps)
    finally:
        auth_config.is_operator = saved


def test_app_machine_price_follows_fly_toml_and_docs():
    """One price in two constants, tied to the machine size and to the docs (HUD-429)."""
    import pathlib
    import re
    import tomllib
    root = pathlib.Path(__file__).resolve().parents[2]
    r = C.DEFAULT_RATES
    price = r["machine_usd_per_month"]
    check("genome processing and the fixed cost use the same app machine price",
          price == r["fixed_usd_per_month"]["app_machine"])
    if not (root / "fly.toml").exists():
        return
    vm = tomllib.loads((root / "fly.toml").read_text())["vm"][0]
    gb = int(vm["memory"].removesuffix("mb")) // 1024
    check("the price is performance-2x at fly.toml's memory, lhr list",
          vm["size"] == "performance-2x" and abs(price - (74.89 + (gb - 4) * 6.81)) < 0.01, (vm, price))
    recurring = (root / "docs" / "recurring.md").read_text()
    entry = recurring[recurring.index("- id: `fly/autome-app`"):][:1200]
    check("recurring.md prices the app machine the same",
          f"- Cost/month: ${price:.2f}" in entry, re.findall(r"- Cost/month: [^\n]*", entry)[:1])
    per_user = (root / "docs" / "cost-per-user.md").read_text()
    check("cost-per-user.md lists the same app and database prices",
          f"| ${price:.2f}/month |" in per_user
          and f"| ${r['fixed_usd_per_month']['db_machines']:.2f}/month |" in per_user)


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
