#!/usr/bin/env python3
"""Unit tests for HUD-539 unified insights findings backend.

Hand-rolled, no pytest: `python backend/routers/test_unified_insights.py`.

Covers:
  - Migration m263 idempotency on SQLite (correlation_keys + life_insight_state)
  - Registry & RLS declarations (account_data, dna_server, disclosure.ROUTES, app_rls)
  - Deterministic, opaque `life_insight_key(title)`
  - `_clean_insight()` strict `correlation_keys` validation, dedupe, and order
  - `build_context()` `verified_correlations[].key` and APOE-safe `dismissed_findings`
    from `life_insight_state` and `user_preferences` (`correlations.dismissed`)
  - `POST /api/insights/life/state` pin/unpin/dismiss/undismiss, validation, isolation
  - `GET /api/insights/life` (`include_dismissed`, `dismissed_count`, `total`,
    `key`, `correlation_keys`, `pinned`, `dismissed`, APOE filtering BEFORE counts)
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import types
from pathlib import Path

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(1, str(ROOT / "mcp_server"))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("JWT_SECRET_KEY", "unified-insights-unit-test")

try:
    import sentry_sdk  # noqa: F401
except ImportError:  # pragma: no cover
    sys.modules["sentry_sdk"] = types.ModuleType("sentry_sdk")

from fastapi import HTTPException  # noqa: E402

from backend.auth.dependencies import User  # noqa: E402
from backend.migrations import m263_unified_insights_findings as M263  # noqa: E402
from backend.routers import life_insights as R  # noqa: E402
from backend.services import account_data as AD  # noqa: E402
from backend.services import app_rls as AR  # noqa: E402
from backend.services import disclosure as DISC  # noqa: E402
from backend.services import life_insights as LI  # noqa: E402

failures: list[str] = []


def check(name: str, cond: bool, detail="") -> None:
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {str(detail)[:350]}")
        failures.append(name)


def _make_sqlite_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE users (
            id INTEGER PRIMARY KEY,
            email TEXT UNIQUE NOT NULL
        );
        CREATE TABLE user_preferences (
            user_id INTEGER NOT NULL,
            key TEXT NOT NULL,
            value TEXT,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (user_id, key)
        );
        CREATE TABLE life_insights (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            domain TEXT NOT NULL,
            title TEXT NOT NULL,
            verdict TEXT NOT NULL,
            confidence TEXT NOT NULL,
            leverage TEXT NOT NULL DEFAULT 'high',
            body TEXT NOT NULL,
            action TEXT,
            evidence TEXT NOT NULL DEFAULT '[]',
            data_refs TEXT NOT NULL DEFAULT '[]',
            rank REAL DEFAULT 0,
            generated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            apoe_disclosure_at_generation TEXT
        );
        CREATE TABLE life_insights_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            run_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            domain TEXT NOT NULL,
            title TEXT NOT NULL,
            verdict TEXT NOT NULL,
            confidence TEXT NOT NULL,
            body TEXT NOT NULL,
            action TEXT,
            evidence TEXT NOT NULL DEFAULT '[]',
            data_refs TEXT NOT NULL DEFAULT '[]'
        );
        CREATE TABLE life_insights_runs (
            user_id INTEGER PRIMARY KEY,
            status TEXT NOT NULL DEFAULT 'none',
            progress INTEGER DEFAULT 0,
            progress_message TEXT,
            error_message TEXT,
            started_at TIMESTAMP,
            completed_at TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            cancel_requested BOOLEAN DEFAULT 0
        );
        CREATE TABLE life_narrative (
            user_id INTEGER PRIMARY KEY,
            content TEXT NOT NULL,
            generated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        INSERT INTO users (id, email) VALUES (1, 'a@example.com'), (2, 'b@example.com');
    """)
    M263.migrate(conn)
    return conn


