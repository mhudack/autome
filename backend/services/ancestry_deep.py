"""Deep Ancestry engine — 26-population 1000 Genomes regional affinity,
curated Neanderthal & Denisovan archaic-introgressed loci, and classic human
evolutionary adaptation stories.

Framing & evidence rules (enforced here and in the frontend):
  * Regional affinity reports Euclidean distance to 26 empirical 1000 Genomes
    population centroids in the exact same 887-AIM 10-PC space used by PRS
    calibration — NEVER fake "percent-identity" claims.
  * Archaic heritage and evolutionary adaptations route every locus through
    `backend/services/site_calls.site_calls`, so on WGS an absent variant row
    is treated as homozygous reference ONLY with depth/callable-block evidence
    (never asserted from absence alone!), low-DP (<20) / low-GQ (<20) /
    EXCLUDED calls are gated out, and genotyping chips mark absent loci
    `not_assayed`.
  * Copy counts are presented in plain language — NEVER raw VCF `0/1` tokens.
  * ZERO APOE leakage: defensive load-time assertion rejects any marker in or
    near the APOE fail-closed window (chr19:44.4–45.4 Mb) or LD proxy list.
"""

from __future__ import annotations

import json
import math
import os
from functools import lru_cache
from typing import Any, Optional

from .apoe_rsids import FALLBACK_RSIDS as APOE_FALLBACK_RSIDS
from .call_quality import EXCLUDED
from .disclosure import APOE_RSIDS, FAIL_CLOSED_WINDOW
from .prs import is_strand_ambiguous
from .site_calls import MIN_DEPTH, site_calls as fetch_site_calls

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "data", "ancestry")

_COMPLEMENT = {"A": "T", "T": "A", "C": "G", "G": "C"}
_NOCALL_TOKENS = {".", ""}
_FLAG_TOKENS = {"False", "True"}
_APOE_RSID_SET = frozenset(r.lower() for r in (*APOE_RSIDS, *APOE_FALLBACK_RSIDS))

REGIONAL_FRAMING_NOTE = (
    "Distances measure whole-genome similarity to 26 empirical 1000 Genomes "
    "regional reference clusters across 10 principal components — not "
    "percentages of regional ancestry. Neighboring within-continent clusters "
    "(such as Northern and Western European or South Asian populations) "
    "overlap substantially in this 887-marker PCA, so small distance "
    "differences between top groups are not sharp distinctions."
)


def _chrom_norm(chrom: str) -> str:
    c = (chrom or "").strip().lower()
    suffix = c[3:] if c.startswith("chr") else c
    if suffix in ("x", "y", "m", "mt"):
        suffix = suffix.upper()
    return f"chr{suffix}"


def _is_apoe_forbidden(marker: dict[str, Any]) -> bool:
    """True if a marker touches the APOE fail-closed window or proxy list."""
    rsid = str(marker.get("rsid") or "").strip().lower()
    if rsid in _APOE_RSID_SET:
        return True
    chrom = _chrom_norm(str(marker.get("chrom") or ""))
    pos = int(marker.get("pos") or 0)
    if chrom == "chr19" and FAIL_CLOSED_WINDOW[0] <= pos <= FAIL_CLOSED_WINDOW[1]:
        return True
    return False


def _validate_markers_no_apoe(markers: list[dict[str, Any]], label: str) -> None:
    for m in markers:
        if _is_apoe_forbidden(m):
            raise ValueError(f"APOE-region marker forbidden in {label}: {m.get('rsid')} {m.get('chrom')}:{m.get('pos')}")


@lru_cache(maxsize=1)
def load_subpop_centroids() -> Optional[dict[str, Any]]:
    path = os.path.join(DATA_DIR, "subpop_centroids.json")
    if not os.path.exists(path):
        return None
    with open(path) as f:
        return json.load(f)


@lru_cache(maxsize=1)
def load_archaic_panel() -> Optional[dict[str, Any]]:
    path = os.path.join(DATA_DIR, "archaic_markers.json")
    if not os.path.exists(path):
        return None
    with open(path) as f:
        data = json.load(f)
    _validate_markers_no_apoe(data.get("markers") or [], "archaic_markers.json")
    return data


