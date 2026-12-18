#!/usr/bin/env python3
"""APOE-excluded versions of the vendored scores (HUD-109 phase B1; spec §9.8-12, 14).

  8.  Every vendored score with weight at a hidden position (minus
      Alzheimer's) has a `.xapoe.json`; none of them carries a variant in
      chr19:44.8-45.0 Mb or at a listed span; the flank it keeps
      (44.0-45.8 Mb) explains under 0.1% of it through ε4/ε2.
  9.  Never both: the served versions, by preference, through
      disclosure.gate_scores and the SQL conditions.
  10. An excluded score's percentile comes from its own recalibrated
      reference, never the full score's (and never a published quantile).
  11. A score whose excluded version is missing is withheld with the one
      reason; the drop rule withholds by the recorded region share.
  12. previous_percentile is kept per version through the PRS stage.
  14. Absolute risk for a hiding person comes from PGS000019_xAPOE, the HR
      per SD scaled per §1.5 and recorded as an approximation (the rows
      themselves: test_sql_reader_rls.py runs the stage on Postgres).
  +   Score twins: scored from genotypes, ε4/ε4 and ε3/ε3 give the same
      excluded score and different full ones.

    .venv/bin/python backend/services/test_prs_xapoe.py
"""

from __future__ import annotations

import glob
import json
import math
import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("JWT_SECRET_KEY", "test-secret")

from backend.services import disclosure as DISC  # noqa: E402
from backend.services import prs_scoring as P  # noqa: E402

REF = os.path.join(ROOT, "backend", "data", "prs_reference")
_fails: list[str] = []


def check(name: str, ok: bool, detail=None) -> None:
    print(f"  {'ok  ' if ok else 'FAIL'} {name}" + ("" if ok or detail is None else f": {str(detail)[:400]}"))
    if not ok:
        _fails.append(name)


def _x(pgs_id: str) -> dict:
    with open(os.path.join(REF, f"{pgs_id}.xapoe.json")) as f:
        return json.load(f)


def _has_local_artifacts() -> bool:
    return bool(glob.glob(os.path.join(REF, "PGS*.json")))


def test_8_artifacts():
    print("8. the artifacts")
    if not _has_local_artifacts():
        print("  skip local PRS artifacts not downloaded (run scripts/download-reference-data.sh)")
        return
    need = DISC.VENDORED_REGION_PGS_IDS - DISC.ALZHEIMER_PGS_IDS
    check("every vendored score with weight at a hidden position has an excluded version",
          DISC.XAPOE_PGS_IDS == need, sorted(need ^ DISC.XAPOE_PGS_IDS))
    check("Alzheimer's gets none (hidden outright)", not (DISC.XAPOE_PGS_IDS & DISC.ALZHEIMER_PGS_IDS))
    for pid in sorted(DISC.XAPOE_PGS_IDS):
        x = _x(pid)
        full = P._artifact(pid)
        bad = [v for v in x["variants"]
               if DISC.in_apoe_region(v["chrom"], v["pos"]) or DISC.position_hidden(v["chrom"], v["pos"], v.get("ref"))]
        check(f"{pid}: no variant in 44.8-45.0 Mb or at a listed span", not bad, bad[:3])
        dropped = [v for v in full["variants"]
                   if DISC.in_apoe_region(v["chrom"], v["pos"]) or DISC.position_hidden(v["chrom"], v["pos"], v.get("ref"))]
        check(f"{pid}: exactly the full artifact's hidden-position variants dropped ({len(dropped)})",
              sorted((d["pos"], d["weight"]) for d in x["dropped"]) == sorted((d["pos"], d["weight"]) for d in dropped)
              and x["n_used"] == full["n_used"] - len(dropped), (len(x["dropped"]), x["n_used"], full["n_used"]))
        check(f"{pid}: the rest of the score is unchanged",
              {(v["chrom"], v["pos"], v["effect"], v["weight"]) for v in x["variants"]}
              == {(v["chrom"], v["pos"], v["effect"], v["weight"]) for v in full["variants"]} - {
                  (v["chrom"], v["pos"], v["effect"], v["weight"]) for v in dropped})
        flank = x.get("flank_apoe_share") or {}
        check(f"{pid}: residual flank APOE share < 0.1% in every superpopulation (§4.1)",
              set(flank) == {"AFR", "AMR", "EAS", "EUR", "SAS"} and all(v is not None and v < 0.001 for v in flank.values()),
              flank)
        dists = x["distributions"]
        # The geneticist's identity: scoring is linear, so over the same
        # samples the full mean minus the excluded mean is the dropped
        # variants' subscore mean. Anything else means the two references
        # differ outside the dropped sites.
        dm = x.get("dropped_subscore_mean") or {}
        worst = max((abs(full["distributions"][sp]["mean"] - dists[sp]["mean"] - dm[sp]) for sp in dm), default=None)
        check(f"{pid}: full mean - excluded mean = dropped-subscore mean in every population (worst {worst})",
              set(dm) >= {"EUR", "AFR", "EAS", "SAS", "AMR"} and worst is not None and worst < 1e-4, dm)
        check(f"{pid}: a recalibrated reference for every superpopulation, the same samples",
              all(dists[p]["n"] == full["distributions"][p]["n"] for p in ("EUR", "AFR", "EAS", "SAS", "AMR", "ALL")))
        v = x.get("verification")
        if v is not None:
            check(f"{pid}: the builder reproduced the vendored full artifact before excluding",
                  v.get("full_rescored_matches_artifact") is True, v)
        # Never a shifted copy: the excluded reference's spread differs from
        # the full one by the dropped variants' variance, not by a constant.
        fa, xa = full["distributions"]["EUR"], dists["EUR"]
        check(f"{pid}: rescored, not shifted (method recorded)", "rescored" in x.get("method", ""))


