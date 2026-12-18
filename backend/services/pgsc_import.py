"""Import a pgsc_calc run (PGS Catalog Calculator, HGDP+1kGP reference)
into prs_scores, one row per selected score, and retire the sparse
hand-picked scores it replaces.

Input is the calculator's results tree for one or more batches:

    <dir>/batchNN/<sampleset>/score/<sampleset>_pgs.txt.gz
    <dir>/batchNN/<sampleset>/score/<sampleset>_popsimilarity.txt.gz
    <dir>/batchNN/<sampleset>/match/<sampleset>_summary.csv

(pgsc_calc v2.3.0, --run_ancestry on: the plain-scoring build's
aggregated_scores.txt.gz becomes <sampleset>_pgs.txt.gz once ancestry
calibration runs, and MostSimilarPop moves out to its own file.)

<sampleset>_pgs.txt.gz is long: one row per (IID, PGS) with SUM, and
with --run_ancestry also Z_MostSimilarPop and percentile_MostSimilarPop
(the score against the reference population the sample is nearest to)
and Z_norm1 / Z_norm2 (mean, then mean and variance, adjusted by PCs).
PGS is the scoring file's stem including its harmonization suffix
(PGS000008_hmPOS_GRCh38); this module strips that to the bare pgs_id
everywhere it reads or writes one.

<sampleset>_popsimilarity.txt.gz is one row per sample (reference rows
too): the 10 reference PCs, RF_P_* per-superpopulation probabilities,
and the two fields the scorer needs, MostSimilarPop and
MostSimilarPop_LowConfidence.

The match summary gives per-score matched / unmatched counts, which
become n_used and coverage; its `accession` column carries the same
harmonization suffix as `PGS` above.

Every catalog fact on the row (trait, panel, publication, training n,
development ancestry, evaluation count, method) comes from
pgs_catalog_scores at import time, so the row says what the selection
said when it was scored.

The percentile is calibrated against the reference population's
distribution; a published reference distribution for the score in
pgs_reference_distributions (a UKB quantile table) is preferred when one
is stored, and the row's reference_source says which was used.
"""

from __future__ import annotations

import csv
import glob
import gzip
import hashlib
import io
import json
import os
import re
import uuid
from typing import Any, Callable, Optional

from .evidence_tiers import tier_prs

REFERENCE_VERSION = "pgsc_HGDP+1kGP_v1"
TAIL_FLAG = "tail — reference n small"
COVERAGE_FLAG_BELOW = 0.95
Log = Callable[[str], None]


# ---------------------------------------------------------------- parse --

def _open(path: str):
    if path.endswith(".gz"):
        return io.TextIOWrapper(gzip.open(path, "rb"), encoding="utf-8")
    return open(path, encoding="utf-8")


def bare_pgs_id(name: str) -> str:
    """PGS000008_hmPOS_GRCh38 (a scoring-file stem, however the calculator
    spells the harmonization suffix) → PGS000008. Everywhere else in this
    module compares by the bare id, since the catalog table keys on it."""
    m = re.match(r"(PGS\d+)", name)
    return m.group(1) if m else name


def read_aggregated(path: str, sample: Optional[str] = None) -> dict[str, dict]:
    """pgs_id → the calculator's row for the sample (the only sample when
    `sample` is None; the file may still carry reference rows, which are
    skipped by sampleset == 'reference')."""
    out: dict[str, dict] = {}
    seen: set = set()
    with _open(path) as f:
        reader = csv.DictReader(f, delimiter="\t")
        for row in reader:
            if row.get("sampleset") == "reference":
                continue
            if sample and row.get("IID") != sample:
                continue
            seen.add(row.get("IID"))
            out[bare_pgs_id(row["PGS"])] = row
    # With no sample named, two people's scores in one file overwrote each
    # other and the last one won — to be stored under whoever this import
    # was for (tenancy audit, Oct 2026). Name the sample, or fail.
    if not sample and len(seen) > 1:
        raise ValueError(f"{path} holds {len(seen)} samples; name the one to import")
    return out