@lru_cache(maxsize=1)
def load_evolutionary_panel() -> Optional[dict[str, Any]]:
    path = os.path.join(DATA_DIR, "evolutionary_markers.json")
    if not os.path.exists(path):
        return None
    with open(path) as f:
        data = json.load(f)
    _validate_markers_no_apoe(data.get("markers") or [], "evolutionary_markers.json")
    return data


# ── 1. 26-Population Regional Affinity ───────────────────────────────────────

def _select_zoom_axes(centroids: list[list[float]], n_used: int) -> tuple[int, int]:
    """Pick the two 0-based PC axes (within 0..n_used-1) that maximize spread
    across the regional population centroids of a superpopulation.

    Falls back to (0, 1) when fewer than 2 centroids or PCs are available."""
    if n_used < 2 or len(centroids) < 2:
        return 0, min(1, max(0, n_used - 1))
    variances: list[tuple[float, int]] = []
    for axis in range(n_used):
        vals = [c[axis] for c in centroids]
        mean = sum(vals) / len(vals)
        var = sum((v - mean) ** 2 for v in vals) / len(vals)
        variances.append((var, axis))
    variances.sort(key=lambda kv: (-kv[0], kv[1]))
    return variances[0][1], variances[1][1]


def compute_regional_affinity(
    user_pcs_full: list[float],
    matched_superpopulation: Optional[str] = None,
    top_n: int = 6,
) -> Optional[dict[str, Any]]:
    """Compute Euclidean distances from the user's PC vector to all 26 1000G
    populations and build a within-superpopulation Regional Zoom PCA layout."""
    data = load_subpop_centroids()
    if not data or not user_pcs_full:
        return None
    pops = data.get("populations") or {}
    if not pops:
        return None

    k_panel = int(data.get("k") or len(next(iter(pops.values()))["centroid"]))
    n_used = min(len(user_pcs_full), k_panel)
    if n_used < 2:
        return None
    u_vec = [float(x) for x in user_pcs_full[:n_used]]

    ranked: list[dict[str, Any]] = []
    for code, pop in pops.items():
        c = [float(x) for x in pop["centroid"][:n_used]]
        dist = round(math.dist(u_vec, c), 2)
        ranked.append({
            "code": code,
            "name": pop["name"],
            "official_name": pop.get("official_name") or pop["name"],
            "region": pop["region"],
            "superpopulation": pop["superpopulation"],
            "n": int(pop["n"]),
            "distance": dist,
            "spread": pop.get("spread"),
            "is_matched_superpop": pop["superpopulation"] == matched_superpopulation,
        })
    ranked.sort(key=lambda r: (r["distance"], r["code"]))

    nearest = ranked[:top_n]
    zoom_sp = matched_superpopulation or (nearest[0]["superpopulation"] if nearest else None)

    regional_zoom = None
    if zoom_sp:
        sp_entries = [r for r in ranked if r["superpopulation"] == zoom_sp]
        if len(sp_entries) >= 2:
            sp_centroids = [pops[r["code"]]["centroid"][:n_used] for r in sp_entries]
            ax0, ax1 = _select_zoom_axes(sp_centroids, n_used)
            regional_zoom = {
                "superpopulation": zoom_sp,
                "axes": [ax0 + 1, ax1 + 1],
                "axis_labels": [f"PC{ax0 + 1}", f"PC{ax1 + 1}"],
                "you": [round(u_vec[ax0], 4), round(u_vec[ax1], 4)],
                "populations": [
                    {
                        "code": r["code"],
                        "name": r["name"],
                        "region": r["region"],
                        "n": r["n"],
                        "distance": r["distance"],
                        "coords": [
                            round(float(pops[r["code"]]["centroid"][ax0]), 4),
                            round(float(pops[r["code"]]["centroid"][ax1]), 4),
                        ],
                    }
                    for r in sp_entries
                ],
            }

    return {
        "available": True,
        "reference": f"1000 Genomes high-coverage ({len(pops)} populations, {int(data.get('n_samples') or 3202):,} genomes)",
        "pcs_used": n_used,
        "n_populations": len(pops),
        "matched_superpopulation": zoom_sp,
        "nearest_populations": nearest,
        "regional_zoom": regional_zoom,
        "framing_note": REGIONAL_FRAMING_NOTE,
    }


# ── Site-call resolution & allele-copy scoring ───────────────────────────────

