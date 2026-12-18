"""The `prs` pipeline stage: score every genome against the panel and
store the result, with what produced it.

Runs after variant ingestion (from after_variants_loaded) and before
insight generation, on demand (`pipeline.cli prs-stage`), and at startup
when the config hash changed (pipeline_versions). Output is one
prs_scores row per (user, pgs_id): raw score, z, ancestry-adjusted
percentile, the method that calibrated it, reference and score versions,
coverage and flags, portability against the score's training ancestry,
the evidence tier, and — when a row is replaced — the previous percentile
and method, so a re-score records its own discrepancy. The ancestry
estimate is written once to user_ancestry for every other stage.

The scoring itself is backend/services/prs_scoring.py; this module is
the persistence and the run bookkeeping around it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import uuid
from typing import Any, Callable, Optional

from . import prs_scoring as P
from . import usage as _usage  # HUD-38: PRS stage machine time

logger = logging.getLogger(__name__)
Log = Callable[[str], None]


def config_hash() -> str:
    """A hash of the panel config and the reference artifacts' identity
    (id, n_used, coverage) plus the ancestry panel's shape: what a stored
    row was produced against. Changing any of them changes the hash and
    re-scores every genome at the next startup."""
    h = hashlib.sha256()
    h.update(json.dumps(P.panel_config(), sort_keys=True).encode())
    try:
        h.update(json.dumps(P._index(), sort_keys=True).encode())
    except Exception:
        h.update(b"no-index")
    panel = P._ancestry_panel() or {}
    h.update(f"{panel.get('reference_panel')}|{panel.get('k')}|{len(panel.get('markers') or [])}|"
             f"{'pcs' if panel.get('sample_pcs') else 'nopcs'}".encode())
    return h.hexdigest()[:16]


def needs_rerun(conn, user_id) -> Optional[str]:
    """Why the stage should run for this person, or None when the stored
    rows match the current config and genome."""
    # Only the in-app scorer's own rows are judged: a calculator row
    # (source pgsc_calc) carries its own hash by design and the stage never
    # rewrites it, so reading one here would re-score the whole panel inside
    # the page request, every time (HUD-248).
    row = conn.execute(
        "SELECT config_hash, genome_version FROM prs_scores WHERE user_id = ? "
        "AND COALESCE(source, 'in_app') <> 'pgsc_calc' AND superseded_by IS NULL "
        "ORDER BY pgs_id LIMIT 1", [user_id]).fetchone()
    if not row:
        calc = conn.execute("SELECT genome_version FROM prs_scores WHERE user_id = ? "
                            "AND source = 'pgsc_calc' LIMIT 1", [user_id]).fetchone()
        if not calc:
            return "no stored scores"
        # Calculator rows only: the stage can't redo them, but a new genome
        # still has to be noticed.
        return None if calc["genome_version"] == P._genome_version(conn, user_id) else "genome changed"
    if row["config_hash"] != config_hash():
        return "config changed"
    if row["genome_version"] != P._genome_version(conn, user_id):
        return "genome changed"
    return None


@_usage.genome_job("prs")
def run_prs_stage(conn, user_id, *, reason: str = "manual", log: Optional[Log] = None) -> dict[str, Any]:
    """Score and persist. Returns the run summary."""
    log = log or (lambda _m: None)
    run_id = f"prs-{uuid.uuid4().hex[:12]}"
    chash = config_hash()
    P.invalidate_cache(str(user_id))
    # Every version of every score, whatever the person's APOE preference
    # (HUD-109): what is stored never depends on it; the gate is on reading.
    result = P.compute_all(conn, user_id, gated=False)
    genome_version = P._genome_version(conn, user_id)
    conn.execute("INSERT INTO prs_runs (run_id, user_id, reason, config_hash, reference_version) VALUES (?, ?, ?, ?, ?)",
                 [run_id, user_id, reason, chash, result.get("reference_version")])

    # Keyed by version: an APOE-excluded row's previous percentile is only
    # ever its own version's (spec §1.5).
    previous = {(r["pgs_id"], bool(r["apoe_excluded"])): dict(r) for r in conn.execute(
        "SELECT pgs_id, percentile, ancestry_method, run_id, source, apoe_excluded FROM prs_scores WHERE user_id = ?",
        [user_id]).fetchall()}
    scores = result.get("scores") or []
    n_cal = 0
    for sc in scores:
        version = bool(sc.get("apoe_excluded"))
        prev = previous.get((sc["pgs_id"], version)) or {}
        if prev.get("source") == "pgsc_calc":
            # The calculator's row for this score stands; the in-app scorer
            # never writes over a calibrated genome-wide result.
            continue
        n_cal += 1 if sc.get("calibrated") else 0
        conn.execute("""
            INSERT INTO prs_scores
                (user_id, pgs_id, trait, category, raw_score, z, percentile, percentiles_by_population,
                 calibrated, reason, ancestry_method, reference_population, reference_version, score_version,
                 coverage, coverage_depth_backed, coverage_flag, n_used, n_resolved,
                 training_ancestry, portability_flag, portability_note, evidence_tier, tier_rule,
                 n_gwas, external_validation, publication, histogram,
                 run_id, config_hash, genome_version, previous_percentile, previous_method, previous_run_id,
                 absent_as_homref, n_called, n_not_assayed, site_coverage, weight_coverage, coverage_gate_passed,
                 apoe_excluded, scored_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?, now())
            ON CONFLICT (user_id, pgs_id, apoe_excluded) DO UPDATE SET
                trait = EXCLUDED.trait, category = EXCLUDED.category, raw_score = EXCLUDED.raw_score,
                z = EXCLUDED.z, percentile = EXCLUDED.percentile,
                percentiles_by_population = EXCLUDED.percentiles_by_population,
                calibrated = EXCLUDED.calibrated, reason = EXCLUDED.reason,
                ancestry_method = EXCLUDED.ancestry_method, reference_population = EXCLUDED.reference_population,
                reference_version = EXCLUDED.reference_version, score_version = EXCLUDED.score_version,
                coverage = EXCLUDED.coverage, coverage_depth_backed = EXCLUDED.coverage_depth_backed,
                coverage_flag = EXCLUDED.coverage_flag, n_used = EXCLUDED.n_used, n_resolved = EXCLUDED.n_resolved,
                training_ancestry = EXCLUDED.training_ancestry, portability_flag = EXCLUDED.portability_flag,
                portability_note = EXCLUDED.portability_note, evidence_tier = EXCLUDED.evidence_tier,
                tier_rule = EXCLUDED.tier_rule, n_gwas = EXCLUDED.n_gwas,
                external_validation = EXCLUDED.external_validation, publication = EXCLUDED.publication,
                histogram = EXCLUDED.histogram, run_id = EXCLUDED.run_id, config_hash = EXCLUDED.config_hash,
                genome_version = EXCLUDED.genome_version, previous_percentile = EXCLUDED.previous_percentile,
                previous_method = EXCLUDED.previous_method, previous_run_id = EXCLUDED.previous_run_id,
                absent_as_homref = EXCLUDED.absent_as_homref, n_called = EXCLUDED.n_called,
                n_not_assayed = EXCLUDED.n_not_assayed, site_coverage = EXCLUDED.site_coverage,
                weight_coverage = EXCLUDED.weight_coverage, coverage_gate_passed = EXCLUDED.coverage_gate_passed,
                scored_at = now()
        """, [user_id, sc["pgs_id"], sc.get("trait"), sc.get("category"), sc.get("raw"), sc.get("z"),
              sc.get("percentile"), json.dumps(sc.get("percentiles_by_population")) if sc.get("percentiles_by_population") else None,
              bool(sc.get("calibrated")), sc.get("reason"), sc.get("ancestry_method"), sc.get("reference_population"),
              result.get("reference_version"), sc.get("score_version"),
              sc.get("coverage"), sc.get("coverage_depth_backed"), sc.get("coverage_flag"), sc.get("n_used"), sc.get("n_resolved"),
              sc.get("training_ancestry"), sc.get("portability_flag"), sc.get("portability_note"),
              sc.get("evidence_tier"), sc.get("tier_rule"), sc.get("n_gwas"), sc.get("external_validation"),
              json.dumps(sc.get("publication")) if sc.get("publication") else None,
              json.dumps(sc.get("histogram")) if sc.get("histogram") else None,
              run_id, chash, genome_version, prev.get("percentile"), prev.get("ancestry_method"), prev.get("run_id"),
              sc.get("absent_as_homref", True), sc.get("n_called"), sc.get("n_not_assayed"),
              sc.get("site_coverage"), sc.get("weight_coverage"), sc.get("coverage_gate_passed"), version])
        if prev and prev.get("percentile") is not None and sc.get("percentile") is not None \
                and abs(prev["percentile"] - sc["percentile"]) >= 1:
            log(f"{sc['pgs_id']} {sc.get('trait')}: percentile {prev['percentile']} ({prev.get('ancestry_method')}) "
                f"→ {sc['percentile']} ({sc.get('ancestry_method')})")
    # In-app scores that left the panel are removed; nothing is shown
    # without a config to stand on. Calculator rows (source pgsc_calc)
    # and retired rows (superseded_by set) belong to the import, not here.
    keep = [sc["pgs_id"] for sc in scores if not sc.get("apoe_excluded")]
    keep_x = [sc["pgs_id"] for sc in scores if sc.get("apoe_excluded")]
    if keep:
        placeholders = ",".join("?" for _ in keep)
        conn.execute(f"DELETE FROM prs_scores WHERE user_id = ? AND source = 'in_app' AND superseded_by IS NULL "
                     f"AND NOT COALESCE(apoe_excluded, false) AND pgs_id NOT IN ({placeholders})", [user_id, *keep])
        # An excluded version whose artifact is gone leaves too; with none
        # left, every excluded row (NOT IN (NULL) would match nothing).
        xnot = f" AND pgs_id NOT IN ({','.join('?' for _ in keep_x)})" if keep_x else ""
        conn.execute(f"DELETE FROM prs_scores WHERE user_id = ? AND source = 'in_app' AND superseded_by IS NULL "
                     f"AND COALESCE(apoe_excluded, false){xnot}", [user_id, *keep_x])
    else:
        conn.execute("DELETE FROM prs_scores WHERE user_id = ? AND source = 'in_app' AND superseded_by IS NULL", [user_id])

    anc = result.get("ancestry")
    if anc:
        conn.execute("""
            INSERT INTO user_ancestry
                (user_id, superpopulation, confident, margin, pcs, distances, probabilities, method,
                 reference_version, markers_resolved, markers_imputed, run_id, genome_version,
                 absent_as_homref, markers_not_assayed, estimated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, now())
            ON CONFLICT (user_id) DO UPDATE SET
                superpopulation = EXCLUDED.superpopulation, confident = EXCLUDED.confident, margin = EXCLUDED.margin,
                pcs = EXCLUDED.pcs, distances = EXCLUDED.distances, probabilities = EXCLUDED.probabilities,
                method = EXCLUDED.method, reference_version = EXCLUDED.reference_version,
                markers_resolved = EXCLUDED.markers_resolved, markers_imputed = EXCLUDED.markers_imputed,
                run_id = EXCLUDED.run_id, genome_version = EXCLUDED.genome_version,
                absent_as_homref = EXCLUDED.absent_as_homref, markers_not_assayed = EXCLUDED.markers_not_assayed,
                estimated_at = now()
        """, [user_id, anc.get("superpopulation"), anc.get("confident"), anc.get("margin"),
              json.dumps(anc.get("pcs_full") or anc.get("pcs")), json.dumps(anc.get("distances")),
              json.dumps(population_probabilities(anc.get("distances"))),
              "PCA projection onto 1000G AIM panel; nearest superpopulation centroid",
              result.get("reference_version"), anc.get("markers_resolved"), anc.get("markers_imputed"),
              run_id, genome_version, anc.get("absent_as_homref", True), anc.get("markers_not_assayed")])
    conn.execute("UPDATE prs_runs SET n_scores = ?, n_calibrated = ?, finished_at = now() WHERE run_id = ?",
                 [len(scores), n_cal, run_id])
    conn.commit()
    summary = {"run_id": run_id, "reason": reason, "n_scores": len(scores), "n_calibrated": n_cal,
               "config_hash": chash, "build": result.get("build"), "ancestry": anc and anc.get("superpopulation")}
    log(f"prs stage: {summary}")
    # The prior side changed: re-evaluate every prior against the observations.
    try:
        from .prior_phenotype import run_stage as prior_stage
        summary["prior_phenotype"] = prior_stage(conn, user_id, log=log)
    except Exception as e:  # noqa: BLE001
        log(f"prior_phenotype stage skipped: {e}")
    try:
        from .absolute_risk import run_stage as risk_stage
        summary["absolute_risk"] = risk_stage(conn, user_id, log=log)
    except Exception as e:  # noqa: BLE001
        log(f"absolute_risk stage skipped: {e}")
    return summary


def population_probabilities(distances: Optional[dict]) -> Optional[dict]:
    """Soft assignment from centroid distances: softmax of -d²/scale,
    scale = the smallest distance², so the nearest is the reference and
    the rest fall off with distance. A summary, not a likelihood model."""
    if not distances:
        return None
    import math
    d2 = {k: float(v) ** 2 for k, v in distances.items()}
    scale = max(min(d2.values()), 1e-9)
    w = {k: math.exp(-(v - min(d2.values())) / scale) for k, v in d2.items()}
    tot = sum(w.values()) or 1.0
    return {k: round(v / tot, 3) for k, v in sorted(w.items(), key=lambda kv: -kv[1])}


def run_prs_stage_for_all(conn, *, reason: str = "config changed", log: Optional[Log] = None) -> set:
    """Every user with variants. Returns the user ids scored."""
    log = log or (lambda _m: None)
    users: list = []
    # Prefer genome_sources (1 row per import) over scanning 5M*N variants rows (HUD-526).
    try:
        users = [r["user_id"] for r in conn.execute(
            "SELECT DISTINCT user_id FROM genome_sources WHERE user_id IS NOT NULL ORDER BY user_id"
        ).fetchall()]
    except Exception:  # noqa: BLE001 — minimal test schemas without genome_sources
        pass
    if not users:
        users = [r["user_id"] for r in conn.execute(
            "SELECT DISTINCT user_id FROM variants WHERE user_id IS NOT NULL ORDER BY user_id").fetchall()]
    done: set = set()
    for uid in users:
        try:
            run_prs_stage(conn, uid, reason=reason, log=log)
            done.add(uid)
        except Exception as e:  # noqa: BLE001
            logger.exception("prs stage failed for user %s: %s", uid, e)
            log(f"prs stage failed for user {uid}: {e}")
    return done


# ---------------------------------------------------------------- reading --

_LOADS = ("percentiles_by_population", "publication", "histogram")


DEFAULT_PANELS = ("screening", "clinical")


def load_scores(conn, user_id, *, panels: Optional[tuple] = None, include_superseded: bool = False,
                trait: Optional[str] = None) -> Optional[dict[str, Any]]:
    """The stored panel for a person in the shape /api/genome/prs serves,
    or None when the stage has not run. `panels` limits to those panel
    tags (None = every panel); retired rows are left out unless asked."""
    sql = "SELECT * FROM prs_scores WHERE user_id = ?"
    params: list = [user_id]
    if not include_superseded:
        sql += " AND superseded_by IS NULL"
    # While APOE is not shown, Alzheimer's scores leave (HUD-66) — from the
    # rows, the panel counts and the retired count — and the scores that
    # may carry APOE are withheld: listed, every figure null, one constant
    # reason (HUD-109 review S1, disclosure.gate_scores).
    from .disclosure import alzheimer_pgs_sql, apoe_hidden, gate_scores
    hidden = apoe_hidden(conn, user_id)
    # Counts below: Alzheimer's out while hidden; one row per score either
    # way (the version the person is served).
    gate = (f" AND NOT {alzheimer_pgs_sql()} AND (COALESCE(apoe_excluded, false) OR pgs_id NOT IN "
            f"(SELECT x.pgs_id FROM prs_scores x WHERE x.user_id = prs_scores.user_id "
            f"AND COALESCE(x.apoe_excluded, false)))") if hidden else " AND NOT COALESCE(apoe_excluded, false)"
    sql += " ORDER BY COALESCE(panel, category), trait, pgs_id"
    rows = conn.execute(sql, params).fetchall()
    rows = gate_scores([dict(r) for r in rows], hidden=hidden)
    if not rows:
        return None
    from .prs_polarity import normalize_score_row, polarity_note
    panel_set = set(panels) if panels else None
    trait_q = trait.lower() if trait else None
    scores = []
    for r in rows:
        d = dict(r)
        # Which version this is (HUD-109): `score_id` names it, `label` is
        # the constant line an excluded version carries where it applies.
        d["apoe_excluded"] = bool(d.get("apoe_excluded"))
        d.setdefault("label", None)
        d.setdefault("score_id", f"{d['pgs_id']}_xAPOE" if d["apoe_excluded"] else d["pgs_id"])
        for k in _LOADS:
            if isinstance(d.get(k), str):
                try:
                    d[k] = json.loads(d[k])
                except Exception:
                    pass
        d["raw"] = d.pop("raw_score", None)
        d = normalize_score_row(d)
        # Filter panels and trait AFTER normalization so pre-m257 rows with
        # overridden traits/panels (e.g. PGS002768 -> osteoporosis/clinical)
        # match the canonical panel and trait name consistently.
        eff_panel = d.get("panel") or d.get("category")
        if panel_set and eff_panel not in panel_set:
            continue
        if trait_q and trait_q not in (d.get("trait") or "").lower():
            continue
        d["polarity_note"] = polarity_note(d.get("pgs_id"))
        d["ancestry_used"] = d.get("reference_population")
        d["scored_at"] = str(d["scored_at"]) if d.get("scored_at") else None
        # Rows written before m158 have no flag: they were whole-genome scores.
        if d.get("absent_as_homref") is None:
            d["absent_as_homref"] = True
        d["coverage_label"] = P.coverage_label(d)
        scores.append(d)
    if not scores:
        return None
    scores.sort(key=lambda sc: (sc.get("panel") or sc.get("category") or "", sc.get("trait") or "", sc.get("pgs_id") or ""))
    ids = sorted({sc["pgs_id"] for sc in scores})
    described = {r["pgs_id"]: r["trait_description"] for r in conn.execute(
        "SELECT pgs_id, trait_description FROM pgs_catalog_scores WHERE pgs_id IN ("
        + ",".join("?" for _ in ids) + ")", ids).fetchall()}
    for sc in scores:
        sc["trait_description"] = described.get(sc["pgs_id"])
    anc_row = conn.execute("SELECT * FROM user_ancestry WHERE user_id = ?", [user_id]).fetchone()
    ancestry = None
    if anc_row:
        a = dict(anc_row)
        for k in ("pcs", "distances", "probabilities"):
            if isinstance(a.get(k), str):
                try:
                    a[k] = json.loads(a[k])
                except Exception:
                    pass
        ancestry = {"superpopulation": a["superpopulation"], "confident": a["confident"], "margin": a["margin"],
                    "confidence": a["margin"], "pcs": a.get("pcs"), "distances": a.get("distances"),
                    "probabilities": a.get("probabilities"), "method": a.get("method"),
                    "reference_version": a.get("reference_version"), "estimated_at": str(a.get("estimated_at"))}
    first = scores[0]
    counts = {r["panel"]: r["n"] for r in conn.execute(
        "SELECT COALESCE(panel, category) AS panel, COUNT(*) AS n FROM prs_scores WHERE user_id = ? AND superseded_by IS NULL "
        + gate + " GROUP BY COALESCE(panel, category)", [user_id]).fetchall()}
    n_retired = conn.execute("SELECT COUNT(*) AS n FROM prs_scores WHERE user_id = ? AND superseded_by IS NOT NULL"
                             + gate, [user_id]).fetchone()["n"]
    return {
        "build": "GRCh38",
        "panels": counts,
        "n_retired": n_retired,
        "sources": sorted({sc.get("source") or "in_app" for sc in scores}),
        "ancestry": ancestry,
        "reference_version": first.get("reference_version"),
        "config_hash": first.get("config_hash"),
        "run_id": first.get("run_id"),
        "scored_at": first.get("scored_at"),
        "portability_caveat": (None if (ancestry and ancestry["superpopulation"] == "EUR" and ancestry["confident"])
                               else P.DISCLAIMER),
        "scores": scores,
        "absent_as_homref": all(sc.get("absent_as_homref", True) for sc in scores),
        "coverage_min": (None if all(sc.get("absent_as_homref", True) for sc in scores)
                         else P.ARRAY_COVERAGE_MIN),
        "disclaimer": P.DISCLAIMER,
        "source": "prs_scores",
    }