def read_popsimilarity(path: str, sample: Optional[str] = None) -> dict[str, dict]:
    """IID → {superpopulation, low_confidence, pcs, probabilities} from
    <sampleset>_popsimilarity.txt.gz (one row per sample, reference rows
    included and skipped here). Present whenever the run used
    --run_ancestry; MostSimilarPop used to live on the score file itself
    and moved here at some point before pgsc_calc v2.3.0."""
    out: dict[str, dict] = {}
    if not path or not os.path.exists(path):
        return out
    with _open(path) as f:
        for row in csv.DictReader(f, delimiter="\t"):
            if row.get("sampleset") == "reference":
                continue
            if sample and row.get("IID") != sample:
                continue
            probs = {k[len("RF_P_"):]: _float(v) for k, v in row.items() if k.startswith("RF_P_")}
            out[row["IID"]] = {
                "superpopulation": row.get("MostSimilarPop") or None,
                "low_confidence": str(row.get("MostSimilarPop_LowConfidence", "")).strip().lower() in ("true", "1"),
                "pcs": [_float(row.get(f"PC{i}")) for i in range(1, 11) if row.get(f"PC{i}") is not None],
                "probabilities": {k: v for k, v in probs.items() if v is not None},
            }
    return out


def read_match_summary(path: str) -> dict[str, dict]:
    """pgs_id → {matched, unmatched, excluded, total, match_rate, score_pass}."""
    out: dict[str, dict] = {}
    with _open(path) as f:
        for row in csv.DictReader(f):
            acc = bare_pgs_id(row["accession"])
            d = out.setdefault(acc, {"matched": 0, "unmatched": 0, "excluded": 0, "score_pass": row.get("score_pass") == "true"})
            status = row.get("match_status")
            n = int(float(row.get("count") or 0))
            if status == "matched":
                d["matched"] += n
            elif status == "unmatched":
                d["unmatched"] += n
            else:
                d["excluded"] += n
    for d in out.values():
        d["total"] = d["matched"] + d["unmatched"] + d["excluded"]
        d["match_rate"] = round(d["matched"] / d["total"], 4) if d["total"] else 0.0
    return out


def _float(v) -> Optional[float]:
    if v in (None, "", "NA", "NaN", "nan"):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def find_batches(results_dir: str) -> list[dict]:
    """Every batch under `results_dir` that has a scored-PGS output file.
    pgsc_calc names it <sampleset>_pgs.txt.gz once --run_ancestry is on
    (aggregated_scores.txt.gz without it); both are looked for, since a
    batch run without ancestry calibration is still a valid, if uncalibrated,
    import."""
    found = []
    patterns = ("*_pgs.txt.gz", "aggregated_scores.txt.gz")
    seen_dirs: set = set()
    for pattern in patterns:
        for agg in sorted(glob.glob(os.path.join(results_dir, "**", "score", pattern), recursive=True)):
            sampleset_dir = os.path.dirname(os.path.dirname(agg))
            if sampleset_dir in seen_dirs:
                continue
            seen_dirs.add(sampleset_dir)
            sampleset = os.path.basename(sampleset_dir)
            score_dir = os.path.dirname(agg)
            popsim = os.path.join(score_dir, f"{sampleset}_popsimilarity.txt.gz")
            summary = os.path.join(sampleset_dir, "match", f"{sampleset}_summary.csv")
            found.append({"aggregated": agg,
                         "popsimilarity": popsim if os.path.exists(popsim) else None,
                         "summary": summary if os.path.exists(summary) else None,
                         "sampleset": sampleset, "batch": os.path.basename(os.path.dirname(sampleset_dir))})
    return found


# ------------------------------------------------------------- one score --