def _row(pid, excluded, pct, source="in_app", pop="1000G EUR"):
    return {"pgs_id": pid, "apoe_excluded": excluded, "percentile": pct, "raw": 1.0, "z": 0.1, "calibrated": True,
            "reason": None, "source": source, "reference_population": pop, "ancestry_used": "EUR", "trait": "t",
            "coverage": 0.98}


def test_9_and_11_served_versions():
    print("9/11. served versions")
    rows = [_row("PGS000019", False, 82), _row("PGS000019", True, 60), _row("PGS000125", False, 66),
            _row("PGS000302", False, 66), _row("PGS000334", False, 99), _row("PGS000027", False, 73, "pgsc_calc")]
    shown = DISC.gate_scores([dict(r) for r in rows], hidden=False)
    check("shown: only full versions", [(r["pgs_id"], r["apoe_excluded"]) for r in shown]
          == [("PGS000019", False), ("PGS000125", False), ("PGS000302", False), ("PGS000334", False),
              ("PGS000027", False)])
    hid = {r["pgs_id"]: r for r in DISC.gate_scores([dict(r) for r in rows], hidden=True)}
    check("hidden: Alzheimer's out", "PGS000334" not in hid)
    check("hidden: PGS000019 only as its excluded version, labeled", hid["PGS000019"]["apoe_excluded"] is True
          and hid["PGS000019"]["percentile"] == 60 and hid["PGS000019"]["label"] == DISC.XAPOE_LABEL
          and hid["PGS000019"]["score_id"] == "PGS000019_xAPOE", hid["PGS000019"])
    check("hidden: a score needing an excluded version without one on record is withheld, one reason",
          hid["PGS000302"]["percentile"] is None and hid["PGS000302"]["raw"] is None
          and hid["PGS000302"]["reason"] == DISC.WITHHELD_REASON, hid["PGS000302"])
    check("hidden: a pgsc_calc row stays withheld (B2)", hid["PGS000027"]["percentile"] is None)
    check("hidden: an unaffected score as it is", hid["PGS000125"]["percentile"] == 66)
    check("never both, either way", len(hid) == len({r["pgs_id"] for r in hid.values()}))
    # Labels only where the region weighs >= 0.5% somewhere.
    labeled = {p for p in DISC.XAPOE_PGS_IDS if DISC.xapoe_label(p)}
    check("labeled: PGS000019, PGS000061, PGS002269 (region share >= 0.5%)",
          labeled == {"PGS000019", "PGS000061", "PGS002269"} & DISC.XAPOE_PGS_IDS, sorted(labeled))
    x302 = DISC.gate_scores([_row("PGS000302", False, 66), _row("PGS000302", True, 54)], hidden=True)[0]
    check("an unlabeled excluded version (share < 0.5%) carries no label", x302["label"] is None and x302["percentile"] == 54)
    # Drop rule, from the recorded shares.
    old = dict(DISC.REGION_SHARES)
    DISC.REGION_SHARES["PGS000061"] = {"EUR": 0.6, "AFR": 0.2}
    try:
        d = DISC.gate_scores([_row("PGS000061", False, 50), _row("PGS000061", True, 40)], hidden=True)[0]
        check("drop rule: region share > 50% in the person's population withholds the excluded version",
              d["percentile"] is None and d["reason"] == DISC.XAPOE_DROPPED_REASON, d)
        d = DISC.gate_scores([_row("PGS000061", False, 50), _row("PGS000061", True, 40, pop="1000G AFR")
                              | {"ancestry_used": "AFR"}], hidden=True)[0]
        check("and not in a population where it keeps most of the score", d["percentile"] == 40, d)
    finally:
        DISC.REGION_SHARES.clear()
        DISC.REGION_SHARES.update(old)
    check("no vendored score is dropped by the recorded shares (all region shares < 50%)",
          not any(DISC.xapoe_dropped(p, pop) for p in DISC.XAPOE_PGS_IDS for pop in ("EUR", "AFR", "EAS", "SAS", "AMR")))
    # SQL: hidden keeps the excluded row and drops the full; shown the reverse.
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE prs_scores (user_id INTEGER, pgs_id TEXT, source TEXT, apoe_excluded INTEGER)")
    db.executemany("INSERT INTO prs_scores VALUES (1, ?, ?, ?)",
                   [("PGS000019", "in_app", 0), ("PGS000019", "in_app", 1), ("PGS000125", "in_app", 0),
                    ("PGS000334", "in_app", 0), ("PGS000027", "pgsc_calc", 0)])
    cond, _cols, shown_hide = DISC.SQL_GATED["prs_scores"]
    hidden_sql = sorted(db.execute(f"SELECT pgs_id, apoe_excluded FROM prs_scores WHERE NOT COALESCE(({cond}), 0)"))
    shown_sql = sorted(db.execute(f"SELECT pgs_id, apoe_excluded FROM prs_scores WHERE NOT COALESCE(({shown_hide}), 0)"))
    check("SQL hidden: the excluded row, never the full one", hidden_sql == [("PGS000019", 1), ("PGS000125", 0)],
          hidden_sql)
    check("SQL shown: the full rows only", shown_sql == [("PGS000019", 0), ("PGS000027", 0), ("PGS000125", 0),
                                                         ("PGS000334", 0)], shown_sql)


