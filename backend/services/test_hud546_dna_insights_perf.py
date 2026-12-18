#!/usr/bin/env python3
"""HUD-546 tests: DNA Insights read performance, query budgets, APOE cache
isolation, twin-genome indistinguishability, invalidation hooks, and ETag/304.

Runs standalone or under `./scripts/test.sh` (pure SQLite + unit checks, zero
network calls, zero DNA insight regeneration).
"""

from __future__ import annotations

import json
import os
import pathlib
import sqlite3
import sys
import time
from typing import Any
from unittest.mock import patch

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@127.0.0.1:5432/test")
os.environ.setdefault("JWT_SECRET_KEY", "hud546-test-secret")

from starlette.requests import Request

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from backend.auth.dependencies import User
from backend.routers import insights as INS_ROUTER
from backend.services import biomarker_registry as BREG
from backend.services import disclosure as DISC
from backend.services import dna_insights as DNA_INS
from backend.services import dna_insights_cache as CACHE
from backend.services import dna_live_overlay as OVERLAY
from backend.services import insight_reconcile as RECONCILE

FAILS: list[str] = []


def check(name: str, cond: bool, detail: Any = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  ({detail})"))
    if not cond:
        FAILS.append(name)


def _req(path: str = "/api/dna/insights", inm: str | None = None) -> Request:
    headers = [(b"if-none-match", inm.encode("utf-8"))] if inm else []
    return Request({"type": "http", "method": "GET", "path": path, "headers": headers})


class _CountingConn:
    """Thin wrapper over sqlite3.Connection that counts SQL executions."""

    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn
        self.queries: list[str] = []

    def execute(self, sql: str, params=None):
        self.queries.append(" ".join(str(sql).split()))
        return self._conn.execute(sql, params) if params is not None else self._conn.execute(sql)

    def commit(self):
        return self._conn.commit()

    def close(self):
        return self._conn.close()


def _make_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    DISC.sqlite_functions(conn)
    conn.executescript("""
        CREATE TABLE user_preferences (
            user_id INTEGER NOT NULL,
            key TEXT NOT NULL,
            value TEXT,
            PRIMARY KEY (user_id, key)
        );
        CREATE TABLE dna_insights_runs (
            user_id INTEGER PRIMARY KEY,
            status TEXT NOT NULL DEFAULT 'none',
            progress INTEGER DEFAULT 0,
            progress_message TEXT,
            error_message TEXT,
            started_at TEXT,
            completed_at TEXT,
            heartbeat_at TEXT,
            updated_at TEXT,
            cancel_requested INTEGER DEFAULT 0
        );
        CREATE TABLE dna_insights (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            domain TEXT NOT NULL,
            rank INTEGER NOT NULL DEFAULT 0,
            title TEXT NOT NULL,
            verdict TEXT,
            confidence TEXT,
            body TEXT,
            action TEXT,
            sources TEXT,
            data_refs TEXT,
            generated_at TEXT,
            min_depth REAL,
            mean_depth REAL,
            evidence_tier TEXT,
            tier_rule TEXT,
            summary TEXT,
            technical_detail TEXT,
            what_would_change TEXT,
            prompt_version TEXT,
            model TEXT,
            payload_hash TEXT,
            annotation_set TEXT,
            apoe_disclosure_at_generation TEXT
        );
        CREATE TABLE gwas_associations (
            id INTEGER PRIMARY KEY,
            rsid TEXT,
            trait TEXT,
            mapped_trait TEXT,
            p_value REAL
        );
        CREATE TABLE user_allele_matches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            source TEXT NOT NULL,
            source_id INTEGER NOT NULL,
            rsid TEXT,
            copies INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE blood_test_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            test_date TEXT
        );
        CREATE TABLE blood_test_results (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            report_id INTEGER NOT NULL,
            biomarker_name TEXT,
            biomarker_category TEXT,
            canonical_id TEXT,
            value REAL,
            unit TEXT,
            reference_low REAL,
            reference_high REAL,
            flag TEXT,
            unresolved TEXT,
            value_comparator TEXT,
            range_comparator TEXT
        );
        CREATE TABLE glossary (
            term TEXT PRIMARY KEY,
            definition TEXT NOT NULL
        );
    """)
    return conn


def _seed_user(conn: sqlite3.Connection, uid: int, *, include_apoe_data: bool, apoe_pref: str = "hide") -> None:
    conn.execute(
        "INSERT OR REPLACE INTO user_preferences (user_id, key, value) VALUES (?, 'genome.apoe_disclosure', ?)",
        (uid, json.dumps(apoe_pref)),
    )
    conn.execute(
        "INSERT OR REPLACE INTO dna_insights_runs (user_id, status, progress, progress_message, started_at, completed_at) "
        "VALUES (?, 'complete', 100, 'Done', '2026-06-01T10:00:00Z', '2026-06-01T10:05:00Z')",
        (uid,),
    )
    # Identical non-APOE insights (with iron high + low conflicting pair to exercise reconcile)
    non_apoe = [
        (
            uid, "heart-metabolic", 1, "Higher LDL cholesterol tendency", "Higher LDL cholesterol",
            "established", "LDLR variant raises LDL cholesterol.", "Track LDL and ApoB.",
            json.dumps([{"rsid": "rs688", "source": "GWAS", "trait": "LDL cholesterol"}]),
            json.dumps([{"label": "Labs", "path": "/blood"}]),
            "2026-06-01", 32, 34, "T1", "r1", "Higher LDL cholesterol.", "Tech", "Repeat labs.",
            "2026-09-26.1", "claude", "h1", "a1", "hide",
        ),
        (
            uid, "nutrition-fitness", 2, "Higher iron absorption (HFE)", "Higher iron absorption",
            "established", "HFE H63D increases iron absorption and ferritin.", "Monitor ferritin.",
            json.dumps([{"rsid": "rs1799945", "source": "ClinVar", "detail": "HFE"}]),
            json.dumps([{"label": "Labs", "path": "/blood"}]),
            "2026-06-01", 30, 34, "T1", "r1", "Absorbs more iron and tends to run high ferritin.", "Tech", "Repeat iron panel.",
            "2026-09-26.1", "claude", "h2", "a1", "hide",
        ),
        (
            uid, "nutrition-fitness", 3, "Lower iron stores (TMPRSS6)", "Lower iron stores",
            "likely", "TMPRSS6 variant linked to lower ferritin and iron stores.", "Check iron if fatigued.",
            json.dumps([{"rsid": "rs855791", "source": "GWAS", "trait": "Serum iron"}]),
            json.dumps([{"label": "Labs", "path": "/blood"}]),
            "2026-06-01", 28, 33, "T2", "r2", "Lower iron stores and reduced ferritin.", "Tech", "Repeat iron panel.",
            "2026-09-26.1", "claude", "h3", "a1", "hide",
        ),
    ]
    if include_apoe_data:
        non_apoe.append((
            uid, "brain", 0, "APOE e3/e4 carrier", "Elevated Alzheimer's risk",
            "established", "One copy of APOE e4 increases Alzheimer's disease risk.", "Focus on vascular health.",
            json.dumps([{"rsid": "rs429358", "source": "APOE", "detail": "APOE e4"}]),
            "[]", "2026-06-01", 35, 36, "T1", "apoe", "APOE e4 carrier status.", "rs429358 T/C", "N/A",
            "2026-09-26.1", "claude", "h4", "a1", "show",
        ))
    conn.executemany(
        """INSERT INTO dna_insights (
            user_id, domain, rank, title, verdict, confidence, body, action, sources, data_refs,
            generated_at, min_depth, mean_depth, evidence_tier, tier_rule, summary, technical_detail,
            what_would_change, prompt_version, model, payload_hash, annotation_set, apoe_disclosure_at_generation
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        non_apoe,
    )

    # Shared non-APOE GWAS matches + optional APOE GWAS matches
    gwas_defs = [
        (1, "rs688", "LDL cholesterol", "LDL cholesterol", 1e-12),      # cited -> excluded
        (2, "rs855791", "Serum iron", "Serum iron", 1e-10),             # cited -> excluded
        (3, "rs100", "Height", "Standing height", 1e-15),               # tail #1
        (4, "rs101", "Height", "Standing height", 1e-11),               # tail #2 (same trait)
        (5, "rs102", "Resting heart rate", "", 1e-9),                   # tail #3 (empty mapped_trait -> falls back to trait)
        (6, "rs103", "Weak hit", "Weak hit", 1e-4),                     # p >= 5e-8 -> excluded
        (7, "rs429358", "Alzheimer's disease", "Alzheimer's disease", 1e-50),  # APOE rsid + trait
        (8, "rs999", "Late-onset Alzheimer's disease", "", 1e-20),      # APOE trait text only
    ]
    conn.executemany("INSERT OR IGNORE INTO gwas_associations VALUES (?,?,?,?,?)", gwas_defs)
    user_gwas = [1, 2, 3, 4, 5, 6] + ([7, 8] if include_apoe_data else [])
    for gid in user_gwas:
        rsid = next(g[1] for g in gwas_defs if g[0] == gid)
        conn.execute(
            "INSERT INTO user_allele_matches (user_id, source, source_id, rsid, copies) VALUES (?, 'gwas', ?, ?, 1)",
            (uid, gid, rsid),
        )

    # Identical blood test report
    cur = conn.execute("INSERT INTO blood_test_reports (user_id, test_date) VALUES (?, '2026-09-15')", (uid,))
    rid = cur.lastrowid
    conn.executemany(
        """INSERT INTO blood_test_results
           (report_id, biomarker_name, biomarker_category, canonical_id, value, unit, reference_low, reference_high, flag)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        [
            (rid, "LDL Cholesterol", "Lipids", "ldl_cholesterol", 118.0, "mg/dL", 0.0, 100.0, "H"),
            (rid, "Ferritin", "Iron", "ferritin", 180.0, "ng/mL", 30.0, 300.0, "N"),
        ],
    )
    conn.commit()


def test_query_budgets_and_etag_304() -> None:
    print("\ntest_query_budgets_and_etag_304")
    CACHE.clear_all_caches()
    raw = _make_db()
    _seed_user(raw, 101, include_apoe_data=True, apoe_pref="hide")
    user = User(user_id="101", email="u101@test", name="U101", picture="")

    # Cold miss
    c1 = _CountingConn(raw)
    r1 = INS_ROUTER.get_insights(request=_req(), user=user, conn=c1)
    check("cold GET /api/dna/insights returns 200 with private no-cache ETag",
          r1.status_code == 200
          and r1.headers.get("cache-control") == "private, no-cache"
          and str(r1.headers.get("etag", "")).startswith('W/"')
          and r1.headers.get("vary") == "Cookie, Authorization",
          dict(r1.headers))
    etag1 = r1.headers["etag"]
    body1 = json.loads(r1.body)
    check("cold response hides APOE insights and APOE GWAS tail",
          body1["apoe_hidden"] is True
          and all("APOE" not in ins["title"] for d in body1["domains"] for ins in d["insights"])
          and body1["gwas_tail"] == {"associations": 3, "traits": 2, "excluded_traits": 2},
          body1["gwas_tail"])
    check("cold response attaches live LDL overlay and reconciles Iron",
          any(ins.get("live_measurements") for d in body1["domains"] for ins in d["insights"])
          and len(body1["reconciliations"]) == 1
          and body1["reconciliations"][0]["topic"] == "iron",
          body1["reconciliations"])

    # Warm 200 hit
    c2 = _CountingConn(raw)
    r2 = INS_ROUTER.get_insights(request=_req(), user=user, conn=c2)
    check("warm 200 hit executes <= 2 SQL queries (live run + live APOE pref)",
          r2.status_code == 200 and len(c2.queries) <= 2 and r2.body == r1.body and r2.headers["etag"] == etag1,
          f"queries={len(c2.queries)}: {c2.queries}")

    # Warm 304 hit
    c3 = _CountingConn(raw)
    r3 = INS_ROUTER.get_insights(request=_req(inm=etag1), user=user, conn=c3)
    check("warm 304 hit returns 304 with empty body and <= 2 SQL queries",
          r3.status_code == 304 and r3.body == b"" and len(c3.queries) <= 2
          and r3.headers.get("cache-control") == "private, no-cache",
          f"status={r3.status_code} queries={len(c3.queries)}")

    # Glossary cache & ETag/304
    raw.execute("INSERT INTO glossary VALUES ('SNP', 'Single nucleotide polymorphism')")
    raw.commit()
    import contextlib

    @contextlib.contextmanager
    def _fake_ctx(cc):
        yield cc

    cg1 = _CountingConn(raw)
    with patch.object(INS_ROUTER, "get_db_context", lambda: _fake_ctx(cg1)):
        g1 = INS_ROUTER.get_glossary(request=_req("/api/dna/insights/glossary"), user=user)
    cg2 = _CountingConn(raw)
    with patch.object(INS_ROUTER, "get_db_context", lambda: _fake_ctx(cg2)):
        g2 = INS_ROUTER.get_glossary(
            request=_req("/api/dna/insights/glossary", inm=g1.headers["etag"]), user=user,
        )
    check("glossary cold caches and warm If-None-Match returns 304 with 0 SQL queries",
          g1.status_code == 200 and len(cg1.queries) == 1
          and g2.status_code == 304 and len(cg2.queries) == 0
          and g2.headers.get("cache-control") == "private, no-cache",
          (g1.status_code, len(cg1.queries), g2.status_code, len(cg2.queries)))

    # Transient DB error in glossary must NOT poison _GLOSSARY_CACHE
    CACHE.clear_all_caches()

    class _BoomConn:
        def execute(self, *_a, **_k):
            raise RuntimeError("transient db error")

    with patch.object(INS_ROUTER, "get_db_context", lambda: _fake_ctx(_BoomConn())):
        g_err = INS_ROUTER.get_glossary(request=_req("/api/dna/insights/glossary"), user=user)
    check("glossary DB error returns empty fallback without poisoning cache",
          g_err.status_code == 200 and json.loads(g_err.body) == {"terms": []}
          and len(CACHE._GLOSSARY_CACHE) == 0,
          (g_err.status_code, len(CACHE._GLOSSARY_CACHE)))


def test_apoe_isolation_and_twin_genomes() -> None:
    print("\ntest_apoe_isolation_and_twin_genomes")
    CACHE.clear_all_caches()
    raw = _make_db()
    # Twin genomes: user 201 carries APOE e4 insight + APOE GWAS hits; user 202 does not.
    _seed_user(raw, 201, include_apoe_data=True, apoe_pref="hide")
    _seed_user(raw, 202, include_apoe_data=False, apoe_pref="hide")
    u1 = User(user_id="201", email="twin1@test", name="T1", picture="")
    u2 = User(user_id="202", email="twin2@test", name="T2", picture="")

    # Populate u1 under apoe=show first to make sure show cache can NEVER bleed into hide
    raw.execute("UPDATE user_preferences SET value = '\"show\"' WHERE user_id = 201 AND key = 'genome.apoe_disclosure'")
    raw.commit()
    r_show = INS_ROUTER.get_insights(request=_req(), user=u1, conn=_CountingConn(raw))
    d_show = json.loads(r_show.body)
    check("u1 with apoe=show sees APOE insight and APOE GWAS tail (+2 hits)",
          d_show["apoe_hidden"] is False
          and any("APOE" in ins["title"] for d in d_show["domains"] for ins in d["insights"])
          and d_show["gwas_tail"]["associations"] == 5,
          d_show["gwas_tail"])

    # Out-of-band DB toggle back to hide (WITHOUT calling invalidate) must immediately isolate!
    raw.execute("UPDATE user_preferences SET value = '\"hide\"' WHERE user_id = 201 AND key = 'genome.apoe_disclosure'")
    raw.commit()
    r_hide_1 = INS_ROUTER.get_insights(request=_req(), user=u1, conn=_CountingConn(raw))
    r_hide_2 = INS_ROUTER.get_insights(request=_req(), user=u2, conn=_CountingConn(raw))
    d1 = json.loads(r_hide_1.body)
    d2 = json.loads(r_hide_2.body)

    def _strip_ids(payload: dict) -> dict:
        out = json.loads(json.dumps(payload))
        for dom in out["domains"]:
            for ins in dom["insights"]:
                ins.pop("id", None)
        for rec in out["reconciliations"]:
            rec.pop("lab_agrees_with", None)
            for f in rec.get("findings", []):
                f.pop("insight_id", None)
            rec["other_finding_ids"] = []
        return out

    check("out-of-band APOE toggle immediately switches bucket and drops APOE",
          d1["apoe_hidden"] is True and r_hide_1.headers["etag"] != r_show.headers["etag"]
          and all("APOE" not in ins["title"] for d in d1["domains"] for ins in d["insights"]),
          d1["gwas_tail"])
    check("twin genomes under apoe=hide are indistinguishable (cold)",
          _strip_ids(d1) == _strip_ids(d2),
          (d1["gwas_tail"], d2["gwas_tail"]))
    # Warm repeat check for twin genomes
    r_hide_1_warm = INS_ROUTER.get_insights(request=_req(), user=u1, conn=_CountingConn(raw))
    r_hide_2_warm = INS_ROUTER.get_insights(request=_req(), user=u2, conn=_CountingConn(raw))
    check("twin genomes under apoe=hide remain indistinguishable (warm)",
          _strip_ids(json.loads(r_hide_1_warm.body)) == _strip_ids(json.loads(r_hide_2_warm.body)))
    check("distinct users have distinct ETags (scoped by user_id)",
          r_hide_1.headers["etag"] != r_hide_2.headers["etag"])


def test_invalidation_running_bypass_and_bounds() -> None:
    print("\ntest_invalidation_running_bypass_and_bounds")
    CACHE.clear_all_caches()
    raw = _make_db()
    _seed_user(raw, 301, include_apoe_data=False, apoe_pref="hide")
    _seed_user(raw, 302, include_apoe_data=False, apoe_pref="hide")
    u1 = User(user_id="301", email="u301@test", name="U301", picture="")
    u2 = User(user_id="302", email="u302@test", name="U302", picture="")

    INS_ROUTER.get_insights(request=_req(), user=u1, conn=_CountingConn(raw))
    INS_ROUTER.get_insights(request=_req(), user=u2, conn=_CountingConn(raw))

    # Lab-only invalidation (include_gwas_tail=False) evicts u1 response, keeps u1 gwas_tail and u2 response
    raw.execute("UPDATE blood_test_results SET value = 155.0 WHERE canonical_id = 'ldl_cholesterol' AND report_id = (SELECT id FROM blood_test_reports WHERE user_id = 301)")
    raw.commit()
    CACHE.invalidate_dna_insights_cache(301, include_gwas_tail=False)

    c_u2 = _CountingConn(raw)
    INS_ROUTER.get_insights(request=_req(), user=u2, conn=c_u2)
    check("invalidating user 301 preserves user 302 cache", len(c_u2.queries) <= 2, len(c_u2.queries))

    c_u1 = _CountingConn(raw)
    r_u1 = INS_ROUTER.get_insights(request=_req(), user=u1, conn=c_u1)
    d_u1 = json.loads(r_u1.body)
    ldl_vals = [
        m["value"]
        for d in d_u1["domains"]
        for ins in d["insights"]
        for m in ins.get("live_measurements", [])
        if "LDL" in m["marker"]
    ]
    check("lab-only invalidation refreshes live overlay value without re-running gwas_tail SQL",
          155.0 in ldl_vals and not any("user_allele_matches" in q for q in c_u1.queries),
          (ldl_vals, c_u1.queries))

    # Generating status bypasses cache so live progress polling always reads fresh
    raw.execute("UPDATE dna_insights_runs SET status = 'generating', progress = 42, progress_message = 'Batch 4/10' WHERE user_id = 301")
    raw.commit()
    c_gen = _CountingConn(raw)
    with patch.object(INS_ROUTER, "heal_stale_run", lambda *_a, **_k: False):
        r_gen = INS_ROUTER.get_insights(request=_req(), user=u1, conn=c_gen)
    d_gen = json.loads(r_gen.body)
    check("generating status bypasses cache and returns live progress",
          d_gen["status"] == "generating" and d_gen["progress"] == 42 and len(c_gen.queries) > 2,
          (d_gen["status"], d_gen["progress"], len(c_gen.queries)))

    # Completing run with new completed_at self-invalidates stale run_stamp
    raw.execute("UPDATE dna_insights_runs SET status = 'complete', progress = 100, completed_at = '2026-06-02T12:00:00Z' WHERE user_id = 301")
    raw.commit()
    r_done = INS_ROUTER.get_insights(request=_req(), user=u1, conn=_CountingConn(raw))
    check("completed run with updated stamp refreshes cleanly", json.loads(r_done.body)["status"] == "complete")

    # Bounded LRU eviction check
    CACHE.clear_all_caches()
    for i in range(CACHE.RESPONSE_CACHE_MAX_ENTRIES + 25):
        CACHE.store_cached_insights(
            None, i, apoe_hidden=True, run_stamp=("complete", None, None), payload={"i": i},
        )
    check("response cache stays bounded at RESPONSE_CACHE_MAX_ENTRIES",
          len(CACHE._RESPONSE_CACHE) == CACHE.RESPONSE_CACHE_MAX_ENTRIES,
          len(CACHE._RESPONSE_CACHE))
    CACHE.clear_all_caches()


def test_gwas_tail_sql_parity() -> None:
    print("\ntest_gwas_tail_sql_parity")
    CACHE.clear_all_caches()
    raw = _make_db()
    _seed_user(raw, 401, include_apoe_data=True, apoe_pref="hide")
    cited = {"LDL cholesterol", "Serum iron"}

    for hidden in (True, False):
        CACHE.clear_all_caches()
        new_res = INS_ROUTER._query_gwas_tail(raw, 401, hidden=hidden, cited_traits=cited)
        # Reference ungrouped SQL
        params: list[Any] = [401]
        gate = ""
        if hidden:
            gate = (f" AND lower(COALESCE(m.rsid, '')) NOT IN ({', '.join(repr(r) for r in DISC.HIDDEN_RSIDS)})"
                    f" AND NOT {DISC.text_sql(('g.trait', 'g.mapped_trait'))}")
        marks = ", ".join("?" for _ in cited)
        params.extend(sorted(cited))
        ref = raw.execute(f"""
            SELECT COUNT(*) AS n,
                   COUNT(DISTINCT COALESCE(NULLIF(g.mapped_trait, ''), g.trait)) AS traits
            FROM user_allele_matches m
            JOIN gwas_associations g ON g.id = m.source_id
            WHERE m.user_id = ? AND m.source = 'gwas' AND m.copies >= 1 AND g.p_value < 5e-8
              AND COALESCE(NULLIF(g.mapped_trait, ''), g.trait) NOT IN ({marks})
              {gate}
        """, params).fetchone()
        expected = {"associations": ref["n"], "traits": ref["traits"], "excluded_traits": len(cited)}
        check(f"gwas_tail grouped query matches ungrouped reference (hidden={hidden})",
              new_res == expected, (new_res, expected))


def test_biomarker_registry_and_overlay_and_reconcile() -> None:
    print("\ntest_biomarker_registry_and_overlay_and_reconcile")
    # Verify O(1) canonical_of matches linear scan on all SEED_ALIASES + unknowns + glued strings
    def _ref_canonical_of(raw_name: str, unit=None):
        if not raw_name:
            return None
        for cand in (raw_name, BREG.strip_glued_value(raw_name)):
            key = cand.lower().strip()
            if BREG._little_a(cand):
                return BREG.for_unit(BREG._little_a(cand), unit)
            if key in BREG.SEED_ALIASES:
                return BREG.for_unit(BREG.SEED_ALIASES[key], unit)
            norm = BREG.normalize(cand)
            for alias, cid in BREG.SEED_ALIASES.items():
                if BREG.normalize(alias) == norm and not BREG._ANY_PAREN_A.search(alias):
                    return BREG.for_unit(cid, unit)
        return None

    samples = list(BREG.SEED_ALIASES.keys())[:80] + [
        "LDL-Cholesterol (Direct)", "Vitamin D, 25-OH", "Creatine Kinase 310 U/L",
        "Lp(a)", "Apolipoprotein A1", "Completely Unknown Marker XYZ", "",
    ]
    mismatches = [s for s in samples if BREG.canonical_of(s) != _ref_canonical_of(s)]
    check("O(1) biomarker_registry.canonical_of matches linear scan 100%", not mismatches, mismatches)

    # Speed: 1,000 unknown lookups against the linear scan they replaced, on
    # the same machine at the same moment. A fixed 50 ms bound failed ship.sh's
    # gate on a box busy with the full suite (HUD-558); a ratio holds under load.
    def _time(fn):
        t0 = time.perf_counter()
        for i in range(1000):
            fn(f"Custom Marker {i}")
        return (time.perf_counter() - t0) * 1000.0
    # Best of 5 for the 2 ms side, so one scheduler stall can't fail it.
    fast_ms = min(_time(BREG.canonical_of) for _ in range(5))
    ref_ms = _time(_ref_canonical_of)
    check("1,000 unknown canonical_of lookups at least 4x faster than the linear scan",
          fast_ms * 4 < ref_ms, f"{fast_ms:.1f}ms vs {ref_ms:.1f}ms")

    # Reconcile query budget: multiple conflicting topics execute at most 1 SQL query
    raw = _make_db()
    _seed_user(raw, 501, include_apoe_data=False, apoe_pref="hide")
    insights = [
        {"id": 1, "title": "Higher iron", "verdict": "Higher iron absorption", "summary": "Absorbs more iron.", "evidence_tier": "T1", "confidence": "established"},
        {"id": 2, "title": "Lower iron", "verdict": "Lower iron stores", "summary": "Lower ferritin.", "evidence_tier": "T2", "confidence": "likely"},
        {"id": 3, "title": "Higher LDL", "verdict": "Higher LDL", "summary": "Elevated LDL cholesterol.", "evidence_tier": "T1", "confidence": "established"},
        {"id": 4, "title": "Lower LDL", "verdict": "Lower LDL", "summary": "Reduced LDL cholesterol.", "evidence_tier": "T2", "confidence": "likely"},
    ]
    c = _CountingConn(raw)
    cards = RECONCILE.reconcile(c, "501", insights)
    check("reconcile batches multiple conflicting topics into 1 SQL query",
          len(cards) == 2 and len(c.queries) == 1,
          (len(cards), len(c.queries)))

    # Overlay pre-indexed attach matches standalone match_live_measurements 1:1
    labs = [
        {"marker": "LDL Cholesterol", "value": 118.0, "unit": "mg/dL", "flag": "H", "date": "2026-09-15"},
        {"marker": "Ferritin", "value": 180.0, "unit": "ng/mL", "flag": "N", "date": "2026-09-15"},
    ]
    ins_a = [{"id": 1, "title": "LDL cholesterol", "verdict": "Higher LDL", "summary": "", "body": "", "technical_detail": "", "generated_at": "2026-06-01", "data_refs": [{"label": "Labs", "path": "/blood"}]}]
    expected_m = OVERLAY.match_live_measurements(ins_a[0], labs)
    OVERLAY.attach_live_overlays(ins_a, labs)
    check("pre-indexed attach_live_overlays matches match_live_measurements 1:1",
          ins_a[0]["live_measurements"] == expected_m and ins_a[0]["data_refs"][0]["path"].startswith("/blood?biomarker="),
          ins_a[0])


def test_source_guards_and_invalidation_wiring() -> None:
    print("\ntest_source_guards_and_invalidation_wiring")
    # Never bump PROMPT_VERSION or regenerate insights!
    check("DNA insights PROMPT_VERSION untouched (no forced regeneration)",
          DNA_INS.PROMPT_VERSION == "2026-09-26.1", DNA_INS.PROMPT_VERSION)

    # Every mutation path wires invalidate_dna_insights_cache
    for rel in (
        "backend/services/dna_insights.py",
        "backend/services/genome_store.py",
        "backend/services/account_data.py",
        "backend/routers/upload.py",
        "backend/routers/blood_tests.py",
        "backend/routers/biomarkers.py",
        "backend/routers/preferences.py",
    ):
        src = (ROOT / rel).read_text(encoding="utf-8")
        check(f"{rel} calls invalidate_dna_insights_cache",
              "invalidate_dna_insights_cache" in src)

    biomarkers_src = (ROOT / "backend/routers/biomarkers.py").read_text(encoding="utf-8")
    check("biomarkers.py approve_alias invalidates globally (None, include_gwas_tail=False)",
          "invalidate_dna_insights_cache(None, include_gwas_tail=False)" in biomarkers_src)

    sec = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    check("SECURITY.md documents dna_insights_cache.py bounds & invalidation",
          "backend/services/dna_insights_cache.py" in sec and "_RESPONSE_CACHE" in sec)


def main() -> int:
    test_query_budgets_and_etag_304()
    test_apoe_isolation_and_twin_genomes()
    test_invalidation_running_bypass_and_bounds()
    test_gwas_tail_sql_parity()
    test_biomarker_registry_and_overlay_and_reconcile()
    test_source_guards_and_invalidation_wiring()
    print()
    if FAILS:
        print(f"{len(FAILS)} failed: {', '.join(FAILS)}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