def score_row(pgs_id: str, calc: dict, match: Optional[dict], cat: Optional[dict], user_pop: Optional[str],
              published: Optional[dict] = None) -> dict[str, Any]:
    """One prs_scores row from the calculator row, the match summary, the
    catalog row and the person's inferred superpopulation. Pure."""
    cat = cat or {}
    raw = _float(calc.get("SUM"))
    z_pop = _float(calc.get("Z_MostSimilarPop"))
    pct_pop = _float(calc.get("percentile_MostSimilarPop"))
    z_norm1 = _float(calc.get("Z_norm1"))
    z_norm2 = _float(calc.get("Z_norm2"))
    pop = calc.get("MostSimilarPop") or user_pop
    low_conf = str(calc.get("MostSimilarPop_LowConfidence", "")).lower() in ("true", "1")

    percentile, z, method, ref_source, reason = pct_pop, z_pop, "pgsc_calc:MostSimilarPop", f"{REFERENCE_VERSION}:{pop}", None
    if published and published.get("quantiles") and raw is not None:
        p = _published_percentile(published, raw)
        if p is not None:
            percentile, method, ref_source = p, "published-reference", f"{published['source']}:{published.get('cohort') or ''}"
            z = ((raw - published["mean"]) / published["sd"]) if published.get("sd") else z
    if percentile is None:
        if raw is None:
            reason = "score not computed (no matched variants passed the calculator's checks)"
        elif pop is None:
            reason = "no reference population assigned"
        else:
            reason = "no percentile from the calculator (score computed, reference distribution missing)"
    calibrated = percentile is not None

    tail = None
    if percentile is not None and (percentile > 99 or percentile < 1):
        tail = TAIL_FLAG
    n_used = match["matched"] if match else None
    coverage = match["match_rate"] if match else None
    coverage_flag = (coverage is not None and coverage < COVERAGE_FLAG_BELOW)

    training_n = cat.get("training_n") or cat.get("gwas_n")
    eval_count = cat.get("catalog_eval_count")
    tier, tier_rule = tier_prs(training_n, None, eval_count=eval_count)
    dev_class = cat.get("dev_ancestry_class")
    if dev_class == "EUR":
        portability_flag = bool(user_pop and user_pop != "EUR")
        note = ("trained in EUR cohorts, matching your ancestry" if not portability_flag
                else f"trained in EUR cohorts; your inferred ancestry is {user_pop}")
    elif dev_class == "multi_incl_EUR":
        portability_flag = False
        note = "trained on a multi-ancestry cohort that includes EUR"
    elif dev_class in (None, "NR"):
        portability_flag = True
        note = "training ancestry not recorded"
    else:
        portability_flag = True
        note = f"development ancestry {dev_class} does not match the EUR reference"
    if low_conf:
        note += "; the calculator's population assignment is low confidence"

    row = {
        "pgs_id": pgs_id,
        "trait": cat.get("trait_name") or pgs_id,
        "trait_efo": cat.get("trait_efo"),
        "category": cat.get("panel") or "screening",
        "panel": cat.get("panel") or "screening",
        "raw_score": raw,
        "z": z,
        "percentile": percentile,
        "percentiles_by_population": {k: v for k, v in {
            f"{pop}": pct_pop, "z_most_similar_pop": z_pop, "z_norm1_pc_mean_adjusted": z_norm1,
            "z_norm2_pc_mean_variance_adjusted": z_norm2}.items() if v is not None and k != "None"},
        "calibrated": calibrated,
        "reason": reason,
        "ancestry_method": method,
        "reference_population": pop,
        "reference_version": REFERENCE_VERSION,
        "reference_source": ref_source,
        "score_version": f"{pgs_id} pgsc_calc n_used={n_used} coverage={coverage}",
        "coverage": coverage,
        "coverage_depth_backed": None,
        "coverage_flag": coverage_flag,
        "n_used": n_used,
        "n_resolved": n_used,
        "n_score_variants": match["total"] if match else cat.get("n_variants"),
        "training_ancestry": dev_class,
        "portability_flag": portability_flag,
        "portability_note": note,
        "evidence_tier": tier,
        "tier_rule": tier_rule,
        "n_gwas": training_n,
        "external_validation": (eval_count or 0) >= 2,
        "catalog_eval_count": eval_count,
        "publication": cat.get("publication"),
        "method_name": cat.get("method_name"),
        "tail_flag": tail,
        "absent_as_homref": True,
        "selected_by": cat.get("selected_by"),
        "source": "pgsc_calc",
        "polarity_flipped": False,
    }
    from .prs_polarity import normalize_score_row
    row = normalize_score_row(row)
    if row.get("percentile") is not None and (row["percentile"] > 99 or row["percentile"] < 1):
        row["tail_flag"] = TAIL_FLAG
    else:
        row["tail_flag"] = None
    return row