def test_10_calibration():
    print("10. calibration")
    if not _has_local_artifacts():
        print("  skip local PRS artifacts not downloaded (run scripts/download-reference-data.sh)")
        return
    for pid in sorted(DISC.XAPOE_PGS_IDS):
        x = _x(pid)
        x = {**x, "trait": x.get("trait") or "t"}
        sc = P._score_one({}, x, None, absent_as_homref=True)
        anc = {"superpopulation": "EUR", "confident": True, "margin": 0.5, "pcs": None}
        r = P._score_result_inner(x, sc, "EUR", True, anc, True)
        expected = P._percentile(x["distributions"]["EUR"], sc["raw"])
        check(f"{pid}: the percentile reads the excluded reference ({r['percentile']})",
              r["percentile"] == expected["percentile"] and r["ancestry_method"] == "population-matched"
              and r["reference_population"] == "1000G EUR", (r["percentile"], expected))
        check(f"{pid}: never a published quantile", r["ancestry_method"] != "published-reference")


def _calls(art: dict, carrier: bool) -> dict:
    """A genome that is hom-ref everywhere, except (carrier) het for the
    effect allele at every hidden-position site of the score."""
    out = {}
    if carrier:
        for v in art["variants"]:
            if DISC.in_apoe_region(v["chrom"], v["pos"]) or DISC.position_hidden(v["chrom"], v["pos"], v.get("ref")):
                eff, ref = v["effect"], v["ref"]
                alt = eff if eff != ref else v["other"]
                out[f"{v['chrom']}:{v['pos']}"] = (ref, alt, "0/1")
    return out


