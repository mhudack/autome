#!/usr/bin/env python3
"""Unit tests for PGS Catalog polarity normalization and trait overrides (HUD-519).

All fixture scores below are synthetic round numbers (never real user data).

Covers:
  1. `prs_polarity.apply_catalog_override` against the real vendored PGS Catalog
     snapshot (`PGS002768`, `PGS000318`, `PGS000319`, `PGS000139`, `PGS000991`,
     `PGS001993`, `PGS002210`, `PGS002215`).
  2. `prs_polarity.normalize_score_row` sign inversion & strict idempotency
     (calling twice never double-flips; APOE-withheld rows stay untouched
     including nulled `trait_efo`; null-numeric or empty `{}` pbp rows are not
     marked flipped).
  3. `pgsc_import.score_row` normalizes inverted scores (`PGS000883`,
     `PGS001801`, `PGS001937`, `PGS002155`, `PGS001992`, `PGS002209`, etc.)
     and remaps `PGS002768` to `osteoporosis` (`MONDO_0005298`, `clinical`).
  4. `genome_brief._collect_prs` normalizes pre-m257 rows defensively, never
     double-flips post-m257 rows even when optional columns are absent,
     deduplicates same-trait models preferring T1 > T2 > T3, and never
     surfaces `PGS002768` as low heel BMD.
  5. `m257_prs_polarity_normalization.migrate` backfills SQLite cleanly and is
     strictly idempotent on repeat runs.

Run directly:
    .venv/bin/python backend/services/test_prs_polarity.py
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "mcp_server"))

os.environ.setdefault("JWT_SECRET_KEY", "test-prs-polarity-secret")
os.environ.setdefault("DATABASE_URL", "postgresql://test:test@127.0.0.1:5432/test_unused")

FAILS: list[str] = []


def check(name: str, cond: bool, detail: object = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  ({detail})"))
    if not cond:
        FAILS.append(name)


class _SQLiteConn:
    def __init__(self) -> None:
        self._conn = sqlite3.connect(":memory:")
        self._conn.row_factory = sqlite3.Row

    def execute(self, sql: str, params=None):
        return self._conn.execute(sql, params or ())

    def executescript(self, sql: str):
        return self._conn.executescript(sql)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()


def test_registry_and_vendored_snapshot() -> None:
    print("== registry & vendored snapshot ==")
    from backend.services import pgs_catalog as C
    from backend.services import prs_polarity as POL

    overlap = set(POL.TRAIT_OVERRIDES) & set(POL.INVERTED_POLARITY_SCORES)
    check("no overlap between TRAIT_OVERRIDES and INVERTED_POLARITY_SCORES", not overlap, overlap)

    snap = C.load_snapshot()
    score_ids = {s["id"] for s in snap["scores"]}
    trait_ids = {t["id"] for t in snap["traits"]}
    missing_scores = (set(POL.TRAIT_OVERRIDES) | set(POL.INVERTED_POLARITY_SCORES)) - score_ids
    check("every registry PGS ID exists in vendored catalog snapshot", not missing_scores, missing_scores)
    missing_efos = {
        (pid, ov["trait_efo"])
        for pid, ov in POL.TRAIT_OVERRIDES.items()
        if ov.get("trait_efo") and ov["trait_efo"] not in trait_ids
    }
    check("every TRAIT_OVERRIDES trait_efo exists in vendored catalog traits", not missing_efos, missing_efos)

    rows = {r["pgs_id"]: r for r in C.parse_snapshot(snap)}

    r2768 = rows["PGS002768"]
    check("PGS002768 trait_name is osteoporosis", r2768["trait_name"] == "osteoporosis", r2768["trait_name"])
    check("PGS002768 trait_efo is MONDO_0005298", r2768["trait_efo"] == "MONDO_0005298", r2768["trait_efo"])
    check("PGS002768 panel is clinical", r2768["panel"] == "clinical", r2768["panel"])
    check("PGS002768 trait_description describes osteoporosis",
          "osteoporosis" in (r2768.get("trait_description") or "").lower()
          or "reduced bone mass" in (r2768.get("trait_description") or "").lower(),
          r2768.get("trait_description"))

    r2174 = rows["PGS002174"]
    check("PGS002174 stays heel bone mineral density",
          r2174["trait_name"] == "heel bone mineral density" and r2174["panel"] == "biomarker",
          (r2174["trait_name"], r2174["panel"]))

    check("PGS000318 trait_name is all-cause mortality (female)",
          rows["PGS000318"]["trait_name"] == "all-cause mortality (female)",
          rows["PGS000318"]["trait_name"])
    check("PGS000319 trait_name is all-cause mortality (male)",
          rows["PGS000319"]["trait_name"] == "all-cause mortality (male)",
          rows["PGS000319"]["trait_name"])

    check("PGS000139 remapped to major depressive disorder",
          rows["PGS000139"]["trait_name"] == "major depressive disorder"
          and rows["PGS000139"]["trait_efo"] == "MONDO_0002009",
          (rows["PGS000139"]["trait_name"], rows["PGS000139"]["trait_efo"]))

    check("PGS000991 relabeled to sugar avoidance",
          rows["PGS000991"]["trait_name"] == "sugar avoidance (never eat sugar)"
          and rows["PGS000991"]["panel"] == "fun",
          rows["PGS000991"]["trait_name"])
    check("PGS001993 relabeled to sunscreen / UV protection use",
          rows["PGS001993"]["trait_name"] == "sunscreen / UV protection use",
          rows["PGS001993"]["trait_name"])
    check("PGS002215 relabeled to never had sexual intercourse",
          rows["PGS002215"]["trait_name"] == "never had sexual intercourse",
          rows["PGS002215"]["trait_name"])


def test_normalize_score_row_and_idempotency() -> None:
    print("== normalize_score_row & idempotency ==")
    from backend.services import prs_polarity as POL

    raw_row = {
        "pgs_id": "PGS000883",
        "trait": "glomerular filtration rate",
        "raw_score": 0.5,
        "z": 1.0,
        "percentile": 84.0,
        "percentiles_by_population": {
            "EUR": 84.0,
            "z_most_similar_pop": 1.0,
            "z_norm1_pc_mean_adjusted": 1.1,
            "z_norm2_pc_mean_variance_adjusted": 0.9,
        },
        "polarity_flipped": False,
    }
    once = POL.normalize_score_row(raw_row)
    check("PGS000883 z negated", abs(once["z"] - (-1.0)) < 1e-6, once["z"])
    check("PGS000883 raw_score negated", abs(once["raw_score"] - (-0.5)) < 1e-6, once["raw_score"])
    check("PGS000883 percentile flipped (100 - 84 = 16)", abs(once["percentile"] - 16.0) < 1e-6, once["percentile"])
    check("PGS000883 pbp EUR flipped", abs(once["percentiles_by_population"]["EUR"] - 16.0) < 1e-6, once["percentiles_by_population"])
    check("PGS000883 pbp z_norm1 negated", abs(once["percentiles_by_population"]["z_norm1_pc_mean_adjusted"] - (-1.1)) < 1e-6, once["percentiles_by_population"])
    check("PGS000883 polarity_flipped set True", once["polarity_flipped"] is True, once["polarity_flipped"])

    twice = POL.normalize_score_row(once)
    check("second normalize_score_row does NOT double-flip z", twice["z"] == once["z"], twice["z"])
    check("second normalize_score_row does NOT double-flip percentile", twice["percentile"] == once["percentile"], twice["percentile"])
    check("second normalize_score_row preserves pbp", twice["percentiles_by_population"] == once["percentiles_by_population"])

    # APOE-withheld rows stay untouched (including nulled trait_efo)
    withheld_inv = {"pgs_id": "PGS000883", "status": "withheld", "z": None, "percentile": None, "trait_efo": None}
    w_out = POL.normalize_score_row(withheld_inv)
    check("withheld inverted row keeps null numbers and polarity_flipped=False",
          w_out["z"] is None and w_out["percentile"] is None and w_out["polarity_flipped"] is False,
          w_out)

    withheld_ov = {"pgs_id": "PGS002768", "status": "withheld", "z": None, "percentile": None, "trait_efo": None}
    w_ov = POL.normalize_score_row(withheld_ov)
    check("withheld override row keeps trait_efo=None", w_ov["trait_efo"] is None, w_ov)

    # Uncalibrated rows with null numbers OR empty {} pbp must not mark flipped
    uncal = {"pgs_id": "PGS001801", "z": None, "percentile": None, "raw_score": None, "percentiles_by_population": {}}
    u_out = POL.normalize_score_row(uncal)
    check("uncalibrated empty-pbp row not marked polarity_flipped", u_out["polarity_flipped"] is False, u_out)

    uncal_str = {"pgs_id": "PGS001801", "z": None, "percentile": None, "raw_score": None, "percentiles_by_population": "{}"}
    u_str_out = POL.normalize_score_row(uncal_str)
    check("uncalibrated empty-JSON-string pbp row not marked polarity_flipped",
          u_str_out["polarity_flipped"] is False, u_str_out)

    # Clamping boundaries
    for raw_pct, expected in ((0.0, 100.0), (100.0, 0.0), (-0.5, 100.0), (100.5, 0.0)):
        c_out = POL.normalize_score_row({"pgs_id": "PGS000883", "percentile": raw_pct})
        check(f"clamping {raw_pct} -> {expected}", c_out["percentile"] == expected, c_out["percentile"])

    # Dict-typed percentiles_by_population (Postgres JSONB) flips cleanly
    dict_pbp = POL.flip_percentiles_by_population({"EUR": 99.5, "z_most_similar_pop": 2.5, "note": "keep"})
    check("dict pbp flips EUR and z_most_similar_pop while keeping non-numeric keys",
          isinstance(dict_pbp, dict) and dict_pbp["EUR"] == 0.5 and dict_pbp["z_most_similar_pop"] == -2.5 and dict_pbp["note"] == "keep",
          dict_pbp)


def test_pgsc_import_score_row() -> None:
    print("== pgsc_import.score_row ==")
    from backend.services import pgsc_import as I

    calc = {
        "SUM": "0.5",
        "percentile_MostSimilarPop": "80.0",
        "Z_MostSimilarPop": "0.85",
        "MostSimilarPop": "EUR",
        "Z_norm2": "0.80",
    }
    match = {"matched": 100000, "unmatched": 100, "excluded": 0, "total": 100100, "match_rate": 0.999}
    cat = {
        "trait_name": "FEV/FVC ratio",
        "trait_efo": "EFO_0004713",
        "panel": "biomarker",
        "training_n": 300000,
        "catalog_eval_count": 3,
        "dev_ancestry_class": "EUR",
    }
    r = I.score_row("PGS001801", calc, match, cat, "EUR")
    check("pgsc_import flips PGS001801 percentile to 20.0", abs(r["percentile"] - 20.0) < 1e-6, r["percentile"])
    check("pgsc_import negates PGS001801 z to -0.85", abs(r["z"] - (-0.85)) < 1e-6, r["z"])
    check("pgsc_import sets polarity_flipped=True", r["polarity_flipped"] is True, r["polarity_flipped"])

    # Uncalibrated inverted score via pgsc_import must not mark polarity_flipped=True
    r_uncal = I.score_row("PGS001801", {}, None, cat, "EUR")
    check("pgsc_import uncalibrated inverted score keeps polarity_flipped=False",
          r_uncal["polarity_flipped"] is False, r_uncal["polarity_flipped"])

    # PGS002768 remapped to osteoporosis without flipping z/percentile
    calc_bmd = {
        "SUM": "-1.5",
        "percentile_MostSimilarPop": "0.5",
        "Z_MostSimilarPop": "-2.5",
        "MostSimilarPop": "EUR",
    }
    r_bmd = I.score_row("PGS002768", calc_bmd, match, {
        "trait_name": "heel bone mineral density",
        "trait_efo": "EFO_0009270",
        "panel": "screening",
        "training_n": 394929,
        "catalog_eval_count": 1,
        "dev_ancestry_class": "EUR",
    }, "EUR")
    check("pgsc_import remaps PGS002768 to osteoporosis/clinical",
          r_bmd["trait"] == "osteoporosis" and r_bmd["trait_efo"] == "MONDO_0005298" and r_bmd["panel"] == "clinical",
          (r_bmd["trait"], r_bmd["trait_efo"], r_bmd["panel"]))
    check("pgsc_import preserves PGS002768 percentile 0.5 (low osteoporosis risk)",
          abs(r_bmd["percentile"] - 0.5) < 1e-6 and r_bmd["polarity_flipped"] is False,
          (r_bmd["percentile"], r_bmd["polarity_flipped"]))
    check("pgsc_import keeps tail_flag for PGS002768 at 0.5", r_bmd["tail_flag"] == I.TAIL_FLAG, r_bmd["tail_flag"])


def test_m257_sqlite_migration_and_genome_brief() -> None:
    print("== m257 migration (SQLite) & genome_brief._collect_prs ==")
    from backend.migrations import m257_prs_polarity_normalization as M257
    from backend.services import genome_brief as GB

    check("m257 MIGRATION_VERSION == 257", M257.MIGRATION_VERSION == 257)

    conn = _SQLiteConn()
    conn.executescript("""
        CREATE TABLE pgs_catalog_scores (
            pgs_id TEXT PRIMARY KEY,
            trait_efo TEXT,
            trait_name TEXT,
            trait_description TEXT,
            panel TEXT
        );
        CREATE TABLE prs_scores (
            user_id INTEGER NOT NULL,
            pgs_id TEXT NOT NULL,
            trait TEXT,
            trait_efo TEXT,
            category TEXT,
            panel TEXT,
            raw_score REAL,
            z REAL,
            percentile REAL,
            percentiles_by_population TEXT,
            tail_flag TEXT,
            source TEXT,
            evidence_tier TEXT,
            apoe_excluded BOOLEAN NOT NULL DEFAULT FALSE,
            superseded_by TEXT,
            reference_population TEXT,
            PRIMARY KEY (user_id, pgs_id, apoe_excluded)
        );
    """)
    conn.execute(
        "INSERT INTO pgs_catalog_scores VALUES (?, ?, ?, ?, ?)",
        ("PGS002095", "MONDO_0005298", "osteoporosis", "A condition of reduced bone mass.", "clinical"),
    )
    conn.execute(
        "INSERT INTO pgs_catalog_scores VALUES (?, ?, ?, ?, ?)",
        ("PGS002768", "EFO_0009270", "heel bone mineral density", "Heel BMD desc.", "screening"),
    )
    conn.execute(
        "INSERT INTO prs_scores VALUES (1, 'PGS002768', 'heel bone mineral density', 'EFO_0009270', 'screening', 'screening', -1.5, -2.5, 0.5, ?, 'tail', 'pgsc_calc', 'T2', 0, NULL, 'EUR')",
        [json.dumps({"EUR": 0.5, "z_most_similar_pop": -2.5})],
    )
    conn.execute(
        "INSERT INTO prs_scores VALUES (1, 'PGS002174', 'heel bone mineral density', 'EFO_0009270', 'biomarker', 'biomarker', 0.2, 1.5, 90.0, ?, NULL, 'pgsc_calc', 'T1', 0, NULL, 'EUR')",
        [json.dumps({"EUR": 90.0, "z_most_similar_pop": 1.5})],
    )
    conn.execute(
        "INSERT INTO prs_scores VALUES (1, 'PGS000883', 'glomerular filtration rate', 'OBA_0003747', 'biomarker', 'biomarker', 0.5, 1.0, 85.0, ?, NULL, 'pgsc_calc', 'T1', 0, NULL, 'EUR')",
        [json.dumps({"EUR": 85.0, "z_most_similar_pop": 1.0})],
    )
    conn.execute(
        "INSERT INTO prs_scores VALUES (1, 'PGS001801', 'FEV/FVC ratio', 'EFO_0004713', 'biomarker', 'biomarker', 0.4, 0.8, 80.0, ?, NULL, 'pgsc_calc', 'T1', 0, NULL, 'EUR')",
        [json.dumps({"EUR": 80.0, "z_most_similar_pop": 0.8})],
    )
    conn.execute(
        "INSERT INTO prs_scores VALUES (1, 'PGS000319', 'age at death', 'EFO_0005056', 'screening', 'screening', -0.3, -0.5, 30.0, ?, NULL, 'pgsc_calc', 'T1', 0, NULL, 'EUR')",
        [json.dumps({"EUR": 30.0, "z_most_similar_pop": -0.5})],
    )
    conn.commit()

    # Run m257 twice to verify backfill + idempotency
    M257.migrate(conn)
    M257.migrate(conn)

    cat2768 = dict(conn.execute("SELECT * FROM pgs_catalog_scores WHERE pgs_id = 'PGS002768'").fetchone())
    check("m257 remaps pgs_catalog_scores PGS002768 to osteoporosis",
          cat2768["trait_name"] == "osteoporosis" and cat2768["trait_efo"] == "MONDO_0005298" and cat2768["panel"] == "clinical",
          cat2768)
    check("m257 copies osteoporosis trait_description to PGS002768",
          cat2768["trait_description"] == "A condition of reduced bone mass.",
          cat2768["trait_description"])

    prs2768 = dict(conn.execute("SELECT * FROM prs_scores WHERE pgs_id = 'PGS002768'").fetchone())
    check("m257 remaps prs_scores PGS002768 to osteoporosis/clinical without flipping",
          prs2768["trait"] == "osteoporosis" and prs2768["panel"] == "clinical"
          and abs(prs2768["percentile"] - 0.5) < 1e-6 and not prs2768["polarity_flipped"],
          prs2768)

    prs883 = dict(conn.execute("SELECT * FROM prs_scores WHERE pgs_id = 'PGS000883'").fetchone())
    pbp883 = json.loads(prs883["percentiles_by_population"])
    check("m257 flips PGS000883 once (85 -> 15, z 1.0 -> -1.0) and stays flipped on 2nd run",
          abs(prs883["percentile"] - 15.0) < 1e-6
          and abs(prs883["z"] - (-1.0)) < 1e-6
          and abs(prs883["raw_score"] - (-0.5)) < 1e-6
          and abs(pbp883["EUR"] - 15.0) < 1e-6
          and abs(pbp883["z_most_similar_pop"] - (-1.0)) < 1e-6
          and bool(prs883["polarity_flipped"]),
          (prs883, pbp883))

    prs1801 = dict(conn.execute("SELECT * FROM prs_scores WHERE pgs_id = 'PGS001801'").fetchone())
    check("m257 flips PGS001801 once (80 -> 20)",
          abs(prs1801["percentile"] - 20.0) < 1e-6 and bool(prs1801["polarity_flipped"]),
          prs1801)

    prs319 = dict(conn.execute("SELECT * FROM prs_scores WHERE pgs_id = 'PGS000319'").fetchone())
    check("m257 relabels PGS000319 to all-cause mortality (male)",
          prs319["trait"] == "all-cause mortality (male)",
          prs319["trait"])

    # Verify genome_brief._collect_prs sees corrected traits & normalized percentiles (APOE shown)
    brief_prs = GB._collect_prs(conn, 1, hidden=False)
    elev_by_id = {s["pgs_id"]: s for s in brief_prs["elevated"]}
    low_by_id = {s["pgs_id"]: s for s in brief_prs["protective_or_low"]}
    check("genome_brief elevated includes PGS002174 heel BMD at 90.0",
          "PGS002174" in elev_by_id and elev_by_id["PGS002174"]["trait"] == "heel bone mineral density",
          elev_by_id)
    check("genome_brief protective_or_low lists PGS002768 as osteoporosis (NOT heel BMD)",
          "PGS002768" in low_by_id and low_by_id["PGS002768"]["trait"] == "osteoporosis",
          low_by_id)
    check("genome_brief protective_or_low includes normalized PGS000883 at 15.0",
          "PGS000883" in low_by_id and abs(low_by_id["PGS000883"]["percentile"] - 15.0) < 0.2,
          low_by_id)
    check("genome_brief elevated does NOT include inverted PGS000883 or PGS001801",
          "PGS000883" not in elev_by_id and "PGS001801" not in elev_by_id,
          elev_by_id)

    # Verify fallback query (schema with polarity_flipped but missing evidence_tier) NEVER double-flips
    conn_partial = _SQLiteConn()
    conn_partial.executescript("""
        CREATE TABLE prs_scores (
            user_id INTEGER NOT NULL,
            pgs_id TEXT NOT NULL,
            trait TEXT,
            category TEXT,
            panel TEXT,
            percentile REAL,
            z REAL,
            source TEXT,
            apoe_excluded BOOLEAN NOT NULL DEFAULT FALSE,
            superseded_by TEXT,
            reference_population TEXT,
            polarity_flipped BOOLEAN NOT NULL DEFAULT FALSE
        );
    """)
    conn_partial.execute(
        "INSERT INTO prs_scores VALUES (1, 'PGS000883', 'glomerular filtration rate', 'biomarker', 'biomarker', 15.0, -1.0, 'pgsc_calc', 0, NULL, 'EUR', 1)"
    )
    conn_partial.commit()
    brief_partial = GB._collect_prs(conn_partial, 1, hidden=False)
    low_partial = {s["pgs_id"]: s for s in brief_partial["protective_or_low"]}
    check("fallback query preserves polarity_flipped=TRUE and never double-flips PGS000883",
          "PGS000883" in low_partial and abs(low_partial["PGS000883"]["percentile"] - 15.0) < 0.2,
          brief_partial)

    # Verify APOE-hidden mode drops real Alzheimer score PGS000025
    conn.execute(
        "INSERT INTO prs_scores VALUES (1, 'PGS000025', 'Alzheimer disease', 'MONDO_0004975', 'clinical', 'clinical', 1.2, 2.0, 98.0, ?, NULL, 'pgsc_calc', 'T1', 0, NULL, 'EUR', 0)",
        [json.dumps({"EUR": 98.0, "z_most_similar_pop": 2.0})],
    )
    # Add apoe_excluded=True row for an inverted score and re-run m257 to prove PK-scoped flip
    conn.execute(
        "INSERT INTO prs_scores VALUES (1, 'PGS000883', 'glomerular filtration rate', 'OBA_0003747', 'biomarker', 'biomarker', 0.6, 1.2, 99.5, ?, NULL, 'pgsc_calc', 'T1', 1, NULL, 'EUR', 0)",
        [json.dumps({"EUR": 99.5, "z_most_similar_pop": 1.2})],
    )
    conn.commit()
    M257.migrate(conn)
    xapoe_883 = dict(conn.execute("SELECT * FROM prs_scores WHERE pgs_id = 'PGS000883' AND apoe_excluded = 1").fetchone())
    check("m257 flips apoe_excluded=1 row independently and sets tail_flag at 0.5",
          abs(xapoe_883["percentile"] - 0.5) < 1e-6 and bool(xapoe_883["polarity_flipped"]) and xapoe_883["tail_flag"] is not None,
          xapoe_883)
    orig_883 = dict(conn.execute("SELECT * FROM prs_scores WHERE pgs_id = 'PGS000883' AND apoe_excluded = 0").fetchone())
    check("m257 did not disturb already-flipped apoe_excluded=0 row",
          abs(orig_883["percentile"] - 15.0) < 1e-6, orig_883)

    brief_shown = GB._collect_prs(conn, 1, hidden=False)
    brief_hidden = GB._collect_prs(conn, 1, hidden=True)
    shown_ids = {s["pgs_id"] for s in brief_shown["elevated"] + brief_shown["protective_or_low"]}
    hidden_ids = {s["pgs_id"] for s in brief_hidden["elevated"] + brief_hidden["protective_or_low"]}
    check("genome_brief hidden=True drops PGS000025 Alzheimer score",
          "PGS000025" in shown_ids and "PGS000025" not in hidden_ids and brief_hidden["total_scored"] < brief_shown["total_scored"],
          (shown_ids, hidden_ids, brief_shown["total_scored"], brief_hidden["total_scored"]))

    # Verify same-trait deduplication prefers T1 > T2 > T3 even if T3 is more extreme,
    # and never places the same trait in both elevated and protective_or_low.
    conn_dedup = _SQLiteConn()
    conn_dedup.executescript("""
        CREATE TABLE prs_scores (
            user_id INTEGER NOT NULL, pgs_id TEXT NOT NULL, trait TEXT, trait_efo TEXT,
            category TEXT, panel TEXT, percentile REAL, z REAL, source TEXT,
            evidence_tier TEXT, apoe_excluded BOOLEAN NOT NULL DEFAULT FALSE,
            superseded_by TEXT, reference_population TEXT,
            polarity_flipped BOOLEAN NOT NULL DEFAULT FALSE
        );
    """)
    conn_dedup.execute("INSERT INTO prs_scores VALUES (1, 'PGS_T3', 'trait_alpha', 'EFO_A', 'clinical', 'clinical', 98.0, 2.0, 'pgsc_calc', 'T3', 0, NULL, 'EUR', 0)")
    conn_dedup.execute("INSERT INTO prs_scores VALUES (1, 'PGS_T1', 'trait_alpha', 'EFO_A', 'clinical', 'clinical', 90.0, 1.3, 'pgsc_calc', 'T1', 0, NULL, 'EUR', 0)")
    conn_dedup.execute("INSERT INTO prs_scores VALUES (1, 'PGS_T2_LOW', 'trait_alpha', 'EFO_A', 'clinical', 'clinical', 5.0, -1.6, 'pgsc_calc', 'T2', 0, NULL, 'EUR', 0)")
    conn_dedup.commit()
    bd = GB._collect_prs(conn_dedup, 1, hidden=False)
    check("dedup picks T1 over more extreme T3 for same trait",
          len(bd["elevated"]) == 1 and bd["elevated"][0]["pgs_id"] == "PGS_T1",
          bd["elevated"])
    check("dedup prevents same trait appearing in both elevated and protective_or_low",
          not bd["protective_or_low"], bd["protective_or_low"])

    # Verify pre-m257 minimal schema (no polarity_flipped, no evidence_tier, no trait_efo)
    conn_pre = _SQLiteConn()
    conn_pre.executescript("""
        CREATE TABLE prs_scores (
            user_id INTEGER NOT NULL, pgs_id TEXT NOT NULL, trait TEXT,
            category TEXT, panel TEXT, percentile REAL, z REAL, source TEXT,
            apoe_excluded BOOLEAN NOT NULL DEFAULT FALSE,
            superseded_by TEXT, reference_population TEXT
        );
    """)
    conn_pre.execute("INSERT INTO prs_scores VALUES (1, 'PGS000883', 'glomerular filtration rate', 'biomarker', 'biomarker', 90.0, 1.3, 'pgsc_calc', 0, NULL, 'EUR')")
    conn_pre.execute("INSERT INTO prs_scores VALUES (1, 'PGS002768', 'heel bone mineral density', 'screening', 'screening', 1.0, -2.3, 'pgsc_calc', 0, NULL, 'EUR')")
    conn_pre.commit()
    bpre = GB._collect_prs(conn_pre, 1, hidden=False)
    pre_low = {s["pgs_id"]: s for s in bpre["protective_or_low"]}
    check("pre-m257 fallback normalizes PGS000883 (90 -> 10) and remaps PGS002768 -> osteoporosis",
          "PGS000883" in pre_low and abs(pre_low["PGS000883"]["percentile"] - 10.0) < 0.2
          and "PGS002768" in pre_low and pre_low["PGS002768"]["trait"] == "osteoporosis",
          bpre)


def test_prs_stage_load_scores_filters_post_normalization() -> None:
    print("== prs_stage.load_scores post-normalization filtering ==")
    from backend.services import prs_stage as S

    conn = _SQLiteConn()
    conn.executescript("""
        CREATE TABLE user_preferences (user_id INTEGER, key TEXT, value TEXT);
        CREATE TABLE user_ancestry (user_id INTEGER, superpopulation TEXT, confident BOOLEAN, margin REAL, pcs TEXT, distances TEXT, probabilities TEXT, method TEXT, reference_version TEXT, estimated_at TEXT);
        CREATE TABLE pgs_catalog_scores (pgs_id TEXT PRIMARY KEY, trait_description TEXT);
        CREATE TABLE prs_scores (
            user_id INTEGER NOT NULL, pgs_id TEXT NOT NULL, trait TEXT, trait_efo TEXT,
            category TEXT, panel TEXT, raw_score REAL, z REAL, percentile REAL,
            percentiles_by_population TEXT, calibrated BOOLEAN, reason TEXT,
            ancestry_method TEXT, reference_population TEXT, reference_version TEXT,
            score_version TEXT, coverage REAL, coverage_flag BOOLEAN, n_used INTEGER,
            n_resolved INTEGER, training_ancestry TEXT, portability_flag BOOLEAN,
            portability_note TEXT, evidence_tier TEXT, tier_rule TEXT, n_gwas INTEGER,
            external_validation BOOLEAN, publication TEXT, histogram TEXT,
            run_id TEXT, config_hash TEXT, genome_version TEXT, scored_at TEXT,
            source TEXT, superseded_by TEXT, retired_at TEXT, tail_flag TEXT,
            absent_as_homref BOOLEAN, apoe_excluded BOOLEAN NOT NULL DEFAULT FALSE,
            polarity_flipped BOOLEAN NOT NULL DEFAULT FALSE
        );
    """)
    conn.execute("INSERT INTO user_preferences VALUES (1, 'genome.apoe_disclosure', 'show')")
    conn.execute("INSERT INTO pgs_catalog_scores VALUES ('PGS002768', 'Reduced bone mass.')")
    conn.execute("INSERT INTO pgs_catalog_scores VALUES ('PGS000883', 'eGFR.')")
    # Insert pre-m257-style unmigrated PGS002768 (screening / heel bone mineral density) + unflipped PGS000883
    conn.execute(
        "INSERT INTO prs_scores VALUES (1,'PGS002768','heel bone mineral density','EFO_0009270','screening','screening',-1.5,-2.5,0.5,'{}',1,NULL,'pgsc_calc','EUR','v1','v1',0.99,0,1000,1000,'EUR',0,'ok','T2','r',100000,0,'{}',NULL,'r1','h1','g1','2026-01-01','pgsc_calc',NULL,NULL,NULL,1,0,0)"
    )
    conn.execute(
        "INSERT INTO prs_scores VALUES (1,'PGS000883','glomerular filtration rate','OBA_0003747','biomarker','biomarker',0.5,1.0,85.0,'{\"EUR\": 85.0}',1,NULL,'pgsc_calc','EUR','v1','v1',0.99,0,1000,1000,'EUR',0,'ok','T1','r',100000,1,'{}',NULL,'r1','h1','g1','2026-01-01','pgsc_calc',NULL,NULL,NULL,1,0,0)"
    )
    conn.commit()

    clin = S.load_scores(conn, 1, panels=("clinical",), trait="osteoporosis")
    check("load_scores finds pre-m257 PGS002768 under panels=('clinical',), trait='osteoporosis'",
          clin is not None and len(clin["scores"]) == 1 and clin["scores"][0]["pgs_id"] == "PGS002768"
          and clin["scores"][0]["polarity_note"] is not None,
          clin)
    scr = S.load_scores(conn, 1, panels=("screening",))
    check("load_scores excludes remapped PGS002768 from panels=('screening',)", scr is None, scr)
    bio = S.load_scores(conn, 1, panels=("biomarker",))
    check("load_scores normalizes unflipped PGS000883 (85 -> 15, raw -0.5, polarity_note set)",
          bio is not None and len(bio["scores"]) == 1
          and abs(bio["scores"][0]["percentile"] - 15.0) < 1e-6
          and abs(bio["scores"][0]["raw"] - (-0.5)) < 1e-6
          and bio["scores"][0]["polarity_flipped"] is True
          and bio["scores"][0]["polarity_note"] is not None,
          bio)


def _run() -> int:
    test_registry_and_vendored_snapshot()
    test_normalize_score_row_and_idempotency()
    test_pgsc_import_score_row()
    test_m257_sqlite_migration_and_genome_brief()
    test_prs_stage_load_scores_filters_post_normalization()
    print(f"\n{'FAIL: ' + str(len(FAILS)) + ' failed' if FAILS else 'ALL OK'}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(_run())