def _diploid_alleles_from_call(
    ref: str,
    alt: str,
    genotype: str,
    expected_ref: str,
    expected_alt: str,
) -> Optional[tuple[str, str]]:
    """Resolve a user's `(ref, alt, genotype)` to its two GRCh38 forward-strand
    nucleotide alleles, or None when no-call / unalignable."""
    if not genotype:
        return None
    sep = "|" if "|" in genotype else "/"
    parts = [p.strip() for p in genotype.split(sep) if p.strip() not in _FLAG_TOKENS]
    if len(parts) != 2 or any(p in _NOCALL_TOKENS for p in parts):
        return None

    alts = [a.strip().upper() for a in (alt or "").split(",") if a.strip() and a.strip() != "."]
    alleles = [ref.upper(), *alts]
    resolved: list[str] = []
    for tok in parts:
        try:
            idx = int(tok)
        except ValueError:
            return None
        if idx < 0 or idx >= len(alleles):
            return None
        resolved.append(alleles[idx])

    exp_ref = expected_ref.upper()
    exp_alt = expected_alt.upper()
    if ref.upper() == exp_ref:
        return resolved[0], resolved[1]

    # Non-palindromic strand flip: complement safely when unambiguous.
    if (
        len(ref) == 1
        and _COMPLEMENT.get(ref.upper()) == exp_ref
        and not is_strand_ambiguous(exp_ref, exp_alt)
        and all(len(a) == 1 and a in _COMPLEMENT for a in resolved)
    ):
        return _COMPLEMENT[resolved[0]], _COMPLEMENT[resolved[1]]

    return None


def _resolve_site_calls(
    conn,
    user_id: str,
    markers: list[dict[str, Any]],
    absent_as_homref: Optional[bool] = None,
) -> dict[tuple[str, int], dict[str, Any]]:
    """Fetch depth- and quality-aware classifications for all `markers` in one
    batched `site_calls.site_calls` call, strictly scoped to `user_id`."""
    loci = list(dict.fromkeys((_chrom_norm(m["chrom"]), int(m["pos"])) for m in markers))
    if not loci:
        return {}
    source: Optional[dict[str, Any]] = None
    if absent_as_homref is False:
        source = {"kind": "array"}
    elif absent_as_homref is True:
        source = {"kind": "wgs"}
    return fetch_site_calls(conn, user_id, loci, source=source)


def _score_from_site_call(
    marker: dict[str, Any],
    target_allele: str,
    call: Optional[dict[str, Any]],
) -> tuple[Optional[int], str]:
    """Convert one `site_calls` verdict into `(copies, status)`.

    Returns:
      - `(0|1|2, "called")` only for a quality-passing `variant` or a
        depth-backed / explicit-0/0 `hom_ref` call.
      - `(None, "no_call")` for no-calls, unalignable alleles, or WGS calls
        gated by EXCLUDED / DP < 20 / GQ < 20.
      - `(None, "not_assayed")` when absent on a genotyping array.
      - `(None, "not_determined")` when WGS lacks depth/callable-block evidence
        (NEVER asserted as homozygous reference!).
    """
    if not call:
        return None, "not_determined"

    status = str(call.get("status") or "not_determined")
    target = target_allele.upper()
    exp_ref = str(marker["ref"]).upper()
    exp_alt = str(marker["alt"]).upper()

    if status == "not_assayed":
        return None, "not_assayed"
    if status == "no_call":
        return None, "no_call"
    if status in ("not_determined", "withheld"):
        return None, "not_determined"

    if status == "hom_ref":
        if call.get("ref") and call.get("genotype"):
            alleles = _diploid_alleles_from_call(
                str(call["ref"]),
                str(call.get("alt") or exp_alt),
                str(call["genotype"]),
                exp_ref,
                exp_alt,
            )
            if alleles is None:
                return None, "no_call"
            return sum(1 for a in alleles if a == target), "called"
        # Depth-backed absent site on WGS: homozygous GRCh38 reference.
        return (2 if exp_ref == target else 0), "called"

    if status == "variant":
        is_array = call.get("assay") == "array"
        if not is_array:
            q = call.get("call_quality") or {}
            depth = call.get("depth")
            if q.get("grade") == EXCLUDED or (depth is not None and depth < MIN_DEPTH):
                return None, "no_call"
        alleles = _diploid_alleles_from_call(
            str(call.get("ref") or exp_ref),
            str(call.get("alt") or exp_alt),
            str(call.get("genotype") or ""),
            exp_ref,
            exp_alt,
        )
        if alleles is None:
            return None, "no_call"
        return sum(1 for a in alleles if a == target), "called"

    return None, "not_determined"


