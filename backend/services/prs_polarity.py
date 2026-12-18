"""Canonical PGS Catalog polarity normalization and trait/EFO overrides (HUD-519).

PGS Catalog scoring files do not guarantee that a higher polygenic score
always aligns with the direction implied by the catalog's primary EFO label:

1. **Trait / EFO remappings (`TRAIT_OVERRIDES`)**: Scores whose calibrated
   weights and z/percentiles are valid as-is, but whose primary `trait_efo[0]`
   in PGS Catalog names either the opposite phenotype (e.g. `PGS002768`,
   reported as Osteoporosis with "high PRS indicating low BMD", filed under
   `EFO_0009270` "heel bone mineral density" ahead of `MONDO_0005298`
   "osteoporosis"; `PGS000318`/`PGS000319` composite log(HR) all-cause
   mortality filed under "age at death") or a broken/misleading bucket
   (`PGS000139` filed under "recurrent"; `PGS000991` "Never eat sugar" filed
   under "sugar consumption measurement").

2. **Sign inversions (`INVERTED_POLARITY_SCORES`)**: Scores whose published
   variant weights are mathematically negated relative to their own trait label
   and sibling PGS Catalog models (verified via variant weight-sign cosine
   similarity and PGS Catalog evaluation metrics / UK Biobank reverse ordinal
   coding). Normalizing these (`z -> -z`, `raw_score -> -raw_score`,
   `percentile -> 100 - percentile`, and flipping `percentiles_by_population`)
   upholds the platform-wide invariant:

       Higher percentile / positive z ALWAYS means MORE of `trait`
       (higher disease risk for disease traits; higher measurement for
       quantitative traits).

All normalization helpers are strictly idempotent via `polarity_flipped`.
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional

_SOURCE_TAG = re.compile(r"(\s*\[[^\]]*\]|(?<=\.)\s*\(\s*[A-Z]{2,}[A-Z0-9 ,:_-]*\))\s*$")

# ---------------------------------------------------------------------------
# 1. Trait / EFO / panel overrides (no sign flip; fix misassigned trait label)
# ---------------------------------------------------------------------------

TRAIT_OVERRIDES: dict[str, dict[str, str]] = {
    "PGS002768": {
        "trait_name": "osteoporosis",
        "trait_efo": "MONDO_0005298",
        "panel": "clinical",
        "reason": (
            "Mars et al. 2022 (PGP000364) reports trait_reported='Osteoporosis' and "
            "trait_additional='PGS for bone mineral density (BMD), with high PRS "
            "indicating low BMD' (OR=1.31 for osteoporosis; variant weight cos_sim=-0.909 "
            "vs PGS002174). PGS Catalog lists EFO_0009270 before MONDO_0005298."
        ),
    },
    "PGS000318": {
        "trait_name": "all-cause mortality (female)",
        "trait_efo": "EFO_0005056",
        "panel": "screening",
        "reason": (
            "Meisner et al. 2020 cPRS_F is a composite log(HR) all-cause mortality "
            "score (HR=1.10; years of life lost beta=+0.97). Higher scores mean "
            "higher mortality hazard (earlier death), opposite of 'age at death'."
        ),
    },
    "PGS000319": {
        "trait_name": "all-cause mortality (male)",
        "trait_efo": "EFO_0005056",
        "panel": "screening",
        "reason": (
            "Meisner et al. 2020 cPRS_M is a composite log(HR) all-cause mortality "
            "score (HR=1.15; years of life lost beta=+1.36). Higher scores mean "
            "higher mortality hazard (earlier death), opposite of 'age at death'."
        ),
    },
    "PGS000139": {
        "trait_name": "major depressive disorder",
        "trait_efo": "MONDO_0002009",
        "panel": "screening",
        "reason": (
            "Cai et al. 2020 MDDRecur reports 'Lifetime Major Depressive Disorder "
            "(with recurrence)'; PGS Catalog lists EFO_0010246 ('recurrent') ahead "
            "of MONDO_0002009."
        ),
    },
    "PGS000991": {
        "trait_name": "sugar avoidance (never eat sugar)",
        "trait_efo": "EFO_0010158",
        "panel": "fun",
        "reason": (
            "Tanigawa et al. 2022 GBE_BIN_FC4006144 (UKB Field 6144) reports "
            "'Never eat sugar', opposite of 'sugar consumption measurement'."
        ),
    },
    "PGS001993": {
        "trait_name": "sunscreen / UV protection use",
        "trait_efo": "EFO_0010729",
        "panel": "fun",
        "reason": (
            "Prive et al. 2022 portability-PLR_more_sunscreen reports 'Use of "
            "sun/uv protection', not higher sun exposure."
        ),
    },
    "PGS002210": {
        "trait_name": "sunscreen / UV protection use",
        "trait_efo": "EFO_0010729",
        "panel": "fun",
        "reason": (
            "Prive et al. 2022 portability-ldpred2_more_sunscreen reports 'Use of "
            "sun/uv protection', not higher sun exposure."
        ),
    },
    "PGS002215": {
        "trait_name": "never had sexual intercourse",
        "trait_efo": "EFO_0009749",
        "panel": "fun",
        "reason": (
            "Prive et al. 2022 portability-ldpred2_no_sex is a binary never-had-sex "
            "indicator colliding under EFO_0009749 with PGS002156 (_log_age_first_sex)."
        ),
    },
}


# ---------------------------------------------------------------------------
# 2. Mathematical weight-sign inversions (negate z/raw, flip percentile 100-p)
# ---------------------------------------------------------------------------

INVERTED_POLARITY_SCORES: dict[str, str] = {
    "PGS000883": (
        "Yu et al. 2021 eGFR_LDpredPRS published weights are sign-inverted "
        "(1,131/1,132 opposite variant signs, cos_sim=-0.950 vs sibling PGS000884; "
        "cos_sim=-0.324 vs PGS004031; HR=1.32 for incident CKD). Normalized so "
        "higher percentile means higher baseline eGFR."
    ),
    "PGS001801": (
        "Moll et al. 2020 PRS_Ratio published weights are sign-inverted under "
        "'FEV/FVC ratio' (2,462/2,648 opposite variant signs, cos_sim=-0.479 vs "
        "PGS002692; OR=1.81 for COPD). Normalized so higher percentile means "
        "higher FEV1/FVC ratio."
    ),
    "PGS001937": (
        "Prive et al. 2022 portability-PLR_less_tanned inherits UKB Field 1727 "
        "reverse coding (1=very tanned, 4=never tan). Normalized so higher "
        "percentile means tans more easily (matching PGS002716)."
    ),
    "PGS002155": (
        "Prive et al. 2022 portability-ldpred2_less_tanned inherits UKB Field 1727 "
        "reverse coding (1=very tanned, 4=never tan). Normalized so higher "
        "percentile means tans more easily (matching PGS002716)."
    ),
    "PGS001935": (
        "Prive et al. 2022 portability-PLR_less_happy_with_health inherits UKB "
        "Field 20459 reverse coding (1=extremely happy, 6=extremely unhappy). "
        "Normalized so higher percentile means higher health satisfaction."
    ),
    "PGS002153": (
        "Prive et al. 2022 portability-ldpred2_less_happy_with_health inherits UKB "
        "Field 20459 reverse coding (1=extremely happy, 6=extremely unhappy). "
        "Normalized so higher percentile means higher health satisfaction."
    ),
    "PGS001936": (
        "Prive et al. 2022 portability-PLR_less_happy inherits UKB Field 4526/20458 "
        "reverse coding (1=extremely happy, 6=extremely unhappy). Normalized so "
        "higher percentile means higher general happiness / wellbeing."
    ),
    "PGS002154": (
        "Prive et al. 2022 portability-ldpred2_less_happy inherits UKB Field "
        "4526/20458 reverse coding (1=extremely happy, 6=extremely unhappy). "
        "Normalized so higher percentile means higher general happiness / wellbeing."
    ),
    "PGS002000": (
        "Prive et al. 2022 portability-PLR_poorer_health inherits UKB Field "
        "2178 reverse coding (1=excellent, 4=poor). Normalized so higher "
        "percentile means better self-rated overall health."
    ),
    "PGS002218": (
        "Prive et al. 2022 portability-ldpred2_poorer_health inherits UKB Field "
        "2178 reverse coding (1=excellent, 4=poor). Normalized so higher "
        "percentile means better self-rated overall health."
    ),
    "PGS001992": (
        "Prive et al. 2022 portability-PLR_more_evening inherits UKB Field 1180 "
        "(1=morning, 4=evening), opposite of PGS002684 (other_MORNINGPERSON). "
        "Normalized so higher percentile means morning chronotype across all models."
    ),
    "PGS002209": (
        "Prive et al. 2022 portability-ldpred2_more_evening inherits UKB Field 1180 "
        "(1=morning, 4=evening), opposite of PGS002684 (other_MORNINGPERSON). "
        "Normalized so higher percentile means morning chronotype across all models."
    ),
}

# Superpopulation keys stored inside `percentiles_by_population` JSON objects.
_POP_KEYS = frozenset({"EUR", "AFR", "AMR", "EAS", "SAS", "CSA", "MID", "OCE", "NAT", "OTH"})


def is_inverted(pgs_id: Optional[str]) -> bool:
    return bool(pgs_id and str(pgs_id) in INVERTED_POLARITY_SCORES)


def trait_override(pgs_id: Optional[str]) -> Optional[dict[str, str]]:
    if not pgs_id:
        return None
    return TRAIT_OVERRIDES.get(str(pgs_id))


def polarity_note(pgs_id: Optional[str]) -> Optional[str]:
    if not pgs_id:
        return None
    pid = str(pgs_id)
    if pid in INVERTED_POLARITY_SCORES:
        return INVERTED_POLARITY_SCORES[pid]
    ov = TRAIT_OVERRIDES.get(pid)
    return ov["reason"] if ov else None


def _clamp_pct(val: float) -> float:
    return max(0.0, min(100.0, round(100.0 - float(val), 6)))


def flip_percentiles_by_population(pbp: Any) -> Any:
    """Negate z_* entries and flip population percentile entries (100 - p).

    Accepts either a dict or a JSON-encoded string and returns the same type.
    """
    if pbp is None:
        return None
    was_str = isinstance(pbp, str)
    obj = pbp
    if was_str:
        try:
            obj = json.loads(pbp)
        except Exception:
            return pbp
    if not isinstance(obj, dict):
        return pbp
    out: dict[str, Any] = {}
    for k, v in obj.items():
        if v is None or not isinstance(v, (int, float)) or isinstance(v, bool):
            out[k] = v
        elif str(k).startswith("z_"):
            out[k] = -float(v)
        elif str(k).upper() in _POP_KEYS:
            out[k] = _clamp_pct(float(v))
        else:
            out[k] = v
    return json.dumps(out) if was_str else out


def apply_catalog_override(row: dict[str, Any], traits_by_id: Optional[dict[str, dict]] = None) -> dict[str, Any]:
    """Apply canonical trait/EFO/panel overrides to a parsed `pgs_catalog_scores` row."""
    pid = row.get("pgs_id")
    ov = trait_override(pid)
    if not ov:
        return row
    out = dict(row)
    old_efo = out.get("trait_efo")
    new_efo = ov.get("trait_efo") or old_efo
    out["trait_name"] = ov["trait_name"]
    out["trait_efo"] = new_efo
    if ov.get("panel"):
        out["panel"] = ov["panel"]
    if new_efo and new_efo != old_efo:
        efo_all = list(out.get("trait_efo_all") or [])
        if new_efo not in efo_all:
            efo_all.insert(0, new_efo)
        else:
            efo_all = [new_efo] + [e for e in efo_all if e != new_efo]
        out["trait_efo_all"] = efo_all
        if traits_by_id and new_efo in traits_by_id:
            desc = (traits_by_id[new_efo] or {}).get("description")
            if desc:
                cleaned = desc
                while _SOURCE_TAG.search(cleaned):
                    cleaned = _SOURCE_TAG.sub("", cleaned)
                cleaned = re.sub(r"\s+", " ", cleaned).strip()
                if cleaned:
                    out["trait_description"] = cleaned
    return out


def _pbp_has_numeric(pbp: Any) -> bool:
    if pbp is None:
        return False
    obj = pbp
    if isinstance(pbp, str):
        try:
            obj = json.loads(pbp)
        except Exception:
            return False
    if not isinstance(obj, dict):
        return False
    for k, v in obj.items():
        if v is None or isinstance(v, bool) or not isinstance(v, (int, float)):
            continue
        if str(k).startswith("z_") or str(k).upper() in _POP_KEYS:
            return True
    return False


def normalize_score_row(row: dict[str, Any]) -> dict[str, Any]:
    """Apply trait/EFO overrides and idempotent sign normalization to a `prs_scores` row.

    - Respects APOE-withheld rows (`status == 'withheld'`): never populates or
      mutates numeric fields or nulled identity fields (e.g. `trait_efo`) on
      withheld rows.
    - Never double-flips: only negates/flips numeric values when `pgs_id` is in
      `INVERTED_POLARITY_SCORES` and `polarity_flipped` is falsy.
    """
    out = dict(row)
    pid = out.get("pgs_id")
    is_withheld = out.get("status") == "withheld"

    ov = trait_override(pid)
    if ov:
        out["trait"] = ov["trait_name"]
        if not is_withheld and ov.get("trait_efo"):
            out["trait_efo"] = ov["trait_efo"]
        if ov.get("panel"):
            out["panel"] = ov["panel"]
            out["category"] = ov["panel"]

    already_flipped = bool(out.get("polarity_flipped"))
    if is_withheld:
        out["polarity_flipped"] = already_flipped
        return out

    has_numeric = (
        any(out.get(k) is not None for k in ("raw_score", "raw", "z", "percentile"))
        or _pbp_has_numeric(out.get("percentiles_by_population"))
    )
    if is_inverted(pid) and not already_flipped and has_numeric:
        if out.get("raw_score") is not None:
            out["raw_score"] = -float(out["raw_score"])
        if out.get("raw") is not None:
            out["raw"] = -float(out["raw"])
        if out.get("z") is not None:
            out["z"] = -float(out["z"])
        if out.get("percentile") is not None:
            out["percentile"] = _clamp_pct(float(out["percentile"]))
        if out.get("percentiles_by_population") is not None:
            out["percentiles_by_population"] = flip_percentiles_by_population(
                out["percentiles_by_population"]
            )
        out["polarity_flipped"] = True
    else:
        out["polarity_flipped"] = already_flipped

    return out