def test_m263_idempotent_and_registered():
    import dna_server as D

    conn = _make_sqlite_db()
    try:
        # Running a second time must be idempotent.
        M263.migrate(conn)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(life_insights)").fetchall()}
        check("m263 adds correlation_keys to life_insights", "correlation_keys" in cols, cols)
        state_cols = {r[1] for r in conn.execute("PRAGMA table_info(life_insight_state)").fetchall()}
        check("m263 creates life_insight_state with expected columns",
              {"user_id", "insight_key", "pinned", "dismissed", "updated_at"} <= state_cols, state_cols)
    finally:
        conn.close()

    check("m263 MIGRATION_VERSION == 263", M263.MIGRATION_VERSION == 263)
    check("life_insight_state in account_data.BY_USER_ID", "life_insight_state" in AD.BY_USER_ID)
    check("life_insight_state in account_data.DICTIONARY", "life_insight_state" in AD.DICTIONARY)
    check("life_insight_state in dna_server._SQL_OWNED_TABLES", "life_insight_state" in D._SQL_OWNED_TABLES)
    check("POST /api/insights/life/state registered in disclosure.ROUTES",
          ("POST", "/api/insights/life/state") in DISC.ROUTES)

    rels = {"life_insight_state": {"kind": "r", "has_user_id": True}}
    want = AR.desired(rels, owned={"life_insight_state"}, parent_owned={}, shared=set(), carried={})
    check("app_rls enables RLS + hh_app_own_rows + hh_ops + account.delete on life_insight_state",
          "life_insight_state" in want.rls
          and AR.P_OWN in want.policies["life_insight_state"]
          and want.grants[("life_insight_state", AR.APP)] == AR.DML
          and AR.P_OPS in want.policies["life_insight_state"]
          and AR.P_OPS_DELETE in want.policies["life_insight_state"])


def test_life_insight_key_deterministic_and_opaque():
    k1 = LI.life_insight_key("Late Alcohol Hurts Deep Sleep")
    k2 = LI.life_insight_key("  late   alcohol hurts deep sleep  ")
    k3 = LI.life_insight_key("Protein intake lags training volume")
    check("key matches life:<16-hex>", bool(LI.LIFE_INSIGHT_KEY_RE.fullmatch(k1)), k1)
    check("normalized whitespace/case yields identical key", k1 == k2, (k1, k2))
    check("distinct titles yield distinct keys", k1 != k3, (k1, k3))
    apoe_k = LI.life_insight_key("APOE e4 Alzheimer risk")
    check("key is opaque and carries no health/APOE text",
          "apoe" not in apoe_k.lower() and "alzheimer" not in apoe_k.lower()
          and bool(LI.LIFE_INSIGHT_KEY_RE.fullmatch(apoe_k)), apoe_k)


def test_clean_insight_validates_correlation_keys():
    data = {
        "orientation": {"today": "2026-12-07"},
        "record": {
            "nutrition": {"protein_g_28d": 110.0},
            "verified_correlations": [
                {"key": "aaaa1111bbbb2222", "headline": "Alcohol -> HRV"},
                {"key": "cccc3333dddd4444", "headline": "Caffeine -> Deep sleep"},
            ],
        },
    }
    raw = {
        "domain": "sleep-recovery",
        "title": "Evening drinks suppress overnight HRV",
        "verdict": "Even two drinks drop overnight HRV by 8 ms.",
        "confidence": "likely",
        "body": "Across 180 nights, drinking days cut HRV and sleep efficiency.",
        "action": "Keep weeknights alcohol-free.",
        "evidence": [{"domain": "food_log", "detail": "110.0 g", "source": "record.nutrition.protein_g_28d"}],
        "data_refs": ["food_log"],
        "correlation_keys": [
            "cccc3333dddd4444",
            "hallucinated9999",
            "aaaa1111bbbb2222",
            "cccc3333dddd4444",  # duplicate
            123,
            None,
        ],
    }
    cleaned = LI._clean_insight(raw, data)
    check("insight cleaned successfully", cleaned is not None)
    check("hallucinated keys dropped, duplicates removed, order preserved",
          cleaned and json.loads(cleaned["correlation_keys"]) == ["cccc3333dddd4444", "aaaa1111bbbb2222"],
          cleaned)

    raw_none = dict(raw, correlation_keys="not-a-list")
    cleaned2 = LI._clean_insight(raw_none, data)
    check("non-list correlation_keys falls back to empty list",
          cleaned2 and json.loads(cleaned2["correlation_keys"]) == [], cleaned2)