# ── 2. Archaic Introgression Scoring ─────────────────────────────────────────

def _archaic_copy_label(copies: Optional[int], status: str) -> str:
    if status == "not_assayed":
        return "Not tested on chip"
    if status == "not_determined":
        return "Not determined — no depth on record"
    if status == "no_call" or copies is None:
        return "No call at site"
    if copies == 2:
        return "2 archaic copies"
    if copies == 1:
        return "1 archaic copy"
    return "No archaic copy"


def score_archaic_markers(
    conn,
    user_id: str,
    absent_as_homref: Optional[bool] = None,
    *,
    prefetched_calls: Optional[dict[tuple[str, int], dict[str, Any]]] = None,
) -> Optional[dict[str, Any]]:
    """Score the curated Neanderthal & Denisovan tag panel for `user_id`."""
    panel = load_archaic_panel()
    if not panel:
        return None
    markers = panel.get("markers") or []
    if not markers:
        return None

    if prefetched_calls is not None:
        calls = prefetched_calls
    else:
        calls = _resolve_site_calls(conn, user_id, markers, absent_as_homref=absent_as_homref)

    if absent_as_homref is None:
        absent_as_homref = not any(c.get("assay") == "array" for c in calls.values())

    scored: list[dict[str, Any]] = []
    tested = carried = total_copies = 0
    by_lineage: dict[str, dict[str, int]] = {}

    for m in markers:
        lineage = m["lineage"]
        lin_stats = by_lineage.setdefault(
            lineage, {"carried_loci": 0, "tested_loci": 0, "total_loci": 0, "allele_copies": 0}
        )
        lin_stats["total_loci"] += 1

        key = (_chrom_norm(m["chrom"]), int(m["pos"]))
        copies, raw_status = _score_from_site_call(m, m["archaic_allele"], calls.get(key))
        if raw_status == "called" and copies is not None:
            tested += 1
            lin_stats["tested_loci"] += 1
            total_copies += copies
            lin_stats["allele_copies"] += copies
            is_carried = copies > 0
            if is_carried:
                carried += 1
                lin_stats["carried_loci"] += 1
            status = "carried" if is_carried else "not_carried"
        else:
            is_carried = False
            status = raw_status

        scored.append({
            "rsid": m["rsid"],
            "chrom": m["chrom"],
            "pos": int(m["pos"]),
            "gene": m["gene"],
            "lineage": lineage,
            "category": m["category"],
            "title": m["title"],
            "trait_story": m["trait_story"],
            "archaic_allele": m["archaic_allele"],
            "copies": copies,
            "carried": is_carried,
            "status": status,
            "copy_label": _archaic_copy_label(copies, status),
            "reference_freq": m.get("reference_freq") or {},
            "citation": m.get("citation"),
            "pmid": m.get("pmid"),
        })

    # Present carried loci first (2 copies then 1 copy), then not carried, then undetermined/untested.
    status_rank = {"carried": 0, "not_carried": 1, "not_determined": 2, "no_call": 3, "not_assayed": 4}
    scored.sort(key=lambda x: (status_rank.get(x["status"], 9), -(x["copies"] or 0), x["lineage"], x["gene"]))

    return {
        "available": True,
        "total_panel_loci": len(markers),
        "total_tested_loci": tested,
        "carried_loci": carried,
        "archaic_allele_copies": total_copies,
        "max_possible_copies": tested * 2,
        "by_lineage": by_lineage,
        "absent_as_homref": bool(absent_as_homref),
        "framing_note": panel.get("framing_note"),
        "markers": scored,
    }


# ── 3. Evolutionary Adaptation Scoring ───────────────────────────────────────