def _published_percentile(published: dict, raw: float) -> Optional[float]:
    """Percentile of `raw` against a stored quantile table
    {"1": x, "5": x, ..., "99": x}; linear between quantiles."""
    q = published.get("quantiles") or {}
    try:
        pts = sorted((float(k), float(v)) for k, v in q.items())
    except (TypeError, ValueError):
        return None
    if len(pts) < 2:
        return None
    if raw <= pts[0][1]:
        return pts[0][0]
    if raw >= pts[-1][1]:
        return pts[-1][0]
    for (p0, v0), (p1, v1) in zip(pts, pts[1:]):
        if v0 <= raw <= v1:
            return round(p0 + (p1 - p0) * ((raw - v0) / (v1 - v0) if v1 > v0 else 0), 2)
    return None


# ------------------------------------------------------------ persist --

_INSERT_COLS = ("user_id", "pgs_id", "trait", "trait_efo", "category", "panel", "raw_score", "z", "percentile",
                "percentiles_by_population", "calibrated", "reason", "ancestry_method", "reference_population",
                "reference_version", "reference_source", "score_version", "coverage", "coverage_depth_backed",
                "coverage_flag", "n_used", "n_resolved", "training_ancestry", "portability_flag", "portability_note",
                "evidence_tier", "tier_rule", "n_gwas", "external_validation", "catalog_eval_count", "publication",
                "method_name", "tail_flag", "absent_as_homref", "selected_by", "source", "polarity_flipped",
                "run_id", "config_hash", "genome_version", "previous_percentile", "previous_method", "previous_run_id")
_JSON = {"percentiles_by_population", "publication"}