def test_dismissed_findings_context_apoe_safe():
    conn = _make_sqlite_db()
    try:
        k_sleep = LI.life_insight_key("Alcohol cuts deep sleep")
        k_apoe = LI.life_insight_key("APOE e4 cardiovascular risk")
        k_hist = LI.life_insight_key("Creatine raises serum creatinine")
        k_other = LI.life_insight_key("Other user dismissed finding")

        conn.execute(
            "INSERT INTO life_insights (user_id, domain, title, verdict, confidence, body, apoe_disclosure_at_generation) "
            "VALUES (1, 'sleep-recovery', 'Alcohol cuts deep sleep', 'HRV drops', 'likely', 'Body', 'hide')"
        )
        conn.execute(
            "INSERT INTO life_insights (user_id, domain, title, verdict, confidence, body, apoe_disclosure_at_generation) "
            "VALUES (1, 'longevity', 'APOE e4 cardiovascular risk', 'APOE e4 noted', 'likely', 'Discuss APOE status', 'show')"
        )
        conn.execute(
            "INSERT INTO life_insights_history (user_id, domain, title, verdict, confidence, body) "
            "VALUES (1, 'nutrition', 'Creatine raises serum creatinine', 'Benign rise', 'likely', 'Body')"
        )
        conn.execute(
            "INSERT INTO life_insight_state (user_id, insight_key, pinned, dismissed) VALUES "
            "(1, ?, 0, 1), (1, ?, 0, 1), (1, ?, 0, 1), (2, ?, 0, 1)",
            (k_sleep, k_apoe, k_hist, k_other),
        )
        conn.execute(
            "INSERT INTO user_preferences (user_id, key, value) VALUES "
            "(1, 'correlations.dismissed', ?), (2, 'correlations.dismissed', ?)",
            (json.dumps(["1111222233334444", "5555666677778888"]), json.dumps(["9999aaaabbbbcccc"])),
        )
        conn.commit()

        dismissed_corrs = [
            {"key": "1111222233334444", "headline": "Late caffeine lowers deep sleep", "dismissed": True},
            {"key": "eeee1111ffff2222", "headline": "APOE e4 modifies lipid response", "dismissed": True},
        ]

        hidden_list = LI._load_dismissed_findings(
            conn, 1, apoe_hidden=True, dismissed_correlations=dismissed_corrs
        )
        keys_hidden = {x["key"] for x in hidden_list}
        dump_hidden = json.dumps(hidden_list).lower()
        check("APOE-hidden dismissed list includes non-APOE life + history + correlation keys",
              {k_sleep, k_hist, "1111222233334444", "5555666677778888"} == keys_hidden, hidden_list)
        check("APOE-hidden dismissed list drops APOE life key and APOE correlation completely",
              k_apoe not in keys_hidden and "eeee1111ffff2222" not in keys_hidden and "apoe" not in dump_hidden,
              hidden_list)
        check("other user's dismissed keys never leak into user 1",
              k_other not in keys_hidden and "9999aaaabbbbcccc" not in keys_hidden, hidden_list)
        sleep_entry = next(x for x in hidden_list if x["key"] == k_sleep)
        check("dismissed life entry carries visible title", sleep_entry.get("title") == "Alcohol cuts deep sleep", sleep_entry)
        corr_entry = next(x for x in hidden_list if x["key"] == "1111222233334444")
        check("dismissed correlation entry carries headline",
              corr_entry.get("headline") == "Late caffeine lowers deep sleep", corr_entry)

        shown_list = LI._load_dismissed_findings(
            conn, 1, apoe_hidden=False, dismissed_correlations=dismissed_corrs
        )
        keys_shown = {x["key"] for x in shown_list}
        check("APOE-shown dismissed list includes APOE items",
              k_apoe in keys_shown and "eeee1111ffff2222" in keys_shown, shown_list)
    finally:
        conn.close()