def test_score_twins():
    print("score twins")
    if not _has_local_artifacts():
        print("  skip local PRS artifacts not downloaded (run scripts/download-reference-data.sh)")
        return
    anc = {"superpopulation": "EUR", "confident": True, "margin": 0.5, "pcs": None}
    for pid in sorted(DISC.XAPOE_PGS_IDS):
        full, x = P._artifact(pid), _x(pid)
        x = {**x, "trait": x.get("trait") or full["trait"]}
        a, b = _calls(full, True), _calls(full, False)
        fa, fb = P._score_one(a, full, None), P._score_one(b, full, None)
        xa, xb = P._score_one(a, x, None), P._score_one(b, x, None)
        check(f"{pid}: the full score tells the twins apart ({fa['raw']:.4f} vs {fb['raw']:.4f})", fa["raw"] != fb["raw"])
        ra = P._score_result_inner(x, xa, "EUR", True, anc, True)
        rb = P._score_result_inner(x, xb, "EUR", True, anc, True)
        check(f"{pid}: the excluded score is the same for both, field for field", ra == rb, (ra["raw"], rb["raw"]))


def test_12_previous_percentile_per_version():
    print("12. previous_percentile per version")
    from backend.services import prs_stage as S
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.create_function("now", 0, lambda: "2026-10-11")
    cols = ("user_id INTEGER, pgs_id TEXT, trait TEXT, category TEXT, raw_score REAL, z REAL, percentile REAL, "
            "percentiles_by_population TEXT, calibrated INTEGER, reason TEXT, ancestry_method TEXT, "
            "reference_population TEXT, reference_version TEXT, score_version TEXT, coverage REAL, "
            "coverage_depth_backed REAL, coverage_flag INTEGER, n_used INTEGER, n_resolved INTEGER, "
            "training_ancestry TEXT, portability_flag INTEGER, portability_note TEXT, evidence_tier TEXT, "
            "tier_rule TEXT, n_gwas INTEGER, external_validation INTEGER, publication TEXT, histogram TEXT, "
            "run_id TEXT, config_hash TEXT, genome_version TEXT, previous_percentile REAL, previous_method TEXT, "
            "previous_run_id TEXT, absent_as_homref INTEGER, n_called INTEGER, n_not_assayed INTEGER, "
            "site_coverage REAL, weight_coverage REAL, coverage_gate_passed INTEGER, scored_at TEXT, "
            "source TEXT DEFAULT 'in_app', superseded_by TEXT, panel TEXT, apoe_excluded INTEGER NOT NULL DEFAULT 0, "
            "PRIMARY KEY (user_id, pgs_id, apoe_excluded)")
    db.executescript(f"""
        CREATE TABLE prs_scores ({cols});
        CREATE TABLE prs_runs (run_id TEXT, user_id INTEGER, reason TEXT, config_hash TEXT, reference_version TEXT,
                               n_scores INTEGER, n_calibrated INTEGER, finished_at TEXT);
    """)

    class C:
        def execute(self, sql, params=()):
            return db.execute(sql.replace("COALESCE(apoe_excluded, false)", "COALESCE(apoe_excluded, 0)"), params)

        def commit(self):
            db.commit()

    pct = {"full": 80, "x": 60}

    def fake(conn, user_id, gated=True):
        assert gated is False, "the stage must store every version, ungated"
        return {"reference_version": "r", "ancestry": None, "scores": [
            {"pgs_id": "PGS000019", "apoe_excluded": False, "percentile": pct["full"], "calibrated": True,
             "ancestry_method": "population-matched"},
            {"pgs_id": "PGS000019", "apoe_excluded": True, "percentile": pct["x"], "calibrated": True,
             "ancestry_method": "population-matched"}]}

    old = (S.P.compute_all, S.P._genome_version, S.config_hash)
    S.P.compute_all, S.P._genome_version, S.config_hash = fake, (lambda c, u: "g1"), (lambda: "h1")
    try:
        S.run_prs_stage(C(), 1)
        pct.update(full=81, x=55)
        S.run_prs_stage(C(), 1)
    finally:
        S.P.compute_all, S.P._genome_version, S.config_hash = old
    rows = {(r["pgs_id"], r["apoe_excluded"]): dict(r) for r in db.execute("SELECT * FROM prs_scores")}
    check("both versions stored as their own rows", set(rows) == {("PGS000019", 0), ("PGS000019", 1)}, list(rows))
    check("the excluded row's previous percentile is its own version's (60), never the full's (80)",
          rows[("PGS000019", 1)]["previous_percentile"] == 60 and rows[("PGS000019", 1)]["percentile"] == 55,
          rows[("PGS000019", 1)])
    check("and the full row's is the full's", rows[("PGS000019", 0)]["previous_percentile"] == 80)
    # With no excluded versions left at all, every excluded row goes (the
    # list used to be NOT IN (NULL), which matches nothing).

    def only_full(conn, user_id, gated=True):
        return {"reference_version": "r", "ancestry": None, "scores": [
            {"pgs_id": "PGS000019", "apoe_excluded": False, "percentile": 79, "calibrated": True}]}

    S.P.compute_all, S.P._genome_version, S.config_hash = only_full, (lambda c, u: "g1"), (lambda: "h1")
    try:
        S.run_prs_stage(C(), 1)
    finally:
        S.P.compute_all, S.P._genome_version, S.config_hash = old
    left = sorted((r["pgs_id"], r["apoe_excluded"]) for r in db.execute("SELECT * FROM prs_scores"))
    check("no excluded version left: the stage deletes every excluded row", left == [("PGS000019", 0)], left)