def import_run(conn, user_id, results_dir: str, *, sample: Optional[str] = None, reason: str = "pgsc_calc import",
               log: Optional[Log] = None) -> dict[str, Any]:
    """Read every batch under results_dir and write prs_scores rows with
    source = 'pgsc_calc'. Rows already present for the same pgs_id are
    replaced, keeping the previous percentile and method on the row.
    Then retire the in-app rows the selection superseded."""
    from . import pgs_catalog as C
    from .prs_scoring import _genome_version
    from .genome_sources import is_array_primary
    log = log or (lambda _m: None)
    # pgsc_calc runs on a VCF that fill_homref.py has padded with 0/0 at every
    # absent score site. On a chip genome an absent site is unassayed, not
    # reference, so those scores would be built on calls nobody made.
    if is_array_primary(conn, user_id):
        raise ValueError("refusing pgsc_calc import: the primary genome is a genotyping array, "
                         "and pgsc_calc results assume absent sites are reference")
    batches = find_batches(results_dir)
    if not batches:
        raise FileNotFoundError(f"no *_pgs.txt.gz or aggregated_scores.txt.gz under {results_dir}")
    catalog = {r["pgs_id"]: r for r in C.selected(conn)}
    for r in conn.execute("SELECT pgs_id, trait_efo, trait_name, panel, training_n, gwas_n, dev_ancestry_class, "
                          "catalog_eval_count, publication, method_name, n_variants FROM pgs_catalog_scores").fetchall():
        catalog.setdefault(r["pgs_id"], dict(r))
    for v in catalog.values():
        if isinstance(v.get("publication"), str):
            try:
                v["publication"] = json.loads(v["publication"])
            except Exception:
                pass
    published = {r["pgs_id"]: dict(r) for r in conn.execute(
        "SELECT pgs_id, source, cohort, n, mean, sd, quantiles FROM pgs_reference_distributions").fetchall()}
    for v in published.values():
        if isinstance(v.get("quantiles"), str):
            v["quantiles"] = json.loads(v["quantiles"])
    anc = conn.execute("SELECT superpopulation FROM user_ancestry WHERE user_id = ?", [user_id]).fetchone()
    user_pop = anc["superpopulation"] if anc else None

    # The calculator's own ancestry call (RandomForest against the
    # HGDP+1kGP reference PCs) is the same for every batch — read it once,
    # from whichever batch carries it, and prefer it over the in-app
    # PC-regression estimate above.
    calc_ancestry: dict = {}
    for b in batches:
        if b.get("popsimilarity"):
            ps = read_popsimilarity(b["popsimilarity"], sample)
            if ps:
                calc_ancestry = next(iter(ps.values()))
                break
    if calc_ancestry.get("superpopulation"):
        user_pop = calc_ancestry["superpopulation"]
    low_conf = calc_ancestry.get("low_confidence", False)

    run_id = f"pgsc-{uuid.uuid4().hex[:12]}"
    sel_hash = C.selection_hash(conn)
    config_hash = hashlib.sha256(f"{sel_hash}|{REFERENCE_VERSION}|pgsc_calc".encode()).hexdigest()[:16]
    genome_version = _genome_version(conn, user_id)
    conn.execute("INSERT INTO prs_runs (run_id, user_id, reason, config_hash, reference_version, source, selection_hash, notes) "
                 "VALUES (?, ?, ?, ?, ?, 'pgsc_calc', ?, ?)",
                 [run_id, user_id, reason, config_hash, REFERENCE_VERSION, sel_hash,
                  json.dumps({"results_dir": results_dir, "batches": [b["batch"] for b in batches]})])
    previous = {r["pgs_id"]: dict(r) for r in conn.execute(
        "SELECT pgs_id, percentile, ancestry_method, run_id FROM prs_scores WHERE user_id = ? "
        "AND NOT COALESCE(apoe_excluded, false)", [user_id]).fetchall()}

    n_rows = n_cal = n_tail = 0
    calc_pops = set()
    seen: set[str] = set()
    for b in batches:
        calc = read_aggregated(b["aggregated"], sample)
        match = read_match_summary(b["summary"]) if b["summary"] else {}
        # MostSimilarPop/_LowConfidence live on the per-score row in older
        # calculator versions and in the separate popsimilarity file from
        # v2.3.0 on; only set what the row doesn't already carry.
        for crow in calc.values():
            crow.setdefault("MostSimilarPop", user_pop)
            crow.setdefault("MostSimilarPop_LowConfidence", str(low_conf))
        for pgs_id, crow in calc.items():
            row = score_row(pgs_id, crow, match.get(pgs_id), catalog.get(pgs_id), user_pop, published.get(pgs_id))
            if row["reference_population"]:
                calc_pops.add(row["reference_population"])
            prev = previous.get(pgs_id) or {}
            row.update({"user_id": user_id, "run_id": run_id, "config_hash": config_hash, "genome_version": genome_version,
                        "previous_percentile": prev.get("percentile"), "previous_method": prev.get("ancestry_method"),
                        "previous_run_id": prev.get("run_id")})
            vals = [json.dumps(row[c]) if c in _JSON and row.get(c) is not None else row.get(c) for c in _INSERT_COLS]
            cols = ", ".join(_INSERT_COLS)
            marks = ", ".join("?" for _ in _INSERT_COLS)
            updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in _INSERT_COLS if c not in ("user_id", "pgs_id"))
            conn.execute(f"INSERT INTO prs_scores ({cols}, superseded_by, retired_at, scored_at) VALUES ({marks}, NULL, NULL, now()) "
                         f"ON CONFLICT (user_id, pgs_id, apoe_excluded) DO UPDATE SET {updates}, superseded_by = NULL, "
                         f"retired_at = NULL, scored_at = now()",
                         vals)
            seen.add(pgs_id)
            n_rows += 1
            n_cal += 1 if row["calibrated"] else 0
            n_tail += 1 if row["tail_flag"] else 0
            if prev.get("percentile") is not None and row["percentile"] is not None and abs(prev["percentile"] - row["percentile"]) >= 1:
                log(f"{pgs_id} {row['trait']}: percentile {prev['percentile']} ({prev.get('ancestry_method')}) → "
                    f"{row['percentile']} ({row['ancestry_method']})")

    retired = retire_superseded(conn, user_id, catalog, seen, log=log)
    if calc_ancestry.get("superpopulation"):
        conn.execute("""
            INSERT INTO user_ancestry
                (user_id, superpopulation, confident, margin, pcs, probabilities, method,
                 reference_version, run_id, genome_version, estimated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, now())
            ON CONFLICT (user_id) DO UPDATE SET
                superpopulation = EXCLUDED.superpopulation, confident = EXCLUDED.confident,
                margin = EXCLUDED.margin, pcs = EXCLUDED.pcs, probabilities = EXCLUDED.probabilities,
                method = EXCLUDED.method, reference_version = EXCLUDED.reference_version,
                run_id = EXCLUDED.run_id, genome_version = EXCLUDED.genome_version, estimated_at = now()
        """, [user_id, calc_ancestry["superpopulation"], not low_conf,
              max(calc_ancestry.get("probabilities", {}).values() or [0]) -
              sorted(calc_ancestry.get("probabilities", {}).values() or [0, 0])[-2] if len(calc_ancestry.get("probabilities", {})) >= 2 else None,
              json.dumps(calc_ancestry.get("pcs")), json.dumps(calc_ancestry.get("probabilities")),
              "pgsc_calc RandomForest classifier vs HGDP+1kGP reference PCs",
              REFERENCE_VERSION, run_id, genome_version])
        log(f"ancestry: {calc_ancestry['superpopulation']}"
            f"{' (low confidence)' if low_conf else ''}, from pgsc_calc")
    conn.execute("UPDATE prs_runs SET n_scores = ?, n_calibrated = ?, finished_at = now() WHERE run_id = ?",
                 [n_rows, n_cal, run_id])
    conn.commit()
    summary = {"run_id": run_id, "n_scores": n_rows, "n_calibrated": n_cal, "n_tail": n_tail, "retired": retired,
               "config_hash": config_hash, "selection_hash": sel_hash, "batches": len(batches),
               "populations": sorted(calc_pops), "user_population": user_pop}
    log(f"pgsc_calc import: {summary}")
    for stage_name, mod in (("prior_phenotype", "prior_phenotype"), ("absolute_risk", "absolute_risk")):
        try:
            module = __import__(f"backend.services.{mod}", fromlist=["run_stage"])
            summary[stage_name] = module.run_stage(conn, user_id, log=log)
        except Exception as e:  # noqa: BLE001
            log(f"{stage_name} stage skipped: {e}")
    return summary