def test_router_state_and_get_life_insights():
    conn = _make_sqlite_db()
    # Stub heal_stale_run (uses PG EXTRACT(EPOCH FROM ...)) for SQLite unit test.
    saved_heal = R.heal_stale_run
    R.heal_stale_run = lambda c, uid: False
    try:
        u1 = User(user_id=1, email="a@example.com", name="Alice", picture="")
        u2 = User(user_id=2, email="b@example.com", name="Bob", picture="")

        # Seed insights for user 1 (2 normal + 1 APOE) and user 2 (1 normal).
        conn.execute("""
            INSERT INTO life_insights
                (user_id, domain, title, verdict, confidence, body, evidence, data_refs, correlation_keys, rank, apoe_disclosure_at_generation)
            VALUES
                (1, 'sleep-recovery', 'Alcohol hurts HRV', 'HRV drops 8 ms', 'likely', 'Body 1', '[]', '["sleep"]', '["aaaa1111bbbb2222"]', -1.0, 'hide'),
                (1, 'nutrition', 'Protein gap on lift days', '30g short', 'established', 'Body 2', '[]', '["food_log"]', '[]', 0.0, 'hide'),
                (1, 'longevity', 'APOE e4 lipid vigilance', 'Discuss APOE e4 with clinician', 'likely', 'APOE status matters.', '[]', '["dna"]', '[]', 0.0, 'show'),
                (2, 'nutrition', 'User 2 insight', 'Only for user 2', 'likely', 'Secret', '[]', '[]', '[]', 0.0, 'hide')
        """)
        # User 1 has APOE hidden by default (no preference row -> default hide).
        conn.commit()

        k1 = LI.life_insight_key("Alcohol hurts HRV")
        k2 = LI.life_insight_key("Protein gap on lift days")
        k_apoe = LI.life_insight_key("APOE e4 lipid vigilance")

        # Validate invalid keys rejected with 400.
        for bad_key in ("", "life:not-hex!", "aaaa1111bbbb2222", "life:1234", "life:" + "a" * 32, "APOE e4"):
            try:
                R.update_life_insight_state(R.LifeInsightStateUpdate(key=bad_key, action="pin"), user=u1, conn=conn)
                check(f"bad key rejected: {bad_key!r}", False)
            except HTTPException as exc:
                check(f"bad key rejected with 400: {bad_key!r}", exc.status_code == 400, exc.status_code)

        # Pin k1 -> pinned=True, dismissed=False.
        res = R.update_life_insight_state(R.LifeInsightStateUpdate(key=k1, action="pin"), user=u1, conn=conn)
        check("pin returns pinned=True, dismissed=False",
              res == {"ok": True, "key": k1, "pinned": True, "dismissed": False}, res)

        # Dismiss k1 -> automatically unpins!
        res = R.update_life_insight_state(R.LifeInsightStateUpdate(key=k1, action="dismiss"), user=u1, conn=conn)
        check("dismiss unpins atomically",
              res == {"ok": True, "key": k1, "pinned": False, "dismissed": True}, res)

        # Pin k2 for u1, and dismiss the APOE insight for u1 (simulating dismissed while APOE was shown).
        R.update_life_insight_state(R.LifeInsightStateUpdate(key=k2, action="pin"), user=u1, conn=conn)
        R.update_life_insight_state(R.LifeInsightStateUpdate(key=k_apoe, action="dismiss"), user=u1, conn=conn)

        # User 2 dismissing k2 must NOT affect user 1.
        R.update_life_insight_state(R.LifeInsightStateUpdate(key=k2, action="dismiss"), user=u2, conn=conn)

        # GET /api/insights/life (include_dismissed=False, APOE hidden):
        # Should see ONLY k2 (pinned=True, dismissed=False), total=1, dismissed_count=1 (NOT 2 — APOE row hidden!).
        resp = R.get_life_insights(include_dismissed=False, user=u1, conn=conn)
        all_ins = [i for d in resp["domains"] for i in d["insights"]]
        check("include_dismissed=False hides dismissed and APOE rows",
              resp["total"] == 1 and len(all_ins) == 1 and all_ins[0]["key"] == k2, resp)
        check("APOE filtering happens BEFORE dismissed_count (1, not 2)",
              resp["dismissed_count"] == 1, resp["dismissed_count"])
        check("pinned flag reflects user 1 state, unaffected by user 2",
              all_ins[0]["pinned"] is True and all_ins[0]["dismissed"] is False, all_ins[0])

        # GET /api/insights/life?include_dismissed=true (APOE still hidden):
        # Should see k1 (dismissed=True, correlation_keys=["aaaa1111bbbb2222"]) and k2 (pinned=True),
        # still NO APOE row, total=2, dismissed_count=1!
        resp_all = R.get_life_insights(include_dismissed=True, user=u1, conn=conn)
        all_ins2 = {i["key"]: i for d in resp_all["domains"] for i in d["insights"]}
        check("include_dismissed=True includes dismissed visible rows, keeps APOE hidden",
              resp_all["total"] == 2 and resp_all["dismissed_count"] == 1
              and set(all_ins2) == {k1, k2} and k_apoe not in all_ins2, resp_all)
        check("correlation_keys parsed on insight",
              all_ins2[k1]["correlation_keys"] == ["aaaa1111bbbb2222"]
              and all_ins2[k1]["dismissed"] is True and all_ins2[k1]["pinned"] is False, all_ins2[k1])

        # Now flip APOE preference to 'show' -> dismissed_count becomes 2!
        conn.execute(
            "INSERT INTO user_preferences (user_id, key, value) VALUES (1, 'genome.apoe_disclosure', '\"show\"')"
        )
        conn.commit()
        resp_apoe_show = R.get_life_insights(include_dismissed=False, user=u1, conn=conn)
        check("when APOE is shown, dismissed APOE insight is counted in dismissed_count",
              resp_apoe_show["total"] == 1 and resp_apoe_show["dismissed_count"] == 2, resp_apoe_show)

        # Undismiss k1, unpin k2
        res_u = R.update_life_insight_state(R.LifeInsightStateUpdate(key=k1, action="undismiss"), user=u1, conn=conn)
        res_up = R.update_life_insight_state(R.LifeInsightStateUpdate(key=k2, action="unpin"), user=u1, conn=conn)
        check("undismiss clears dismissed", res_u == {"ok": True, "key": k1, "pinned": False, "dismissed": False}, res_u)
        check("unpin clears pinned", res_up == {"ok": True, "key": k2, "pinned": False, "dismissed": False}, res_up)
    finally:
        R.heal_stale_run = saved_heal
        conn.close()