def _evo_copy_label(copies: Optional[int], status: str, rsid: str) -> str:
    if status == "not_assayed":
        return "Not tested on chip"
    if status == "not_determined":
        return "Not determined — no depth on record"
    if status == "no_call" or copies is None:
        return "No call at site"
    # TAS2R38 rs713598: G (Pro49 taster) is ancestral; C (Ala49 non-taster) is derived
    if rsid == "rs713598":
        if copies == 2:
            return "2 derived copies (non-taster)"
        if copies == 1:
            return "1 derived · 1 ancestral copy"
        return "Ancestral form (2 taster copies)"
    if copies == 2:
        return "2 derived copies"
    if copies == 1:
        return "1 derived copy"
    return "Ancestral form"


def score_evolutionary_adaptations(
    conn,
    user_id: str,
    absent_as_homref: Optional[bool] = None,
    *,
    prefetched_calls: Optional[dict[tuple[str, int], dict[str, Any]]] = None,
) -> Optional[dict[str, Any]]:
    """Score the classic human evolutionary adaptation loci for `user_id`."""
    panel = load_evolutionary_panel()
    if not panel:
        return None
    markers = panel.get("markers") or []
    if not markers:
        return None

    if prefetched_calls is not None:
        calls = prefetched_calls
    else:
        calls = _resolve_site_calls(conn, user_id, markers, absent_as_homref=absent_as_homref)

    if absent_as_homref is None:
        absent_as_homref = not any(c.get("assay") == "array" for c in calls.values())

    scored: list[dict[str, Any]] = []
    tested = derived_carried = 0

    for m in markers:
        key = (_chrom_norm(m["chrom"]), int(m["pos"]))
        copies, raw_status = _score_from_site_call(m, m["derived_allele"], calls.get(key))
        interps = m.get("genotype_interpretations") or {}
        if raw_status == "called" and copies is not None:
            tested += 1
            if copies > 0:
                derived_carried += 1
            status = "derived" if copies > 0 else "ancestral"
            interpretation = interps.get(str(copies))
        else:
            status = raw_status
            if raw_status == "not_assayed":
                interpretation = "Not assayed on this genotyping chip."
            elif raw_status == "not_determined":
                interpretation = "Not determined — no read depth or reference block on record at this site."
            else:
                interpretation = "No usable call at this site."

        scored.append({
            "rsid": m["rsid"],
            "chrom": m["chrom"],
            "pos": int(m["pos"]),
            "gene": m["gene"],
            "title": m["title"],
            "era": m["era"],
            "era_kya": m.get("era_kya"),
            "region": m.get("region"),
            "story": m["story"],
            "derived_allele": m["derived_allele"],
            "copies": copies,
            "status": status,
            "copy_label": _evo_copy_label(copies, status, m["rsid"]),
            "interpretation": interpretation,
            "reference_freq": m.get("reference_freq") or {},
            "citation": m.get("citation"),
            "pmid": m.get("pmid"),
        })

    # Order from deepest time (~150 kya balancing selection / ~42 kya Africa) to most recent (~3 kya).
    scored.sort(key=lambda x: (-(x.get("era_kya") or 0), x["gene"]))

    return {
        "available": True,
        "total_panel_loci": len(markers),
        "total_tested_loci": tested,
        "derived_loci_carried": derived_carried,
        "absent_as_homref": bool(absent_as_homref),
        "framing_note": (
            "Classic evolutionary adaptations that rose to high frequency across "
            "different regions over the last 3,000 to 100,000+ years."
        ),
        "markers": scored,
    }


def compute_deep_ancestry(
    conn,
    user_id: str,
    user_pcs_full: list[float],
    matched_superpopulation: Optional[str] = None,
    absent_as_homref: Optional[bool] = None,
) -> dict[str, Any]:
    """Compute all three rich-ancestry layers in one batched `site_calls` lookup."""
    archaic_panel = load_archaic_panel()
    evo_panel = load_evolutionary_panel()
    all_markers = [
        *((archaic_panel or {}).get("markers") or []),
        *((evo_panel or {}).get("markers") or []),
    ]
    prefetched_calls = (
        _resolve_site_calls(conn, user_id, all_markers, absent_as_homref=absent_as_homref)
        if all_markers else {}
    )

    return {
        "regional_affinity": compute_regional_affinity(user_pcs_full, matched_superpopulation),
        "archaic_markers": score_archaic_markers(
            conn, user_id, absent_as_homref, prefetched_calls=prefetched_calls
        ),
        "evolutionary_adaptations": score_evolutionary_adaptations(
            conn, user_id, absent_as_homref, prefetched_calls=prefetched_calls
        ),
    }