def test_prior_excluded_rows_leave_with_their_artifacts():
    """Security review: the prior stage's cleanup of excluded rows when the
    excluded-version list is empty deletes them all."""
    print("prior cleanup")
    from backend.services import prior_phenotype as PP
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.create_function("now", 0, lambda: "2026-10-11")
    db.executescript("""
        CREATE TABLE prs_scores (user_id INTEGER, pgs_id TEXT, percentile REAL, calibrated INTEGER,
            evidence_tier TEXT, ancestry_method TEXT, coverage REAL, apoe_excluded INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE prior_phenotype_status (user_id INTEGER, entry_key TEXT, prior_label TEXT, prior_type TEXT,
            prior_value TEXT, prior_percentile REAL, prior_tier TEXT, prior_available INTEGER, observed TEXT,
            latest_observed TEXT, trend TEXT, status TEXT, rule TEXT, framing TEXT, map_version TEXT,
            evaluated_at TEXT, apoe_excluded INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (user_id, entry_key, apoe_excluded));
        CREATE TABLE variants (id INTEGER PRIMARY KEY, user_id INTEGER, chrom TEXT, pos INTEGER, rsid TEXT, ref TEXT,
            alt TEXT, genotype TEXT, zygosity TEXT, depth INTEGER, assay TEXT, no_call_reason TEXT);
        CREATE TABLE user_locus_depth (user_id INTEGER, chrom TEXT, pos INTEGER, depth INTEGER);
        CREATE TABLE genome_sources (id INTEGER PRIMARY KEY, user_id INTEGER, kind TEXT, vendor TEXT, chip TEXT,
            is_primary INTEGER, coverage TEXT, counts TEXT, build_in TEXT, imported_at TEXT);
        INSERT INTO prs_scores VALUES (1, 'PGS000019', 82, 1, 'T2', 'population-matched', 0.98, 0),
                                      (1, 'PGS000019', 60, 1, 'T2', 'population-matched', 0.98, 1);
    """)

    class C:
        def execute(self, sql, params=()):
            return db.execute(sql.replace("COALESCE(apoe_excluded, false)", "COALESCE(apoe_excluded, 0)"), params)

        def commit(self):
            db.commit()

    # The PRS-only entries: the cleanup is what's under test, not site calls.
    full_map = PP.load_map()
    small = {**full_map, "entries": [e for e in full_map.get("entries") or [] if e["prior"].get("type") == "prs"
                                     and not e.get("observed")] or
             [{**e, "observed": []} for e in full_map["entries"] if e["prior"].get("type") == "prs"]}
    old_map = PP.load_map
    PP.load_map = lambda: small
    PP.run_stage(C(), 1)
    n_x = db.execute("SELECT COUNT(*) FROM prior_phenotype_status WHERE apoe_excluded = 1").fetchone()[0]
    cad = db.execute("SELECT prior_percentile FROM prior_phenotype_status WHERE entry_key = 'cad_prs' "
                     "AND apoe_excluded = 1").fetchone()
    check("the stage writes the excluded versions (cad_prs from PGS000019_xAPOE: 60)", n_x > 0 and cad[0] == 60.0,
          (n_x, cad and cad[0]))
    old = DISC.XAPOE_PGS_IDS
    DISC.XAPOE_PGS_IDS = frozenset()
    try:
        PP.run_stage(C(), 1)
    finally:
        DISC.XAPOE_PGS_IDS = old
        PP.load_map = old_map
    n_x = db.execute("SELECT COUNT(*) FROM prior_phenotype_status WHERE apoe_excluded = 1").fetchone()[0]
    n_full = db.execute("SELECT COUNT(*) FROM prior_phenotype_status WHERE apoe_excluded = 0").fetchone()[0]
    check("with no excluded versions left, every excluded row goes and the full ones stay", n_x == 0 and n_full > 0,
          (n_x, n_full))