def retire_superseded(conn, user_id, catalog: dict, scored: set[str], *, log: Optional[Log] = None) -> list[dict]:
    """Every in-app row whose score is not in the scored set gets
    superseded_by = the top selected score for the same EFO trait (by the
    selection's own ranking), and retired_at. Rows stay; get_prs hides
    them unless asked. A score with no selected sibling keeps its row
    unretired, since nothing replaced it."""
    log = log or (lambda _m: None)
    by_trait: dict[str, list[dict]] = {}
    for r in catalog.values():
        if r["pgs_id"] in scored and r.get("trait_efo"):
            for efo in (r.get("trait_efo_all") or [r["trait_efo"]]):
                by_trait.setdefault(efo, []).append(r)
    for cands in by_trait.values():
        cands.sort(key=lambda r: (-(r.get("training_n") or 0), -(r.get("n_variants") or 0), r["pgs_id"]))
    old = [dict(r) for r in conn.execute(
        "SELECT pgs_id, trait FROM prs_scores WHERE user_id = ? AND source = 'in_app' AND superseded_by IS NULL", [user_id]).fetchall()]
    retired = []
    for r in old:
        if r["pgs_id"] in scored:
            continue
        efos = []
        c = catalog.get(r["pgs_id"])
        if c:
            efos = c.get("trait_efo_all") or ([c["trait_efo"]] if c.get("trait_efo") else [])
        if isinstance(efos, str):
            efos = json.loads(efos)
        replacement = None
        for efo in efos:
            if by_trait.get(efo):
                replacement = by_trait[efo][0]["pgs_id"]
                break
        if replacement:
            conn.execute("UPDATE prs_scores SET superseded_by = ?, retired_at = now() WHERE user_id = ? AND pgs_id = ?",
                         [replacement, user_id, r["pgs_id"]])
            retired.append({"pgs_id": r["pgs_id"], "trait": r["trait"], "superseded_by": replacement})
            log(f"retired {r['pgs_id']} ({r['trait']}) → {replacement}")
    return retired