def test_build_context_exposes_correlation_keys_and_dismissed():
    from backend.services import correlations as CORR
    from backend.services import dna_insights as DI

    conn = _make_sqlite_db()
    conn.execute("CREATE TABLE dna_insights (user_id INTEGER, domain TEXT, title TEXT, verdict TEXT, confidence TEXT, rank REAL, apoe_disclosure_at_generation TEXT)")
    k_life = LI.life_insight_key("Late alcohol trims deep sleep")
    conn.execute(
        "INSERT INTO life_insights (user_id, domain, title, verdict, confidence, body, apoe_disclosure_at_generation) "
        "VALUES (1, 'sleep-recovery', 'Late alcohol trims deep sleep', 'HRV drops', 'likely', 'Body', 'hide')"
    )
    conn.execute(
        "INSERT INTO life_insight_state (user_id, insight_key, pinned, dismissed) VALUES (1, ?, 0, 1)",
        (k_life,),
    )
    conn.commit()

    class _CompatConn:
        def __init__(self, inner):
            self._inner = inner

        def execute(self, sql, params=None):
            s = sql.replace("CURRENT_DATE::text", "'2026-12-07'")
            return self._inner.execute(s, params or [])

    saved_pheno = DI._gather_phenotype
    saved_corr = CORR.compute_correlations
    saved_fresh = LI._stream_freshness
    saved_gatherers = (LI._gather_training, LI._gather_nutrition, LI._gather_mind,
                       LI._gather_routine, LI._gather_scores, LI._gather_trends)
    try:
        DI._gather_phenotype = lambda c, u: {}
        LI._stream_freshness = lambda c, u: {}
        LI._gather_training = lambda c, u: {}
        LI._gather_nutrition = lambda c, u: {}
        LI._gather_mind = lambda c, u: {}
        LI._gather_routine = lambda c, u: {}
        LI._gather_scores = lambda c, u: {}
        LI._gather_trends = lambda c, u: {}
        CORR.compute_correlations = lambda c, u, **kw: {
            "findings": [
                {
                    "key": "aaaa1111bbbb2222",
                    "category": "fast_moving",
                    "status": "new",
                    "headline": "Alcohol lowers HRV",
                    "effect_label": "-8 ms",
                    "confidence": "high",
                    "sample_size": 90,
                    "window_label": "180d",
                    "dismissed": False,
                },
                {
                    "key": "cccc3333dddd4444",
                    "category": "fast_moving",
                    "status": "stable",
                    "headline": "Caffeine delays sleep onset",
                    "effect_label": "+14 min",
                    "confidence": "medium",
                    "sample_size": 80,
                    "window_label": "180d",
                    "dismissed": True,
                },
            ]
        }
        ctx = LI.build_context(_CompatConn(conn), 1, apoe_value="hide")
        vc = ctx.get("verified_correlations") or []
        df = ctx.get("dismissed_findings") or []
        check("build_context includes key on active verified_correlations and excludes dismissed ones",
              len(vc) == 1 and vc[0].get("key") == "aaaa1111bbbb2222", vc)
        df_keys = {x["key"] for x in df}
        check("build_context populates dismissed_findings from both life_insight_state and correlations",
              df_keys == {k_life, "cccc3333dddd4444"}, df)
    finally:
        DI._gather_phenotype = saved_pheno
        CORR.compute_correlations = saved_corr
        LI._stream_freshness = saved_fresh
        (LI._gather_training, LI._gather_nutrition, LI._gather_mind,
         LI._gather_routine, LI._gather_scores, LI._gather_trends) = saved_gatherers
        conn.close()


def _run() -> int:
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(name)
            fn()
    if failures:
        print(f"\n{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("\nall passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