def test_14_absolute_risk_hr():
    print("14. absolute risk from PGS000019_xAPOE")
    from backend.services import absolute_risk as A
    share = DISC.region_share_max("PGS000019")
    check("PGS000019's region share is recorded (max over superpopulations)", share is not None and 0 < share < 0.1,
          share)
    hr = 1.5
    got = A.scaled_hr(hr, share)
    check("HR per SD scaled as exp(ln HR x sqrt(1 - share)), under 2% change",
          abs(got - math.exp(math.log(hr) * math.sqrt(1 - share))) < 1e-12 and abs(got / hr - 1) < 0.02, got)
    # Behavior, not source: run the stage and read what it stores.
    from backend.services.test_absolute_risk import _stage_statuses
    rows = [{"pgs_id": "PGS000019", "percentile": 80.0, "z": 1.0, "calibrated": True, "evidence_tier": "T1",
             "apoe_excluded": x} for x in (False, True)]
    stored, _ = _stage_statuses(60, panel_hr=hr, prs_rows=rows)
    for cond in ("coronary artery disease", "cardiovascular disease"):
        full = stored[(cond, "incidence-x-PRS", 10, False)]
        excl = stored[(cond, "incidence-x-PRS", 10, True)]
        check(f"{cond}: the full version keeps the published HR per SD", full[3] == hr, full[3])
        check(f"{cond}: the excluded version stores the scaled HR", abs(excl[3] - got) < 1e-12 and excl[3] < hr, excl[3])
        check(f"{cond}: referral flags are identical across versions", full[2] == excl[2], (full[2], excl[2]))
        check(f"{cond}: same status in both versions", full[0] == excl[0], (full[0], excl[0]))
    # A condition whose score has no excluded version writes only the full one.
    check("a score without an excluded version has no excluded row",
          ("type 2 diabetes", "incidence-x-PRS", 10, True) not in stored
          and ("type 2 diabetes", "incidence-x-PRS", 10, False) in stored)
    check("T2D keeps its published HR in the full version",
          stored[("type 2 diabetes", "incidence-x-PRS", 10, False)][3] == hr)


def _run() -> int:
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                _fails.append(f"{name}: {type(e).__name__}: {e}")
    print(f"\n{'all passed' if not _fails else f'{len(_fails)} failed: ' + ', '.join(_fails[:10])}")
    return 1 if _fails else 0


if __name__ == "__main__":
    sys.exit(_run())
