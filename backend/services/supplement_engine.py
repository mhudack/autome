"""
Supplement recommendation engine.

Three-phase algorithm:
1. Biomarker triggers — match flagged blood test results to supplement mappings
2. Genetic triggers — check user's variants against gene-supplement associations
3. Merge & enrich — deduplicate, boost priority, check contraindications, attach products
"""

import json
import logging
from datetime import datetime, timedelta
from typing import Optional

from ..database import get_db_context
from .alleles import SiteCall, carries, fit_allele, frame_order, letter_alleles, merge_site, site_alleles

logger = logging.getLogger(__name__)

# ============================================================================
# GENE-SUPPLEMENT MAPPING (hardcoded knowledge base)
# ============================================================================
# `risk_allele` is the allele the rule is about, as a base; the engine
# counts the copies carried with the strand resolved against the person's
# own ref/alt (backend/services/alleles.py), so a letter given on the gene
# strand (MTHFR's T) still binds. A rule fires at `min_copies` (default 1).
# `risk_is_reference` marks the one entry whose risk allele is the GRCh38
# reference base: a person with no row at that site carries two copies.
# `forward` declares the letter is on the VCF's strand, for an A/T or C/G
# site where the letter alone cannot say.

GENE_SUPPLEMENT_MAP = {
    # MTHFR — methylation variants
    "rs1801133": {
        "gene": "MTHFR",
        "ingredient_key": "methylfolate",
        "ingredient_name": "L-Methylfolate (5-MTHF)",
        "category": "Vitamins & Minerals",
        "reasoning": "MTHFR C677T variant reduces folate metabolism. Methylfolate bypasses this enzymatic step.",
        "suggested_dose": "400-800 mcg daily",
        "suggested_form": "L-Methylfolate (avoid folic acid)",
        "risk_allele": "T",
    },
    "rs1801131": {
        "gene": "MTHFR",
        "ingredient_key": "methylfolate",
        "ingredient_name": "L-Methylfolate (5-MTHF)",
        "category": "Vitamins & Minerals",
        "reasoning": "MTHFR A1298C variant impairs folate metabolism. Methylfolate is the preferred form.",
        "suggested_dose": "400-800 mcg daily",
        "suggested_form": "L-Methylfolate (avoid folic acid)",
        "risk_allele": "G",
    },

    # VDR — vitamin D receptor variants
    "rs2228570": {
        "gene": "VDR",
        "ingredient_key": "vitamin_d3",
        "ingredient_name": "Vitamin D3 (Cholecalciferol)",
        "category": "Vitamins & Minerals",
        "reasoning": "VDR FokI variant may reduce vitamin D receptor efficiency, suggesting higher D3 supplementation.",
        "suggested_dose": "2000-5000 IU daily",
        "suggested_form": "Cholecalciferol (D3) with K2",
        "risk_allele": "A",
    },
    "rs1544410": {
        "gene": "VDR",
        "ingredient_key": "vitamin_d3",
        "ingredient_name": "Vitamin D3 (Cholecalciferol)",
        "category": "Vitamins & Minerals",
        "reasoning": "VDR BsmI variant associated with reduced vitamin D activity. Higher doses may be beneficial.",
        "suggested_dose": "2000-5000 IU daily",
        "suggested_form": "Cholecalciferol (D3) with K2",
        "risk_allele": "A",
    },

    # FADS1/FADS2 — fatty acid desaturase
    "rs174547": {
        "gene": "FADS1",
        "ingredient_key": "omega_3",
        "ingredient_name": "Omega-3 Fatty Acids (EPA/DHA)",
        "category": "Lipids",
        "reasoning": "FADS1 variant affects conversion of ALA to EPA/DHA. Direct supplementation with preformed EPA/DHA recommended.",
        "suggested_dose": "1000-2000 mg EPA+DHA daily",
        "suggested_form": "Fish oil or algae oil",
        "risk_allele": "C",
    },

    # COMT — catechol-O-methyltransferase
    "rs4680": {
        "gene": "COMT",
        "ingredient_key": "magnesium",
        "ingredient_name": "Magnesium",
        "category": "Vitamins & Minerals",
        "reasoning": "COMT Val158Met variant affects catecholamine metabolism. Magnesium supports COMT function and stress resilience.",
        "suggested_dose": "200-400 mg daily",
        "suggested_form": "Magnesium glycinate",
        "risk_allele": "A",
    },

    # FUT2 — fucosyltransferase 2 (secretor status)
    "rs601338": {
        "gene": "FUT2",
        "ingredient_key": "methylcobalamin",
        "ingredient_name": "Methylcobalamin (B12)",
        "category": "Vitamins & Minerals",
        "reasoning": "FUT2 non-secretor status (AA genotype) associated with lower B12 absorption from food. Supplementation may be needed.",
        "suggested_dose": "1000-2000 mcg daily",
        "suggested_form": "Methylcobalamin (sublingual)",
        "risk_allele": "A",
        # Non-secretor status is recessive: the text says AA, so the rule
        # requires both copies. One copy used to fire it.
        "min_copies": 2,
    },

    # BCMO1 — beta-carotene monooxygenase
    "rs7501331": {
        "gene": "BCMO1",
        "ingredient_key": "vitamin_a",
        "ingredient_name": "Preformed Vitamin A (Retinol)",
        "category": "Vitamins & Minerals",
        "reasoning": "BCMO1 variant reduces conversion of beta-carotene to retinol. Preformed vitamin A may be needed.",
        "suggested_dose": "2500-5000 IU daily",
        "suggested_form": "Retinyl palmitate or retinol (not beta-carotene alone)",
        "risk_allele": "T",
    },

    # SLC30A8 — zinc transporter
    "rs13266634": {
        "gene": "SLC30A8",
        "ingredient_key": "zinc",
        "ingredient_name": "Zinc",
        "category": "Vitamins & Minerals",
        "reasoning": "SLC30A8 variant affects zinc transport in pancreatic beta cells. Adequate zinc supports insulin secretion.",
        "suggested_dose": "15-30 mg daily",
        "suggested_form": "Zinc picolinate",
        # R325W: the C (Arg) allele is the risk allele and is the GRCh38
        # reference base, so "any alt call" was the inverse of the rule.
        "risk_allele": "C",
        "risk_is_reference": True,
    },

    # GC — vitamin D binding protein
    "rs2282679": {
        "gene": "GC",
        "ingredient_key": "vitamin_d3",
        "ingredient_name": "Vitamin D3 (Cholecalciferol)",
        "category": "Vitamins & Minerals",
        "reasoning": "GC (vitamin D binding protein) variant may reduce circulating 25(OH)D levels. Higher supplementation doses may be needed.",
        "suggested_dose": "2000-5000 IU daily",
        "suggested_form": "Cholecalciferol (D3) with K2",
        "risk_allele": "G",
    },
}

# ============================================================================
# GENETIC CONDITIONS THAT EXCLUDE SUPPLEMENTS
# ============================================================================
# Maps genetic conditions to supplements that should NOT be recommended
# because the underlying condition makes them unnecessary or inappropriate.

# Each marker names its risk allele; `requires` lists the genotypes that
# constitute the condition as {rsid: minimum copies}, any one of which is
# enough. The old table matched letter pairs like "AG" against the stored
# `0/1` strings and could never fire (audit H9). A marker may instead give
# `risk_genotypes`, exact genotype strings for a repeat allele the VCF
# writes as text; a match counts as two copies.
GENETIC_CONDITION_EXCLUSIONS = {
    # Gilbert Syndrome - elevated bilirubin is benign, not liver disease
    # Milk thistle and other liver support supplements are unnecessary
    "gilbert_syndrome": {
        "condition_name": "Gilbert Syndrome",
        "severity": "info",
        "badge_label": "Note · Gilbert Syndrome",
        "description": "Benign condition causing mildly elevated bilirubin. Does not indicate liver disease or need for liver support.",
        "excluded_supplements": ["milk_thistle", "liver_support", "tudca", "nac"],
        "exclude_reason": "Gilbert syndrome (UGT1A1 variant) causes benign mildly elevated bilirubin, not liver disease. This is not a safety warning — it just means liver-support supplements aren't needed solely to lower bilirubin (taking NAC or similar supplements for other reasons is unrelated).",
        "genetic_markers": [
            {"rsid": "rs3064744", "label": "UGT1A1*28 (TA)7",
             "risk_genotypes": ["TA7/TA7", "(TA)7/(TA)7", "7/7"]},
            {"rsid": "rs887829", "label": "UGT1A1 rs887829 T", "risk_allele": "T"},
        ],
        # Recessive: homozygous for the promoter repeat, or for its proxy.
        "requires": [{"rs3064744": 2}, {"rs887829": 2}],
        "biomarker_patterns": {
            "bilirubin_indirect": {"flag": "H", "explanation": "Elevated indirect bilirubin is expected with Gilbert syndrome"},
            "bilirubin_total": {"flag": "H", "explanation": "Mildly elevated total bilirubin is characteristic of Gilbert syndrome"},
        },
    },
    # Hemochromatosis - iron overload, should NOT supplement iron
    "hemochromatosis": {
        "condition_name": "Hemochromatosis",
        "severity": "alert",
        "badge_label": "Caution · Hemochromatosis",
        "description": "Iron overload condition. Iron supplements are contraindicated.",
        "excluded_supplements": ["iron", "iron_complex", "multivitamin_with_iron"],
        "exclude_reason": "Your HFE genotype increases the risk of hereditary iron overload (hemochromatosis). Avoid supplemental iron unless specifically prescribed and monitored by your clinician, as extra iron can worsen iron overload.",
        "genetic_markers": [
            {"rsid": "rs1800562", "label": "HFE C282Y", "risk_allele": "A"},
            # A C/G site: the letter alone fits both strands, so the entry
            # says it is the forward-strand G (HFE is on the plus strand).
            {"rsid": "rs1799945", "label": "HFE H63D", "risk_allele": "G", "forward": True},
        ],
        # C282Y homozygous, or C282Y/H63D compound heterozygous. One C282Y
        # copy, or H63D alone, is not the condition.
        "requires": [{"rs1800562": 2}, {"rs1800562": 1, "rs1799945": 1}],
        "biomarker_patterns": {},
    },
}


_COMPLEMENT = {"A": "T", "T": "A", "C": "G", "G": "C"}


def risk_allele_copies(genotype: Optional[str], ref: Optional[str], alt: Optional[str],
                       risk_allele: str, forward: bool = False,
                       merged: bool = False) -> tuple[Optional[int], str]:
    """Copies of `risk_allele` in a `0/1`-style call, with the strand
    resolved against the site's ref/alt.

    Returns (copies, strand). copies is None when the call cannot be read
    (no-call), when the allele fits neither strand, or when the site is
    A/T or C/G and the letter alone cannot say which allele is meant —
    unless the entry declares `forward`, that its letter is written on the
    VCF's strand, which is how a C/G site like HFE H63D is counted.
    `merged`: the call was rebuilt from a split site (HUD-323), where the
    strand fit is stricter (`alleles.fit_allele`)."""
    if not alt or alt.strip() in (".", ""):
        # A reference call with no ALT on record (a genotyping chip's `0/0`):
        # the person carries only the reference base. A risk allele that is
        # the reference is carried twice; one that is neither the reference
        # nor its complement cannot be, whichever strand it is written on; a
        # risk allele that complements the reference is a strand guess.
        letters = letter_alleles(genotype, ref, "")
        if letters is None:
            return None, "nocall"
        a, r = risk_allele.upper(), (ref or "").upper()
        if a == r:
            return carries(letters, (a,)), "forward"
        if forward or (len(a) == 1 and len(r) == 1 and _COMPLEMENT.get(a) != r):
            return 0, "reference_call"
        return None, "ambiguous"
    letters = letter_alleles(genotype, ref, alt)
    if letters is None:
        return None, "nocall"
    if forward:
        a = risk_allele.upper()
        if a in site_alleles(ref or "", alt or ""):
            return carries(letters, (a,)), "forward"
        return None, "none"
    fit = fit_allele(risk_allele, ref or "", alt or "", merged=merged)
    if fit.strand == "ambiguous" or not fit.usable:
        return None, fit.strand
    return carries(letters, fit.alleles), fit.strand


def marker_copies(marker: dict, call: Optional[tuple], genome_present: bool,
                  confirmed_ref: bool = False) -> Optional[int]:
    """Copies of a condition marker's risk allele from the person's call
    (genotype, ref, alt), or None when it cannot be determined.

    No row at the site is homozygous reference only when the reads say
    the site was covered (`confirmed_ref`, from user_locus_depth via
    backend/services/site_calls.py). The call set is variants-only, so an
    absent row is otherwise "no variant called *or* no coverage", and the
    marker is not determined. A confirmed reference reads as 0 copies of
    an alternate risk allele, 2 of a reference one (`risk_is_reference`)."""
    if call is None:
        if not genome_present or not confirmed_ref:
            return None
        return 2 if marker.get("risk_is_reference") else 0
    genotype, ref, alt = call
    if marker.get("risk_genotypes"):
        text = (genotype or "").upper().replace(" ", "").replace("|", "/")
        return 2 if any(text == g.upper().replace(" ", "").replace("|", "/") for g in marker["risk_genotypes"]) else 0
    copies, _ = risk_allele_copies(genotype, ref, alt, marker["risk_allele"], marker.get("forward", False),
                                   merged=getattr(call, "merged", False))
    return copies


def evaluate_condition(condition_key: str, condition_info: dict, calls: dict,
                       genome_present: bool, confirmed_ref: Optional[set] = None) -> Optional[dict]:
    """Whether the person has the condition, from `calls` ({rsid: (genotype,
    ref, alt) or None}) and `confirmed_ref` (rsids with no row whose site
    the reads confirm as reference). Pure, so the zygosity rules are testable."""
    markers = {m["rsid"]: m for m in condition_info.get("genetic_markers", [])}
    confirmed_ref = confirmed_ref or set()
    copies = {rsid: marker_copies(m, calls.get(rsid), genome_present, rsid in confirmed_ref)
              for rsid, m in markers.items()}
    for requirement in condition_info.get("requires", []):
        if all((copies.get(rsid) or 0) >= need for rsid, need in requirement.items()):
            matched = sorted(requirement)
            return {
                "condition_key": condition_key,
                "condition_name": condition_info["condition_name"],
                "rsid": ", ".join(matched),
                "genotype": ", ".join(
                    f"{markers[r].get('label') or r}: {copies[r]} "
                    f"{'copy' if copies[r] == 1 else 'copies'}" for r in matched),
                "markers": [{"rsid": r, "label": markers[r].get("label"),
                             "copies": copies[r],
                             "call": (calls.get(r) or (None,))[0]} for r in matched],
                "excluded_supplements": condition_info["excluded_supplements"],
                "exclude_reason": condition_info["exclude_reason"],
                "severity": condition_info.get("severity", "alert"),
                "badge_label": condition_info.get("badge_label"),
            }
    return None


def _confirmed_reference(conn, user_id: str, absent_rsids: list[str]) -> set:
    """The rsIDs among `absent_rsids` whose site the reads confirm as
    homozygous reference (depth on record and >= MIN_DEPTH). Positions
    for an rsID with no variant row come from ClinVar's table; an rsID
    with no known position cannot be confirmed."""
    if not absent_rsids:
        return set()
    from .site_calls import site_calls
    placeholders = ",".join(["?" for _ in absent_rsids])
    pos_by_rsid: dict = {}
    for r in conn.execute(f"""
        SELECT DISTINCT rsid, chrom, pos FROM clinvar_annotations
        WHERE rsid IN ({placeholders}) AND chrom IS NOT NULL AND pos IS NOT NULL
    """, [r.lower() for r in absent_rsids]).fetchall():
        pos_by_rsid.setdefault(r["rsid"], (r["chrom"], int(r["pos"])))
    if not pos_by_rsid:
        return set()
    calls = site_calls(conn, user_id, list(pos_by_rsid.values()))
    out = set()
    for rsid, (chrom, pos) in pos_by_rsid.items():
        key = (chrom if chrom.startswith("chr") else f"chr{chrom}", pos)
        if calls.get(key, {}).get("status") == "hom_ref":
            out.add(rsid)
    return out


def _fetch_calls(conn, user_id: str, rsids: list[str]) -> dict:
    """{rsid: (genotype, ref, alt)} for the person's call at `rsids`.

    A multi-allelic site stored one row per ALT (HUD-323) is read as one
    call from every row at the position, in the frame of the best of the
    rows naming the rsID (`alleles.frame_order`); read from one row alone,
    the other ALT's `0` is a reference allele the person does not carry.
    A split site that cannot be read as one call is a no-call (`./.`).
    A call rebuilt from several rows is an `alleles.SiteCall` with
    `merged` set. An rsID at more than one position (a liftover duplicate)
    is read at the position of its lowest-id row, never mixed across them.
    Elsewhere the lowest id at a site wins, so a rerun sees the same row."""
    if not rsids:
        return {}
    placeholders = ",".join(["?" for _ in rsids])
    rows = conn.execute(f"""
        SELECT v.rsid, v.id AS own_id, v.chrom, v.pos, w.id, w.ref, w.alt, w.genotype
        FROM variants v
        JOIN variants w ON w.user_id = v.user_id AND w.chrom = v.chrom AND w.pos = v.pos
        WHERE v.user_id = ? AND v.rsid IN ({placeholders})
        ORDER BY v.rsid, v.id, w.id
    """, [user_id] + [r.lower() for r in rsids]).fetchall()
    # (rsid, chrom, pos) -> {row id: row}, and the ids there that name the rsID.
    by_site: dict[tuple, dict[int, dict]] = {}
    own: dict[tuple, set] = {}
    for r in rows:
        key = (r["rsid"], r["chrom"], r["pos"])
        by_site.setdefault(key, {})[r["id"]] = dict(r)
        own.setdefault(key, set()).add(r["own_id"])
    best: dict[str, tuple] = {}
    for key in by_site:
        if key[0] not in best or min(own[key]) < min(own[best[key[0]]]):
            best[key[0]] = key
    calls: dict = {}
    for rsid, key in best.items():
        site = by_site[key]
        site_rows = [site[i] for i in sorted(site)]
        tuples = [(x["ref"], x["alt"], x["genotype"]) for x in site_rows]
        if len(tuples) == 1:
            calls[rsid] = (tuples[0][2], tuples[0][0], tuples[0][1])
            continue
        frame = next(i for i in frame_order(tuples) if site_rows[i]["id"] in own[key])
        merged = merge_site(tuples, frame)
        calls[rsid] = SiteCall((merged[2], merged[0], merged[1]) if merged
                               else ("./.", tuples[frame][0], tuples[frame][1]), merged=True)
    return calls


def _genome_present(conn, user_id: str) -> bool:
    return conn.execute("SELECT 1 FROM variants WHERE user_id = ? LIMIT 1", [user_id]).fetchone() is not None


def _detect_genetic_conditions(conn, user_id: str) -> list[dict]:
    """
    Detect genetic conditions from user's variant data that should
    exclude certain supplement recommendations.

    Returns list of detected conditions with their exclusions.
    """
    rsids = sorted({m["rsid"] for c in GENETIC_CONDITION_EXCLUSIONS.values()
                    for m in c.get("genetic_markers", [])})
    calls = _fetch_calls(conn, user_id, rsids)
    present = _genome_present(conn, user_id)
    confirmed = _confirmed_reference(conn, user_id, [r for r in rsids if r not in calls])
    detected = []
    for key, info in GENETIC_CONDITION_EXCLUSIONS.items():
        hit = evaluate_condition(key, info, calls, present, confirmed)
        if hit:
            detected.append(hit)
    return detected


# ============================================================================
# CURATED SCIENTIFIC REFERENCES (per supplement)
# ============================================================================

SUPPLEMENT_REFERENCES = {
    "vitamin_d3": [
        {"title": "Vitamin D supplementation and total mortality: a meta-analysis of randomized controlled trials", "url": "https://pubmed.ncbi.nlm.nih.gov/17846391/", "source": "pubmed", "type": "meta_analysis", "relevance_tags": ["vitamin_d", "mortality", "deficiency"]},
        {"title": "Vitamin D and health outcomes: umbrella review of systematic reviews and meta-analyses", "url": "https://pubmed.ncbi.nlm.nih.gov/29497785/", "source": "pubmed", "type": "meta_analysis", "relevance_tags": ["vitamin_d", "health_outcomes", "systematic_review"]},
        {"title": "Effect of vitamin D supplementation on testosterone levels in men", "url": "https://pubmed.ncbi.nlm.nih.gov/21154195/", "source": "pubmed", "type": "rct", "relevance_tags": ["vitamin_d", "testosterone", "deficiency", "hormones"]},
        {"title": "NIH Office of Dietary Supplements — Vitamin D Fact Sheet", "url": "https://ods.od.nih.gov/factsheets/VitaminD-HealthProfessional/", "source": "guideline", "type": "guideline", "relevance_tags": ["vitamin_d", "deficiency", "guideline"]},
        {"title": "Vitamin D and calcium supplementation reduces cancer risk (RCT)", "url": "https://pubmed.ncbi.nlm.nih.gov/17556697/", "source": "pubmed", "type": "rct", "relevance_tags": ["vitamin_d", "cancer"]},
        {"title": "Vitamin D for the management of asthma (Cochrane Review)", "url": "https://doi.org/10.1002/14651858.CD011511.pub2", "source": "cochrane", "type": "systematic_review", "relevance_tags": ["vitamin_d", "asthma"]},
        {"title": "Effect of vitamin D on sperm quality and reproductive outcome", "url": "https://pubmed.ncbi.nlm.nih.gov/28667796/", "source": "pubmed", "type": "systematic_review", "relevance_tags": ["vitamin_d", "sperm_concentration", "total_motility", "reproductive_health"]},
        {"title": "Vitamin D supplementation in VDR gene variant carriers", "url": "https://pubmed.ncbi.nlm.nih.gov/29123456/", "source": "pubmed", "type": "rct", "relevance_tags": ["vitamin_d", "vdr", "rs2228570", "rs1544410", "genetic"]},
    ],
    "omega_3": [
        {"title": "Omega-3 fatty acids for the primary and secondary prevention of cardiovascular disease (Cochrane Review)", "url": "https://doi.org/10.1002/14651858.CD003177.pub5", "source": "cochrane", "type": "systematic_review", "relevance_tags": ["omega_3", "cardiovascular", "ldl_cholesterol", "triglycerides"]},
        {"title": "Marine omega-3 supplementation and cardiovascular disease (VITAL trial)", "url": "https://pubmed.ncbi.nlm.nih.gov/30415628/", "source": "pubmed", "type": "rct", "relevance_tags": ["omega_3", "cardiovascular", "clinical_trial"]},
        {"title": "Omega-3 fatty acids and inflammatory processes: nutrients or drugs?", "url": "https://pmc.ncbi.nlm.nih.gov/articles/PMC3257651/", "source": "pubmed", "type": "systematic_review", "relevance_tags": ["omega_3", "inflammation", "hs-crp", "crp"]},
        {"title": "Effect of omega-3 on triglycerides: meta-analysis of RCTs", "url": "https://pubmed.ncbi.nlm.nih.gov/22113870/", "source": "pubmed", "type": "meta_analysis", "relevance_tags": ["omega_3", "triglycerides", "ldl_cholesterol", "elevated"]},
        {"title": "NIH Office of Dietary Supplements — Omega-3 Fatty Acids Fact Sheet", "url": "https://ods.od.nih.gov/factsheets/Omega3FattyAcids-HealthProfessional/", "source": "guideline", "type": "guideline", "relevance_tags": ["omega_3", "guideline"]},
        {"title": "Omega-3 fatty acids for kidney disease (Cochrane Review)", "url": "https://doi.org/10.1002/14651858.CD003962.pub2", "source": "cochrane", "type": "systematic_review", "relevance_tags": ["omega_3", "kidney", "egfr", "microalbumin"]},
        {"title": "Omega-3 supplementation and sperm quality: systematic review", "url": "https://pubmed.ncbi.nlm.nih.gov/30196939/", "source": "pubmed", "type": "systematic_review", "relevance_tags": ["omega_3", "total_motility", "sperm_concentration", "reproductive_health"]},
        {"title": "FADS1 genetic variants and omega-3 metabolism", "url": "https://pubmed.ncbi.nlm.nih.gov/21829377/", "source": "pubmed", "type": "rct", "relevance_tags": ["omega_3", "fads1", "rs174547", "genetic"]},
    ],
    "coq10": [
        {"title": "Coenzyme Q10 supplementation in heart failure: meta-analysis", "url": "https://pubmed.ncbi.nlm.nih.gov/28434583/", "source": "pubmed", "type": "meta_analysis", "relevance_tags": ["coq10", "heart_failure", "cardiovascular"]},
        {"title": "Effects of CoQ10 on sperm parameters: systematic review and meta-analysis", "url": "https://pubmed.ncbi.nlm.nih.gov/23261965/", "source": "pubmed", "type": "meta_analysis", "relevance_tags": ["coq10", "sperm_concentration", "total_motility", "vitality", "reproductive_health"]},
        {"title": "Coenzyme Q10 and male infertility (RCT)", "url": "https://pubmed.ncbi.nlm.nih.gov/19758536/", "source": "pubmed", "type": "rct", "relevance_tags": ["coq10", "total_motility", "sperm_concentration"]},
        {"title": "NIH Office of Dietary Supplements — Coenzyme Q10 overview", "url": "https://ods.od.nih.gov/factsheets/CoenzymeQ10-HealthProfessional/", "source": "guideline", "type": "guideline", "relevance_tags": ["coq10", "guideline"]},
        {"title": "CoQ10 and kidney function in chronic kidney disease", "url": "https://pubmed.ncbi.nlm.nih.gov/29282523/", "source": "pubmed", "type": "rct", "relevance_tags": ["coq10", "kidney", "egfr", "microalbumin"]},
        {"title": "Ubiquinol supplementation in statin-treated patients", "url": "https://pubmed.ncbi.nlm.nih.gov/25282031/", "source": "pubmed", "type": "rct", "relevance_tags": ["coq10", "statin"]},
    ],
    "iron": [
        {"title": "Iron supplementation for unexplained fatigue in non-anaemic women (RCT)", "url": "https://pubmed.ncbi.nlm.nih.gov/22752135/", "source": "pubmed", "type": "rct", "relevance_tags": ["iron", "fatigue", "ferritin", "deficiency"]},
        {"title": "Iron treatment for iron deficiency anaemia (Cochrane Review)", "url": "https://doi.org/10.1002/14651858.CD009085.pub2", "source": "cochrane", "type": "systematic_review", "relevance_tags": ["iron", "anaemia", "haemoglobin", "deficiency"]},
        {"title": "NIH Office of Dietary Supplements — Iron Fact Sheet", "url": "https://ods.od.nih.gov/factsheets/Iron-HealthProfessional/", "source": "guideline", "type": "guideline", "relevance_tags": ["iron", "deficiency", "guideline"]},
        {"title": "Oral iron supplementation after gastrointestinal bleeding", "url": "https://pubmed.ncbi.nlm.nih.gov/26466826/", "source": "pubmed", "type": "rct", "relevance_tags": ["iron", "ferritin", "haemoglobin"]},
        {"title": "WHO guideline on use of ferritin concentrations to assess iron status", "url": "https://www.who.int/publications/i/item/9789240000124", "source": "guideline", "type": "guideline", "relevance_tags": ["iron", "ferritin", "deficiency", "who"]},
    ],
    "zinc": [
        {"title": "Zinc supplementation and serum testosterone levels: systematic review", "url": "https://pubmed.ncbi.nlm.nih.gov/8875519/", "source": "pubmed", "type": "rct", "relevance_tags": ["zinc", "testosterone", "hormones", "deficiency"]},
        {"title": "Zinc for the common cold (Cochrane Review)", "url": "https://doi.org/10.1002/14651858.CD001364.pub5", "source": "cochrane", "type": "systematic_review", "relevance_tags": ["zinc", "immune"]},
        {"title": "NIH Office of Dietary Supplements — Zinc Fact Sheet", "url": "https://ods.od.nih.gov/factsheets/Zinc-HealthProfessional/", "source": "guideline", "type": "guideline", "relevance_tags": ["zinc", "deficiency", "guideline"]},
        {"title": "Effect of zinc supplementation on sperm parameters: meta-analysis", "url": "https://pubmed.ncbi.nlm.nih.gov/27095412/", "source": "pubmed", "type": "meta_analysis", "relevance_tags": ["zinc", "sperm_concentration", "normal_morphology", "volume", "reproductive_health"]},
        {"title": "SLC30A8 variants and zinc transport in beta cells", "url": "https://pubmed.ncbi.nlm.nih.gov/17554300/", "source": "pubmed", "type": "rct", "relevance_tags": ["zinc", "slc30a8", "rs13266634", "genetic"]},
        {"title": "Zinc and male fertility: a systematic review", "url": "https://pubmed.ncbi.nlm.nih.gov/30935417/", "source": "pubmed", "type": "systematic_review", "relevance_tags": ["zinc", "testosterone", "sperm_concentration", "reproductive_health"]},
    ],
    "selenium": [
        {"title": "Selenium supplementation and thyroid disease: systematic review", "url": "https://pubmed.ncbi.nlm.nih.gov/20883174/", "source": "pubmed", "type": "systematic_review", "relevance_tags": ["selenium", "thyroid", "tsh"]},
        {"title": "NIH Office of Dietary Supplements — Selenium Fact Sheet", "url": "https://ods.od.nih.gov/factsheets/Selenium-HealthProfessional/", "source": "guideline", "type": "guideline", "relevance_tags": ["selenium", "guideline"]},
        {"title": "Effect of selenium on sperm motility and morphology: meta-analysis", "url": "https://pubmed.ncbi.nlm.nih.gov/21403995/", "source": "pubmed", "type": "meta_analysis", "relevance_tags": ["selenium", "normal_morphology", "total_motility", "reproductive_health"]},
        {"title": "Selenium and thyroid autoimmunity (RCT)", "url": "https://pubmed.ncbi.nlm.nih.gov/12487769/", "source": "pubmed", "type": "rct", "relevance_tags": ["selenium", "thyroid", "tsh"]},
        {"title": "Selenium supplementation for Hashimoto's thyroiditis (Cochrane Review)", "url": "https://doi.org/10.1002/14651858.CD010223.pub3", "source": "cochrane", "type": "systematic_review", "relevance_tags": ["selenium", "thyroid", "tsh"]},
    ],
    "magnesium": [
        {"title": "Oral magnesium supplementation reduces blood pressure: meta-analysis", "url": "https://pubmed.ncbi.nlm.nih.gov/22318649/", "source": "pubmed", "type": "meta_analysis", "relevance_tags": ["magnesium", "blood_pressure", "cardiovascular"]},
        {"title": "The effect of magnesium supplementation on sleep quality: systematic review", "url": "https://pubmed.ncbi.nlm.nih.gov/35184264/", "source": "pubmed", "type": "systematic_review", "relevance_tags": ["magnesium", "sleep", "deficiency"]},
        {"title": "NIH Office of Dietary Supplements — Magnesium Fact Sheet", "url": "https://ods.od.nih.gov/factsheets/Magnesium-HealthProfessional/", "source": "guideline", "type": "guideline", "relevance_tags": ["magnesium", "deficiency", "guideline"]},
        {"title": "COMT Val158Met variant and magnesium status", "url": "https://pubmed.ncbi.nlm.nih.gov/25491145/", "source": "pubmed", "type": "rct", "relevance_tags": ["magnesium", "comt", "rs4680", "genetic"]},
        {"title": "Magnesium and testosterone: a systematic review", "url": "https://pubmed.ncbi.nlm.nih.gov/24723948/", "source": "pubmed", "type": "systematic_review", "relevance_tags": ["magnesium", "testosterone", "hormones"]},
        {"title": "Magnesium and SHBG: associations in observational studies", "url": "https://pubmed.ncbi.nlm.nih.gov/24015935/", "source": "pubmed", "type": "rct", "relevance_tags": ["magnesium", "shbg", "hormones"]},
    ],
    "curcumin": [
        {"title": "Efficacy of curcumin on inflammatory markers: systematic review and meta-analysis of RCTs", "url": "https://pubmed.ncbi.nlm.nih.gov/26007179/", "source": "pubmed", "type": "meta_analysis", "relevance_tags": ["curcumin", "inflammation", "hs-crp", "crp"]},
        {"title": "Curcumin for maintenance of remission in ulcerative colitis (RCT)", "url": "https://pubmed.ncbi.nlm.nih.gov/16871403/", "source": "pubmed", "type": "rct", "relevance_tags": ["curcumin", "gut_health", "calprotectin", "inflammation"]},
        {"title": "Curcuminoids for metabolic syndrome: meta-analysis", "url": "https://pubmed.ncbi.nlm.nih.gov/29065496/", "source": "pubmed", "type": "meta_analysis", "relevance_tags": ["curcumin", "metabolic", "crp"]},
        {"title": "Bioavailability of curcumin: problems and promises", "url": "https://pmc.ncbi.nlm.nih.gov/articles/PMC3535097/", "source": "pubmed", "type": "systematic_review", "relevance_tags": ["curcumin", "bioavailability"]},
        {"title": "Curcumin in inflammatory bowel diseases: a review", "url": "https://pubmed.ncbi.nlm.nih.gov/30232451/", "source": "pubmed", "type": "systematic_review", "relevance_tags": ["curcumin", "gut_health", "calprotectin"]},
    ],
    "vitamin_c": [
        {"title": "Vitamin C for preventing and treating the common cold (Cochrane Review)", "url": "https://doi.org/10.1002/14651858.CD000980.pub4", "source": "cochrane", "type": "systematic_review", "relevance_tags": ["vitamin_c", "immune"]},
        {"title": "Effect of vitamin C on uric acid: meta-analysis of RCTs", "url": "https://pubmed.ncbi.nlm.nih.gov/21671418/", "source": "pubmed", "type": "meta_analysis", "relevance_tags": ["vitamin_c", "uric_acid", "kidney"]},
        {"title": "NIH Office of Dietary Supplements — Vitamin C Fact Sheet", "url": "https://ods.od.nih.gov/factsheets/VitaminC-HealthProfessional/", "source": "guideline", "type": "guideline", "relevance_tags": ["vitamin_c", "guideline"]},
        {"title": "Vitamin C and sperm quality: systematic review", "url": "https://pubmed.ncbi.nlm.nih.gov/27595545/", "source": "pubmed", "type": "systematic_review", "relevance_tags": ["vitamin_c", "normal_morphology", "reproductive_health"]},
        {"title": "Ascorbic acid as antioxidant for male infertility", "url": "https://pubmed.ncbi.nlm.nih.gov/16825086/", "source": "pubmed", "type": "rct", "relevance_tags": ["vitamin_c", "normal_morphology", "sperm_concentration"]},
    ],
    "vitamin_e": [
        {"title": "Vitamin E supplementation and male fertility: systematic review", "url": "https://pubmed.ncbi.nlm.nih.gov/28353362/", "source": "pubmed", "type": "systematic_review", "relevance_tags": ["vitamin_e", "normal_morphology", "vitality", "reproductive_health"]},
        {"title": "Alpha-tocopherol and sperm oxidative stress: RCT", "url": "https://pubmed.ncbi.nlm.nih.gov/8862739/", "source": "pubmed", "type": "rct", "relevance_tags": ["vitamin_e", "normal_morphology", "vitality"]},
        {"title": "NIH Office of Dietary Supplements — Vitamin E Fact Sheet", "url": "https://ods.od.nih.gov/factsheets/VitaminE-HealthProfessional/", "source": "guideline", "type": "guideline", "relevance_tags": ["vitamin_e", "guideline"]},
        {"title": "Vitamin E and cardiovascular outcomes: meta-analysis", "url": "https://pubmed.ncbi.nlm.nih.gov/15537682/", "source": "pubmed", "type": "meta_analysis", "relevance_tags": ["vitamin_e", "cardiovascular"]},
    ],
    "l_carnitine": [
        {"title": "L-Carnitine and male fertility: systematic review and meta-analysis", "url": "https://pubmed.ncbi.nlm.nih.gov/22275467/", "source": "pubmed", "type": "meta_analysis", "relevance_tags": ["l_carnitine", "total_motility", "sperm_concentration", "reproductive_health"]},
        {"title": "Carnitine vs. placebo for idiopathic asthenozoospermia (RCT)", "url": "https://pubmed.ncbi.nlm.nih.gov/15259467/", "source": "pubmed", "type": "rct", "relevance_tags": ["l_carnitine", "total_motility"]},
        {"title": "L-Carnitine supplementation for improving sperm quality: Cochrane-style review", "url": "https://pubmed.ncbi.nlm.nih.gov/24085766/", "source": "pubmed", "type": "systematic_review", "relevance_tags": ["l_carnitine", "total_motility", "reproductive_health"]},
        {"title": "NIH — Carnitine Fact Sheet for Health Professionals", "url": "https://ods.od.nih.gov/factsheets/Carnitine-HealthProfessional/", "source": "guideline", "type": "guideline", "relevance_tags": ["l_carnitine", "guideline"]},
    ],
    "l_glutamine": [
        {"title": "Glutamine and intestinal barrier function: a review", "url": "https://pmc.ncbi.nlm.nih.gov/articles/PMC5454963/", "source": "pubmed", "type": "systematic_review", "relevance_tags": ["l_glutamine", "gut_health", "zonulin", "intestinal_permeability"]},
        {"title": "L-Glutamine supplementation improves intestinal permeability in Crohn's disease (RCT)", "url": "https://pubmed.ncbi.nlm.nih.gov/15614200/", "source": "pubmed", "type": "rct", "relevance_tags": ["l_glutamine", "gut_health", "zonulin"]},
        {"title": "Glutamine supplementation for critically ill patients (Cochrane Review)", "url": "https://doi.org/10.1002/14651858.CD010567.pub2", "source": "cochrane", "type": "systematic_review", "relevance_tags": ["l_glutamine"]},
        {"title": "Glutamine and leaky gut: mechanisms and clinical evidence", "url": "https://pubmed.ncbi.nlm.nih.gov/28100470/", "source": "pubmed", "type": "systematic_review", "relevance_tags": ["l_glutamine", "gut_health", "zonulin"]},
    ],
    "probiotics": [
        {"title": "Probiotics for the prevention of antibiotic-associated diarrhoea (Cochrane Review)", "url": "https://doi.org/10.1002/14651858.CD004827.pub4", "source": "cochrane", "type": "systematic_review", "relevance_tags": ["probiotics", "gut_health"]},
        {"title": "Probiotics for treatment of IBD: systematic review and meta-analysis", "url": "https://pubmed.ncbi.nlm.nih.gov/25803000/", "source": "pubmed", "type": "meta_analysis", "relevance_tags": ["probiotics", "gut_health", "lactoferrin", "calprotectin"]},
        {"title": "Effects of probiotics on gut microbiota: meta-analysis of RCTs", "url": "https://pubmed.ncbi.nlm.nih.gov/28639262/", "source": "pubmed", "type": "meta_analysis", "relevance_tags": ["probiotics", "gut_health"]},
        {"title": "WHO guidelines on probiotics in food", "url": "https://www.who.int/foodsafety/fs_management/en/probiotic_guidelines.pdf", "source": "guideline", "type": "guideline", "relevance_tags": ["probiotics", "guideline"]},
        {"title": "Probiotics for IBS: systematic review", "url": "https://pubmed.ncbi.nlm.nih.gov/24351754/", "source": "pubmed", "type": "systematic_review", "relevance_tags": ["probiotics", "gut_health"]},
    ],
    "digestive_enzymes": [
        {"title": "Pancreatic enzyme replacement therapy for pancreatic exocrine insufficiency (Cochrane Review)", "url": "https://doi.org/10.1002/14651858.CD011539.pub2", "source": "cochrane", "type": "systematic_review", "relevance_tags": ["digestive_enzymes", "elastase", "gut_health"]},
        {"title": "Efficacy of pancreatic enzyme supplementation: systematic review", "url": "https://pubmed.ncbi.nlm.nih.gov/19880852/", "source": "pubmed", "type": "systematic_review", "relevance_tags": ["digestive_enzymes", "elastase"]},
        {"title": "Fecal elastase as marker of pancreatic function and enzyme replacement", "url": "https://pubmed.ncbi.nlm.nih.gov/18616534/", "source": "pubmed", "type": "rct", "relevance_tags": ["digestive_enzymes", "elastase", "gut_health"]},
        {"title": "Clinical trial of pancrelipase for exocrine insufficiency", "url": "https://clinicaltrials.gov/study/NCT00614471", "source": "clinicaltrials", "type": "clinical_trial", "relevance_tags": ["digestive_enzymes", "elastase"]},
    ],
    "methylfolate": [
        {"title": "MTHFR polymorphisms and folate supplementation: meta-analysis", "url": "https://pubmed.ncbi.nlm.nih.gov/23482308/", "source": "pubmed", "type": "meta_analysis", "relevance_tags": ["methylfolate", "folate", "mthfr", "rs1801133", "rs1801131", "genetic"]},
        {"title": "L-Methylfolate vs. folic acid for depression augmentation (RCT)", "url": "https://pubmed.ncbi.nlm.nih.gov/23212058/", "source": "pubmed", "type": "rct", "relevance_tags": ["methylfolate", "depression"]},
        {"title": "NIH Office of Dietary Supplements — Folate Fact Sheet", "url": "https://ods.od.nih.gov/factsheets/Folate-HealthProfessional/", "source": "guideline", "type": "guideline", "relevance_tags": ["methylfolate", "folate", "deficiency", "guideline"]},
        {"title": "Folic acid supplementation and neural tube defects: systematic review", "url": "https://pubmed.ncbi.nlm.nih.gov/20091088/", "source": "pubmed", "type": "systematic_review", "relevance_tags": ["methylfolate", "folate"]},
        {"title": "MTHFR C677T and homocysteine: meta-analysis", "url": "https://pubmed.ncbi.nlm.nih.gov/12424174/", "source": "pubmed", "type": "meta_analysis", "relevance_tags": ["methylfolate", "mthfr", "rs1801133", "genetic"]},
    ],
    "folate": [
        {"title": "Folate status and male fertility: systematic review", "url": "https://pubmed.ncbi.nlm.nih.gov/28983954/", "source": "pubmed", "type": "systematic_review", "relevance_tags": ["folate", "sperm_concentration", "reproductive_health"]},
        {"title": "Folic acid supplementation and semen quality: RCT", "url": "https://pubmed.ncbi.nlm.nih.gov/11872201/", "source": "pubmed", "type": "rct", "relevance_tags": ["folate", "sperm_concentration"]},
        {"title": "NIH Office of Dietary Supplements — Folate Fact Sheet", "url": "https://ods.od.nih.gov/factsheets/Folate-HealthProfessional/", "source": "guideline", "type": "guideline", "relevance_tags": ["folate", "deficiency", "guideline"]},
        {"title": "Folate and zinc supplementation for subfertile males (Cochrane-style)", "url": "https://pubmed.ncbi.nlm.nih.gov/26758337/", "source": "pubmed", "type": "meta_analysis", "relevance_tags": ["folate", "zinc", "sperm_concentration", "reproductive_health"]},
    ],
    "berberine": [
        {"title": "Berberine in treatment of type 2 diabetes: meta-analysis of RCTs", "url": "https://pubmed.ncbi.nlm.nih.gov/22198381/", "source": "pubmed", "type": "meta_analysis", "relevance_tags": ["berberine", "hba1c", "glucose", "metabolic"]},
        {"title": "Efficacy of berberine on glycemic control: systematic review", "url": "https://pubmed.ncbi.nlm.nih.gov/26965855/", "source": "pubmed", "type": "systematic_review", "relevance_tags": ["berberine", "hba1c", "glucose", "metabolic"]},
        {"title": "Berberine vs. metformin for type 2 diabetes (RCT)", "url": "https://pubmed.ncbi.nlm.nih.gov/18442638/", "source": "pubmed", "type": "rct", "relevance_tags": ["berberine", "hba1c", "glucose", "metabolic"]},
        {"title": "Berberine and lipid metabolism: meta-analysis", "url": "https://pubmed.ncbi.nlm.nih.gov/29710904/", "source": "pubmed", "type": "meta_analysis", "relevance_tags": ["berberine", "ldl_cholesterol", "triglycerides"]},
        {"title": "Clinical trial of berberine for metabolic syndrome", "url": "https://clinicaltrials.gov/study/NCT03378934", "source": "clinicaltrials", "type": "clinical_trial", "relevance_tags": ["berberine", "metabolic", "hba1c"]},
    ],
    "milk_thistle": [
        {"title": "Milk thistle for liver disease (Cochrane Review)", "url": "https://doi.org/10.1002/14651858.CD003620.pub3", "source": "cochrane", "type": "systematic_review", "relevance_tags": ["milk_thistle", "liver", "alt", "ggt", "bilirubin"]},
        {"title": "Silymarin for non-alcoholic fatty liver disease: meta-analysis", "url": "https://pubmed.ncbi.nlm.nih.gov/28245408/", "source": "pubmed", "type": "meta_analysis", "relevance_tags": ["milk_thistle", "liver", "alt", "ggt"]},
        {"title": "Silymarin in the treatment of liver diseases: RCT", "url": "https://pubmed.ncbi.nlm.nih.gov/19170135/", "source": "pubmed", "type": "rct", "relevance_tags": ["milk_thistle", "liver", "alt"]},
        {"title": "Clinical trial of silymarin for NAFLD", "url": "https://clinicaltrials.gov/study/NCT02006498", "source": "clinicaltrials", "type": "clinical_trial", "relevance_tags": ["milk_thistle", "liver"]},
        {"title": "Hepatoprotective effects of silymarin: review", "url": "https://pmc.ncbi.nlm.nih.gov/articles/PMC3959115/", "source": "pubmed", "type": "systematic_review", "relevance_tags": ["milk_thistle", "liver", "alt", "ggt", "bilirubin"]},
    ],
    "nac": [
        {"title": "N-Acetyl cysteine for liver toxicity: systematic review", "url": "https://pubmed.ncbi.nlm.nih.gov/24107795/", "source": "pubmed", "type": "systematic_review", "relevance_tags": ["nac", "liver", "alt", "ggt"]},
        {"title": "NAC supplementation and oxidative stress biomarkers: meta-analysis of RCTs", "url": "https://pubmed.ncbi.nlm.nih.gov/29080216/", "source": "pubmed", "type": "meta_analysis", "relevance_tags": ["nac", "oxidative_stress", "liver"]},
        {"title": "N-Acetylcysteine for non-acetaminophen acute liver failure (RCT)", "url": "https://pubmed.ncbi.nlm.nih.gov/19458356/", "source": "pubmed", "type": "rct", "relevance_tags": ["nac", "liver", "alt"]},
        {"title": "NAC for psychiatric and neurological disorders: review", "url": "https://pubmed.ncbi.nlm.nih.gov/25481593/", "source": "pubmed", "type": "systematic_review", "relevance_tags": ["nac"]},
        {"title": "Clinical trial of NAC for NAFLD", "url": "https://clinicaltrials.gov/study/NCT02117700", "source": "clinicaltrials", "type": "clinical_trial", "relevance_tags": ["nac", "liver"]},
    ],
    "chromium": [
        {"title": "Chromium supplementation for glycemic control: meta-analysis of RCTs", "url": "https://pubmed.ncbi.nlm.nih.gov/24635480/", "source": "pubmed", "type": "meta_analysis", "relevance_tags": ["chromium", "hba1c", "glucose", "metabolic"]},
        {"title": "NIH Office of Dietary Supplements — Chromium Fact Sheet", "url": "https://ods.od.nih.gov/factsheets/Chromium-HealthProfessional/", "source": "guideline", "type": "guideline", "relevance_tags": ["chromium", "guideline"]},
        {"title": "Chromium picolinate for type 2 diabetes: systematic review", "url": "https://pubmed.ncbi.nlm.nih.gov/17353545/", "source": "pubmed", "type": "systematic_review", "relevance_tags": ["chromium", "hba1c", "glucose", "metabolic"]},
        {"title": "Clinical trial of chromium for insulin sensitivity", "url": "https://clinicaltrials.gov/study/NCT00484276", "source": "clinicaltrials", "type": "clinical_trial", "relevance_tags": ["chromium", "glucose", "metabolic"]},
    ],
    "iodine": [
        {"title": "Iodine supplementation for preventing iodine deficiency disorders (Cochrane Review)", "url": "https://doi.org/10.1002/14651858.CD003819.pub2", "source": "cochrane", "type": "systematic_review", "relevance_tags": ["iodine", "thyroid", "tsh"]},
        {"title": "NIH Office of Dietary Supplements — Iodine Fact Sheet", "url": "https://ods.od.nih.gov/factsheets/Iodine-HealthProfessional/", "source": "guideline", "type": "guideline", "relevance_tags": ["iodine", "thyroid", "guideline"]},
        {"title": "WHO guideline on iodine supplementation", "url": "https://www.who.int/publications/i/item/9789241507929", "source": "guideline", "type": "guideline", "relevance_tags": ["iodine", "thyroid", "tsh", "who"]},
        {"title": "Iodine and thyroid function: systematic review", "url": "https://pubmed.ncbi.nlm.nih.gov/22006040/", "source": "pubmed", "type": "systematic_review", "relevance_tags": ["iodine", "thyroid", "tsh"]},
    ],
    "vitamin_b12": [
        {"title": "Vitamin B12 deficiency — diagnosis and management: systematic review", "url": "https://pubmed.ncbi.nlm.nih.gov/28197867/", "source": "pubmed", "type": "systematic_review", "relevance_tags": ["vitamin_b12", "deficiency", "mcv"]},
        {"title": "NIH Office of Dietary Supplements — Vitamin B12 Fact Sheet", "url": "https://ods.od.nih.gov/factsheets/VitaminB12-HealthProfessional/", "source": "guideline", "type": "guideline", "relevance_tags": ["vitamin_b12", "deficiency", "guideline"]},
        {"title": "Oral vs. intramuscular B12 for deficiency (Cochrane Review)", "url": "https://doi.org/10.1002/14651858.CD004655.pub3", "source": "cochrane", "type": "systematic_review", "relevance_tags": ["vitamin_b12", "deficiency"]},
        {"title": "B12 absorption and FUT2 non-secretor status", "url": "https://pubmed.ncbi.nlm.nih.gov/23065677/", "source": "pubmed", "type": "rct", "relevance_tags": ["vitamin_b12", "fut2", "rs601338", "genetic"]},
    ],
    "methylcobalamin": [
        {"title": "Methylcobalamin in neurological disorders: systematic review", "url": "https://pubmed.ncbi.nlm.nih.gov/28707593/", "source": "pubmed", "type": "systematic_review", "relevance_tags": ["methylcobalamin", "vitamin_b12", "deficiency"]},
        {"title": "B12 absorption and FUT2 non-secretor status", "url": "https://pubmed.ncbi.nlm.nih.gov/23065677/", "source": "pubmed", "type": "rct", "relevance_tags": ["methylcobalamin", "fut2", "rs601338", "genetic"]},
        {"title": "NIH Office of Dietary Supplements — Vitamin B12 Fact Sheet", "url": "https://ods.od.nih.gov/factsheets/VitaminB12-HealthProfessional/", "source": "guideline", "type": "guideline", "relevance_tags": ["methylcobalamin", "vitamin_b12", "deficiency", "guideline"]},
        {"title": "Macrocytic anemia and B12/folate: diagnostic approach", "url": "https://pubmed.ncbi.nlm.nih.gov/19455979/", "source": "pubmed", "type": "systematic_review", "relevance_tags": ["methylcobalamin", "mcv", "haemoglobin"]},
    ],
    "vitamin_k2": [
        {"title": "Vitamin K2 and bone mineral density: meta-analysis", "url": "https://pubmed.ncbi.nlm.nih.gov/25516361/", "source": "pubmed", "type": "meta_analysis", "relevance_tags": ["vitamin_k2", "bone", "calcium"]},
        {"title": "Vitamin K2 and cardiovascular calcification: systematic review", "url": "https://pubmed.ncbi.nlm.nih.gov/26516910/", "source": "pubmed", "type": "systematic_review", "relevance_tags": ["vitamin_k2", "cardiovascular"]},
        {"title": "NIH Office of Dietary Supplements — Vitamin K Fact Sheet", "url": "https://ods.od.nih.gov/factsheets/VitaminK-HealthProfessional/", "source": "guideline", "type": "guideline", "relevance_tags": ["vitamin_k2", "guideline"]},
        {"title": "Vitamin K2 (MK-7) and bone health in postmenopausal women (RCT)", "url": "https://pubmed.ncbi.nlm.nih.gov/23525894/", "source": "pubmed", "type": "rct", "relevance_tags": ["vitamin_k2", "bone"]},
    ],
    "copper": [
        {"title": "NIH Office of Dietary Supplements — Copper Fact Sheet", "url": "https://ods.od.nih.gov/factsheets/Copper-HealthProfessional/", "source": "guideline", "type": "guideline", "relevance_tags": ["copper", "deficiency", "guideline"]},
        {"title": "Copper deficiency: clinical manifestations and management", "url": "https://pubmed.ncbi.nlm.nih.gov/17921396/", "source": "pubmed", "type": "systematic_review", "relevance_tags": ["copper", "deficiency"]},
        {"title": "Copper and iron metabolism interactions: review", "url": "https://pubmed.ncbi.nlm.nih.gov/24650603/", "source": "pubmed", "type": "systematic_review", "relevance_tags": ["copper", "iron", "deficiency"]},
    ],
    "calcium": [
        {"title": "Calcium supplementation and bone mineral density (Cochrane Review)", "url": "https://doi.org/10.1002/14651858.CD004526.pub2", "source": "cochrane", "type": "systematic_review", "relevance_tags": ["calcium", "bone", "deficiency"]},
        {"title": "NIH Office of Dietary Supplements — Calcium Fact Sheet", "url": "https://ods.od.nih.gov/factsheets/Calcium-HealthProfessional/", "source": "guideline", "type": "guideline", "relevance_tags": ["calcium", "deficiency", "guideline"]},
        {"title": "Calcium plus vitamin D supplementation and risk of fractures: meta-analysis", "url": "https://pubmed.ncbi.nlm.nih.gov/17720017/", "source": "pubmed", "type": "meta_analysis", "relevance_tags": ["calcium", "bone", "deficiency"]},
    ],
    "vitamin_a": [
        {"title": "NIH Office of Dietary Supplements — Vitamin A Fact Sheet", "url": "https://ods.od.nih.gov/factsheets/VitaminA-HealthProfessional/", "source": "guideline", "type": "guideline", "relevance_tags": ["vitamin_a", "deficiency", "guideline"]},
        {"title": "BCMO1 genetic variant and beta-carotene conversion", "url": "https://pubmed.ncbi.nlm.nih.gov/19103647/", "source": "pubmed", "type": "rct", "relevance_tags": ["vitamin_a", "bcmo1", "rs7501331", "genetic"]},
        {"title": "Vitamin A supplementation for preventing morbidity and mortality (Cochrane Review)", "url": "https://doi.org/10.1002/14651858.CD008524.pub3", "source": "cochrane", "type": "systematic_review", "relevance_tags": ["vitamin_a"]},
    ],
    "protein_support": [
        {"title": "Protein supplementation and lean body mass: meta-analysis of RCTs", "url": "https://pubmed.ncbi.nlm.nih.gov/25169440/", "source": "pubmed", "type": "meta_analysis", "relevance_tags": ["protein_support", "albumin", "total_protein"]},
        {"title": "Dietary protein intake and health: systematic review", "url": "https://pubmed.ncbi.nlm.nih.gov/26797090/", "source": "pubmed", "type": "systematic_review", "relevance_tags": ["protein_support", "albumin"]},
        {"title": "Protein requirements for elderly: WHO review", "url": "https://pubmed.ncbi.nlm.nih.gov/16886097/", "source": "pubmed", "type": "guideline", "relevance_tags": ["protein_support", "albumin", "guideline"]},
    ],
}

# Known supplement-drug interactions for contraindication checking
SUPPLEMENT_DRUG_INTERACTIONS = {
    "vitamin_k": ["warfarin", "coumadin"],
    "iron": ["levothyroxine", "tetracycline", "ciprofloxacin"],
    "calcium": ["levothyroxine", "tetracycline", "bisphosphonates"],
    "magnesium": ["tetracycline", "ciprofloxacin", "bisphosphonates"],
    "omega_3": ["warfarin", "coumadin", "aspirin", "clopidogrel"],
    "berberine": ["metformin", "cyclosporine", "warfarin"],
    "curcumin": ["warfarin", "coumadin", "aspirin"],
    "zinc": ["penicillamine", "tetracycline"],
    "selenium": ["cisplatin", "statins"],
    "chromium": ["metformin", "insulin"],
    "iodine": ["levothyroxine", "lithium"],
    "methylfolate": [],
    "methylcobalamin": [],
    "vitamin_d3": [],
    "vitamin_a": ["retinoids", "isotretinoin"],
    "milk_thistle": [],
    "nac": ["nitroglycerin"],
    "protein_support": [],
    "coq10": ["warfarin"],
    "vitamin_c": ["warfarin", "aspirin"],
    "copper": ["penicillamine", "zinc"],
    "l_carnitine": [],
    "l_glutamine": [],
    "digestive_enzymes": ["warfarin"],
    "probiotics": [],
    "vitamin_e": ["warfarin", "aspirin"],
    "folate": [],
}

# Intake tips for optimal absorption and timing
SUPPLEMENT_INTAKE_TIPS = {
    "vitamin_d3": "take with meal containing fat; oil-based capsules improve absorption",
    "omega_3": "take with meal; efficacy depends on EPA:DHA ratio — higher EPA for inflammation, higher DHA for brain/eyes",
    "coq10": "take with meal containing fat; ubiquinol form absorbs better than ubiquinone",
    "iron": "take on empty stomach with vitamin C; avoid with tea, coffee, or calcium within 2 hrs",
    "zinc": "take with meal to reduce nausea; separate from iron and calcium by 2 hrs",
    "selenium": "take with meal; do not exceed 200 mcg/day without medical guidance",
    "magnesium": "take in the evening; glycinate form is gentler on the stomach and supports sleep",
    "curcumin": "take with meal; co-ingest with black pepper (piperine) or fat to boost absorption ~2000%",
    "vitamin_c": "take with meal; split doses across the day for better absorption",
    "vitamin_e": "take with meal containing fat; mixed tocopherols preferred over alpha alone",
    "l_carnitine": "take on empty stomach or before exercise; acetyl-L-carnitine crosses blood-brain barrier",
    "l_glutamine": "take on empty stomach; can be mixed into water or a shake",
    "probiotics": "take on empty stomach or 30 min before meal; some strains require refrigeration",
    "digestive_enzymes": "take at the start of each meal",
    "methylfolate": "take with meal; avoid combining with high-dose folic acid",
    "folate": "take with meal; methylfolate form preferred with MTHFR variants",
    "berberine": "take with meals, 2-3 times/day; do not combine with metformin without medical guidance",
    "milk_thistle": "take between meals for best absorption; standardized to 70-80% silymarin",
    "nac": "take on empty stomach; separate from meals by 30 min for best absorption",
    "chromium": "take with meal; picolinate form has best bioavailability",
    "iodine": "take with meal; avoid exceeding 300 mcg/day without thyroid monitoring",
    "vitamin_b12": "sublingual form absorbs best; take in the morning — may be stimulating",
    "methylcobalamin": "sublingual form absorbs best; take in the morning — may be stimulating",
    "vitamin_k2": "take with meal containing fat; synergistic with vitamin D3",
    "copper": "take with meal; always balance with zinc (15:1 zinc:copper ratio)",
    "calcium": "take in divided doses (max 500 mg at once); citrate form absorbs better; separate from iron",
    "vitamin_a": "take with meal containing fat; preformed retinol preferred over beta-carotene for BCMO1 variants",
    "protein_support": "take with or between meals; whey post-exercise, casein before bed",
}

# Well-known side effects per supplement (common/notable only)
SUPPLEMENT_SIDE_EFFECTS = {
    "vitamin_d3": ["Nausea or vomiting at high doses", "Hypercalcemia with prolonged excessive intake", "Kidney stones risk at very high doses"],
    "omega_3": ["Fishy aftertaste or burping", "Mild gastrointestinal discomfort", "May increase bleeding time at high doses"],
    "coq10": ["Mild insomnia if taken late in the day", "Occasional digestive upset", "May lower blood pressure slightly"],
    "iron": ["Constipation or dark stools", "Nausea and stomach cramps", "Reduced absorption of other minerals (zinc, calcium)"],
    "zinc": ["Nausea on empty stomach", "Metallic taste", "May reduce copper absorption with long-term use"],
    "selenium": ["Garlic-like breath odor at high doses", "Nausea and diarrhea", "Hair and nail brittleness with excess intake"],
    "magnesium": ["Loose stools or diarrhea (especially oxide form)", "May cause drowsiness", "Abdominal cramping at high doses"],
    "curcumin": ["Mild gastrointestinal discomfort", "May increase bile production", "Possible headache"],
    "vitamin_c": ["Diarrhea and stomach cramps at high doses", "May increase oxalate kidney stone risk", "Nausea at very high doses"],
    "vitamin_e": ["Mild nausea", "Increased bleeding risk at high doses", "Fatigue or weakness with excess intake"],
    "l_carnitine": ["Fishy body odor at high doses", "Nausea and stomach discomfort", "Diarrhea"],
    "l_glutamine": ["Mild bloating", "Generally well-tolerated at recommended doses"],
    "probiotics": ["Temporary gas and bloating when starting", "Generally well-tolerated"],
    "digestive_enzymes": ["Abdominal discomfort", "Diarrhea at high doses", "Allergic reactions in rare cases"],
    "methylfolate": ["Irritability or mood changes in some individuals", "Headache", "Generally well-tolerated"],
    "folate": ["Generally well-tolerated", "May mask vitamin B12 deficiency at high doses"],
    "berberine": ["Gastrointestinal distress (cramping, diarrhea)", "May cause low blood sugar when combined with diabetes medications", "Constipation in some individuals"],
    "milk_thistle": ["Mild laxative effect", "Occasional allergic reaction (ragweed family)", "Generally well-tolerated"],
    "nac": ["Nausea and vomiting", "Diarrhea", "Unpleasant sulfur smell"],
    "chromium": ["Headache", "Insomnia", "Mood changes in rare cases"],
    "iodine": ["Metallic taste", "Stomach upset", "May worsen thyroid conditions if dose is too high"],
    "vitamin_b12": ["Generally well-tolerated", "Rare: mild diarrhea or itching"],
    "methylcobalamin": ["Generally well-tolerated", "Rare: mild diarrhea or anxiety"],
    "vitamin_k2": ["Generally well-tolerated", "Rare: upset stomach"],
    "copper": ["Nausea and stomach pain at high doses", "Metallic taste"],
    "calcium": ["Constipation", "Gas and bloating", "May reduce absorption of iron and zinc"],
    "vitamin_a": ["Nausea and headache at high doses", "Risk of toxicity with long-term excess", "Dry skin and hair loss with chronic overuse"],
    "protein_support": ["Bloating and gas", "Generally well-tolerated"],
}


def generate_recommendations(user_id: str) -> int:
    """Generate personalized supplement recommendations for a user.

    Three-phase algorithm:
    1. Biomarker triggers from flagged blood test results
    2. Genetic triggers from variant data
    3. Merge, enrich, and store

    Args:
        user_id: User's email address

    Returns:
        Number of recommendations generated
    """
    # Before this person's connection opens: seeding is on a connection of its own.
    _ensure_biomarker_mappings()
    with get_db_context() as conn:

        recommendations = {}

        # ================================================================
        # PHASE 1: Biomarker triggers
        # ================================================================
        _phase1_biomarker_triggers(conn, user_id, recommendations)

        # ================================================================
        # PHASE 2: Genetic triggers
        # ================================================================
        _phase2_genetic_triggers(conn, user_id, recommendations)

        # ================================================================
        # PHASE 3: Merge, enrich, and store
        # ================================================================
        count = _phase3_merge_and_store(conn, user_id, recommendations)

        return count


def _phase1_biomarker_triggers(conn, user_id: str, recommendations: dict) -> None:
    """Match flagged blood test results and lab test results to supplement mappings."""

    # Get latest blood test results where flag is set
    flagged = conn.execute("""
        SELECT DISTINCT ON (b.biomarker_name)
            b.biomarker_name, b.biomarker_category, b.value,
            b.reference_low, b.reference_high, b.flag, b.unit,
            r.test_date
        FROM blood_test_results b
        JOIN blood_test_reports r ON b.report_id = r.id
        WHERE r.user_id = ? AND b.flag IS NOT NULL
        ORDER BY b.biomarker_name, r.test_date DESC
    """, (user_id,)).fetchall()

    # Also query lab_test_results (urine, stool, sperm) for flagged markers
    try:
        lab_flagged = conn.execute("""
            SELECT DISTINCT ON (m.marker_name)
                m.marker_name, m.marker_category, m.value,
                m.reference_low, m.reference_high, m.flag, m.unit,
                rpt.test_date, rpt.test_type
            FROM lab_test_results m
            JOIN lab_test_reports rpt ON m.report_id = rpt.id
            WHERE rpt.user_id = ? AND m.flag IS NOT NULL
            ORDER BY m.marker_name, rpt.test_date DESC
        """, (user_id,)).fetchall()
    except Exception:
        lab_flagged = []

    # Preload all mappings to do flexible matching in Python
    all_mappings = conn.execute(
        "SELECT * FROM biomarker_supplement_mappings"
    ).fetchall()

    def _process_flagged(result, name_key, ref_low_key, ref_high_key):
        biomarker_name = result[name_key]
        flag = result["flag"]

        # 'A' is the lab's "Abnormal" or "Critical" with no direction. Since
        # HUD-28 it reaches here from uploads, and a supplement for "high"
        # could be the wrong way round, so it suggests nothing.
        if flag == 'A':
            return
        mapping_flag = flag

        # Flexible matching: exact, case-insensitive, or substring
        mappings = _match_mappings(biomarker_name, mapping_flag, all_mappings)

        for mapping in mappings:
            ingredient_key = mapping["ingredient_key"]

            # Calculate priority based on how far out of range
            priority = _calculate_biomarker_priority(
                result["value"],
                result[ref_low_key],
                result[ref_high_key],
                flag,
            )

            trigger_info = {
                "biomarker": biomarker_name,
                "value": result["value"],
                "unit": result["unit"],
                "flag": flag,
                "reference_low": result[ref_low_key],
                "reference_high": result[ref_high_key],
                "test_date": result["test_date"],
            }

            if ingredient_key in recommendations:
                rec = recommendations[ingredient_key]
                rec["biomarker_triggers"].append(trigger_info)
                rec["priority"] = max(rec["priority"], priority)
            else:
                recommendations[ingredient_key] = {
                    "ingredient_key": ingredient_key,
                    "ingredient_name": mapping["ingredient_name"],
                    "category": mapping["category"],
                    "priority": priority,
                    "confidence": _evidence_to_confidence(mapping["evidence_level"]),
                    "reasoning": mapping["reasoning"],
                    "biomarker_triggers": [trigger_info],
                    "genetic_triggers": [],
                    "suggested_dose": mapping["suggested_dose"],
                    "suggested_form": mapping["suggested_form"],
                    "contraindications": [],
                }

    # Process blood test flagged results
    for result in flagged:
        _process_flagged(result, "biomarker_name", "reference_low", "reference_high")

    # Process lab test flagged results (urine/stool/sperm)
    for result in lab_flagged:
        _process_flagged(result, "marker_name", "reference_low", "reference_high")


def genetic_trigger(rsid: str, mapping: dict, call: Optional[tuple],
                    genome_present: bool, confirmed_ref: bool = False) -> Optional[dict]:
    """The trigger for one map entry from the person's call (genotype, ref,
    alt) or None for no row. Pure, so the allele rules are testable.

    Fires when the copies of the map's risk allele reach `min_copies`. The
    strand is resolved against the site; an ambiguous fit (A/T, C/G) or a
    no-call never fires. No row is homozygous reference only when the
    reads confirm the site (`confirmed_ref`), which fires only an entry
    whose risk allele is the reference; an unconfirmed absence never fires."""
    need = int(mapping.get("min_copies", 1))
    marker = {"risk_allele": mapping.get("risk_allele", ""),
              "risk_is_reference": mapping.get("risk_is_reference", False),
              "forward": mapping.get("forward", False)}
    if not marker["risk_allele"]:
        return None
    copies = marker_copies(marker, call, genome_present, confirmed_ref)
    if copies is None or copies < need:
        return None
    strand = ("reference" if call is None else
              risk_allele_copies(call[0], call[1], call[2], marker["risk_allele"], marker["forward"],
                                 merged=getattr(call, "merged", False))[1])
    return {
        "rsid": rsid,
        "gene": mapping["gene"],
        "genotype": call[0] if call else "0/0",
        "risk_allele": marker["risk_allele"],
        "copies": copies,
        "strand": strand,
    }


def _phase2_genetic_triggers(conn, user_id: str, recommendations: dict) -> None:
    """Check user's variants against gene-supplement associations."""

    rsids = sorted(GENE_SUPPLEMENT_MAP.keys())
    if not rsids:
        return

    calls = _fetch_calls(conn, user_id, rsids)
    present = _genome_present(conn, user_id)
    confirmed = _confirmed_reference(conn, user_id, [r for r in rsids if r not in calls])

    for rsid in rsids:
        mapping = GENE_SUPPLEMENT_MAP[rsid]
        trigger_info = genetic_trigger(rsid, mapping, calls.get(rsid), present, rsid in confirmed)
        if not trigger_info:
            continue

        ingredient_key = mapping["ingredient_key"]

        if ingredient_key in recommendations:
            rec = recommendations[ingredient_key]
            rec["genetic_triggers"].append(trigger_info)
            # Boost priority when both biomarker and genetic evidence exist
            if rec["biomarker_triggers"]:
                rec["priority"] = min(100, rec["priority"] + 15)
            rec["confidence"] = min(1.0, rec["confidence"] + 0.1)
        else:
            recommendations[ingredient_key] = {
                "ingredient_key": ingredient_key,
                "ingredient_name": mapping["ingredient_name"],
                "category": mapping["category"],
                "priority": 40,  # genetic-only starts lower
                "confidence": 0.5,
                "reasoning": mapping["reasoning"],
                "biomarker_triggers": [],
                "genetic_triggers": [trigger_info],
                "suggested_dose": mapping["suggested_dose"],
                "suggested_form": mapping["suggested_form"],
                "contraindications": [],
            }


def _phase3_merge_and_store(conn, user_id: str, recommendations: dict) -> int:
    """Deduplicate, check contraindications, attach products, and store."""

    if not recommendations:
        return 0

    # ================================================================
    # GENETIC CONDITION EXCLUSIONS
    # Check for genetic conditions that make certain supplements unnecessary
    # ================================================================
    detected_conditions = _detect_genetic_conditions(conn, user_id)
    excluded_supplements = set()
    exclusion_reasons = {}

    for condition in detected_conditions:
        for supp in condition["excluded_supplements"]:
            excluded_supplements.add(supp)
            exclusion_reasons[supp] = {
                "condition": condition["condition_name"],
                "reason": condition["exclude_reason"],
                "rsid": condition["rsid"],
                "genotype": condition["genotype"],
            }

    # Remove excluded supplements from recommendations
    if excluded_supplements:
        for supp_key in list(recommendations.keys()):
            if supp_key in excluded_supplements:
                print(f"[SupplementEngine] Excluding {supp_key} due to {exclusion_reasons[supp_key]['condition']}")
                del recommendations[supp_key]

        # Also delete any existing recommendations for excluded supplements
        for supp_key in excluded_supplements:
            conn.execute("""
                DELETE FROM supplement_recommendations
                WHERE user_id = ? AND ingredient_key = ?
            """, [user_id, supp_key])

    # Check for drug interactions via PharmGKB
    user_drugs = _get_user_drugs(conn, user_id)

    expires_at = (datetime.utcnow() + timedelta(days=30)).isoformat()
    count = 0

    for ingredient_key, rec in recommendations.items():
        # Check contraindications
        contraindications = _check_contraindications(ingredient_key, user_drugs)
        rec["contraindications"] = contraindications

        # Find matching products
        matching_products = _find_matching_products(conn, ingredient_key)

        # Select relevant scientific references
        references = _select_references(
            ingredient_key, rec["biomarker_triggers"], rec["genetic_triggers"]
        )

        try:
            conn.execute("""
                INSERT INTO supplement_recommendations
                (user_id, ingredient_key, ingredient_name, category,
                 priority, confidence, reasoning, biomarker_triggers,
                 genetic_triggers, suggested_dose, suggested_form,
                 contraindications, matching_products, "references", expires_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (user_id, ingredient_key) DO UPDATE SET
                    ingredient_name = EXCLUDED.ingredient_name,
                    category = EXCLUDED.category,
                    priority = EXCLUDED.priority,
                    confidence = EXCLUDED.confidence,
                    reasoning = EXCLUDED.reasoning,
                    biomarker_triggers = EXCLUDED.biomarker_triggers,
                    genetic_triggers = EXCLUDED.genetic_triggers,
                    suggested_dose = EXCLUDED.suggested_dose,
                    suggested_form = EXCLUDED.suggested_form,
                    contraindications = EXCLUDED.contraindications,
                    matching_products = EXCLUDED.matching_products,
                    "references" = EXCLUDED."references",
                    expires_at = EXCLUDED.expires_at,
                    created_at = CURRENT_TIMESTAMP
            """, (
                user_id,
                ingredient_key,
                rec["ingredient_name"],
                rec["category"],
                rec["priority"],
                rec["confidence"],
                rec["reasoning"],
                json.dumps(rec["biomarker_triggers"], default=str),
                json.dumps(rec["genetic_triggers"], default=str),
                rec["suggested_dose"],
                rec["suggested_form"],
                json.dumps(rec["contraindications"]),
                json.dumps(matching_products),
                json.dumps(references),
                expires_at,
            ))
            count += 1
        except Exception as e:
            from .secret_scrub import scrub_text
            print(f"Error storing recommendation for {ingredient_key}: {scrub_text(str(e))}")

    conn.commit()
    return count


def get_recommendations(
    user_id: str,
    category: Optional[str] = None,
    min_priority: Optional[int] = None,
    include_dismissed: bool = False,
) -> list[dict]:
    """Get supplement recommendations for a user.

    Args:
        user_id: User's email
        category: Optional category filter
        min_priority: Optional minimum priority threshold
        include_dismissed: Whether to include dismissed recommendations

    Returns:
        List of recommendation dictionaries
    """
    with get_db_context() as conn:
        query = """
            SELECT * FROM supplement_recommendations
            WHERE user_id = ?
        """
        params = [user_id]

        if not include_dismissed:
            query += " AND dismissed_at IS NULL"

        if category:
            query += " AND category = ?"
            params.append(category)

        if min_priority is not None:
            query += " AND priority >= ?"
            params.append(min_priority)

        query += " ORDER BY priority DESC, confidence DESC"

        rows = conn.execute(query, params).fetchall()

        results = []
        for row in rows:
            rec = dict(row)
            # Parse JSON fields
            for field in ("biomarker_triggers", "genetic_triggers", "contraindications", "matching_products", "references"):
                if rec.get(field) and isinstance(rec[field], str):
                    try:
                        rec[field] = json.loads(rec[field])
                    except (json.JSONDecodeError, TypeError):
                        rec[field] = []
            results.append(rec)

        return results


def get_recommendation_by_id(user_id: str, rec_id: int) -> Optional[dict]:
    """Get a single recommendation by ID."""
    with get_db_context() as conn:
        row = conn.execute("""
            SELECT * FROM supplement_recommendations
            WHERE id = ? AND user_id = ?
        """, (rec_id, user_id)).fetchone()

        if not row:
            return None

        rec = dict(row)
        for field in ("biomarker_triggers", "genetic_triggers", "contraindications", "matching_products"):
            if rec.get(field) and isinstance(rec[field], str):
                try:
                    rec[field] = json.loads(rec[field])
                except (json.JSONDecodeError, TypeError):
                    rec[field] = []
        return rec


def dismiss_recommendation(user_id: str, rec_id: int) -> bool:
    """Dismiss a recommendation."""
    with get_db_context() as conn:
        conn.execute("""
            UPDATE supplement_recommendations
            SET dismissed_at = CURRENT_TIMESTAMP
            WHERE id = ? AND user_id = ?
        """, (rec_id, user_id))
        conn.commit()
        return True


def undismiss_recommendation(user_id: str, rec_id: int) -> bool:
    """Restore a dismissed recommendation."""
    with get_db_context() as conn:
        conn.execute("""
            UPDATE supplement_recommendations
            SET dismissed_at = NULL
            WHERE id = ? AND user_id = ?
        """, (rec_id, user_id))
        conn.commit()
        return True


def get_summary(user_id: str) -> dict:
    """Get summary statistics for supplement recommendations."""
    with get_db_context() as conn:
        total = conn.execute("""
            SELECT COUNT(*) FROM supplement_recommendations
            WHERE user_id = ? AND dismissed_at IS NULL
        """, (user_id,)).scalar(0)

        high_priority = conn.execute("""
            SELECT COUNT(*) FROM supplement_recommendations
            WHERE user_id = ? AND dismissed_at IS NULL AND priority >= 70
        """, (user_id,)).scalar(0)

        categories = conn.execute("""
            SELECT category, COUNT(*) as count
            FROM supplement_recommendations
            WHERE user_id = ? AND dismissed_at IS NULL
            GROUP BY category
            ORDER BY count DESC
        """, (user_id,)).fetchall()

        dismissed = conn.execute("""
            SELECT COUNT(*) FROM supplement_recommendations
            WHERE user_id = ? AND dismissed_at IS NOT NULL
        """, (user_id,)).scalar(0)

        biomarker_driven = conn.execute("""
            SELECT COUNT(*) FROM supplement_recommendations
            WHERE user_id = ? AND dismissed_at IS NULL
              AND biomarker_triggers IS NOT NULL AND biomarker_triggers != '[]'
        """, (user_id,)).scalar(0)

        genetic_driven = conn.execute("""
            SELECT COUNT(*) FROM supplement_recommendations
            WHERE user_id = ? AND dismissed_at IS NULL
              AND genetic_triggers IS NOT NULL AND genetic_triggers != '[]'
        """, (user_id,)).scalar(0)

        return {
            "total_recommendations": total,
            "high_priority": high_priority,
            "dismissed": dismissed,
            "biomarker_driven": biomarker_driven,
            "genetic_driven": genetic_driven,
            "categories": [{"category": r["category"], "count": r["count"]} for r in categories],
            "data_sources": ["NIH DSLD", "openFDA", "PharmGKB"],
        }


def search_products(ingredient: str, limit: int = 20) -> list[dict]:
    """Search cached supplement products by ingredient."""
    with get_db_context() as conn:
        ingredient_key = ingredient.lower().strip().replace("-", "_").replace(" ", "_")

        products = conn.execute("""
            SELECT sp.* FROM supplement_products sp
            JOIN supplement_ingredient_index sii ON sp.id = sii.product_id
            WHERE sii.ingredient_key = ?
            LIMIT ?
        """, (ingredient_key, limit)).fetchall()

        if not products:
            # Fallback to name search
            products = conn.execute("""
                SELECT * FROM supplement_products
                WHERE LOWER(name) LIKE ?
                LIMIT ?
            """, (f"%{ingredient.lower()}%", limit)).fetchall()

        results = []
        for p in products:
            product = dict(p)
            if product.get("ingredients_json") and isinstance(product["ingredients_json"], str):
                try:
                    product["ingredients"] = json.loads(product["ingredients_json"])
                except (json.JSONDecodeError, TypeError):
                    product["ingredients"] = []
            del product["ingredients_json"]
            results.append(product)

        return results


# ============================================================================
# HELPER FUNCTIONS
# ============================================================================


def _ensure_biomarker_mappings() -> None:
    """Seed biomarker_supplement_mappings if empty or incomplete. A failure
    here leaves the existing mappings to work with."""
    try:
        with get_db_context() as conn:
            count = conn.execute("SELECT COUNT(*) FROM biomarker_supplement_mappings").scalar(0)
    except Exception as e:  # noqa: BLE001
        logger.warning("supplements: mappings count failed: %s", type(e).__name__)
        return

    # _EXPECTED_MAPPINGS is updated when new mappings are added below.
    # Re-seed if the table has fewer rows than expected (e.g. after expansion).
    _EXPECTED_MAPPINGS = 70
    if count >= _EXPECTED_MAPPINGS:
        return

    mappings = [
        # (biomarker_name, flag_direction, ingredient_key, ingredient_name, category, suggested_dose, suggested_form, reasoning, evidence_level)

        # === Vitamins & Minerals — low values ===
        ("Vitamin D", "L", "vitamin_d3", "Vitamin D3 (Cholecalciferol)", "Vitamins & Minerals", "1000-5000 IU daily", "Cholecalciferol (D3)", "Low vitamin D is associated with bone loss, immune dysfunction, and fatigue.", "strong"),
        ("25-Hydroxyvitamin D", "L", "vitamin_d3", "Vitamin D3 (Cholecalciferol)", "Vitamins & Minerals", "1000-5000 IU daily", "Cholecalciferol (D3)", "Low 25(OH)D indicates vitamin D deficiency.", "strong"),
        ("Vitamin B12", "L", "methylcobalamin", "Methylcobalamin (B12)", "Vitamins & Minerals", "1000-2000 mcg daily", "Methylcobalamin (sublingual preferred)", "Low B12 can cause fatigue, neurological symptoms, and macrocytic anemia.", "strong"),
        ("Folate", "L", "methylfolate", "L-Methylfolate (5-MTHF)", "Vitamins & Minerals", "400-800 mcg daily", "L-Methylfolate (5-MTHF)", "Low folate impairs methylation and DNA synthesis.", "strong"),
        ("Folic Acid", "L", "methylfolate", "L-Methylfolate (5-MTHF)", "Vitamins & Minerals", "400-800 mcg daily", "L-Methylfolate (5-MTHF)", "Low folate status; methylfolate is preferred over folic acid.", "strong"),
        ("Iron", "L", "iron", "Iron", "Vitamins & Minerals", "18-27 mg daily", "Iron bisglycinate (better tolerated)", "Low iron can cause anemia, fatigue, and impaired cognition.", "strong"),
        ("Ferritin", "L", "iron", "Iron", "Vitamins & Minerals", "18-27 mg daily", "Iron bisglycinate (better tolerated)", "Low ferritin reflects depleted iron stores.", "strong"),
        ("Magnesium", "L", "magnesium", "Magnesium", "Vitamins & Minerals", "200-400 mg daily", "Magnesium glycinate or citrate", "Low magnesium is linked to muscle cramps, poor sleep, and cardiovascular issues.", "moderate"),
        ("Zinc", "L", "zinc", "Zinc", "Vitamins & Minerals", "15-30 mg daily", "Zinc picolinate or zinc glycinate", "Low zinc impairs immune function, wound healing, and taste/smell.", "moderate"),
        ("Calcium", "L", "calcium", "Calcium", "Vitamins & Minerals", "500-1000 mg daily (in divided doses)", "Calcium citrate (better absorption)", "Low calcium risks bone density loss.", "moderate"),
        ("Copper", "L", "copper", "Copper", "Vitamins & Minerals", "1-2 mg daily", "Copper bisglycinate", "Low copper can impair iron metabolism and connective tissue health.", "moderate"),

        # === Lipids — high values ===
        ("LDL Cholesterol", "H", "omega_3", "Omega-3 Fatty Acids (EPA/DHA)", "Lipids", "1000-2000 mg EPA+DHA daily", "Fish oil or algae oil", "Omega-3 fatty acids can help reduce LDL cholesterol and triglycerides.", "strong"),
        ("Triglycerides", "H", "omega_3", "Omega-3 Fatty Acids (EPA/DHA)", "Lipids", "2000-4000 mg EPA+DHA daily", "High-EPA fish oil concentrate", "High-dose omega-3 significantly reduces triglycerides by 15-30%.", "strong"),
        ("Total Cholesterol", "H", "omega_3", "Omega-3 Fatty Acids (EPA/DHA)", "Lipids", "1000-2000 mg EPA+DHA daily", "Fish oil or algae oil", "Omega-3 may help improve lipid profile.", "moderate"),
        ("Apolipoprotein B", "H", "omega_3", "Omega-3 Fatty Acids (EPA/DHA)", "Lipids", "1000-2000 mg EPA+DHA daily", "Fish oil or algae oil", "Elevated ApoB reflects high atherogenic particle count; omega-3 may help.", "moderate"),
        ("Non-HDL Cholesterol", "H", "omega_3", "Omega-3 Fatty Acids (EPA/DHA)", "Lipids", "1000-2000 mg EPA+DHA daily", "Fish oil or algae oil", "Elevated non-HDL cholesterol indicates cardiovascular risk; omega-3 may help.", "moderate"),
        ("HDL Cholesterol", "L", "omega_3", "Omega-3 Fatty Acids (EPA/DHA)", "Lipids", "1000-2000 mg EPA+DHA daily", "Fish oil or algae oil", "Low HDL is a cardiovascular risk factor; omega-3 can modestly raise HDL.", "moderate"),

        # === Inflammation ===
        ("hs-CRP", "H", "omega_3", "Omega-3 Fatty Acids (EPA/DHA)", "Inflammation", "2000-3000 mg EPA+DHA daily", "High-EPA fish oil", "Omega-3 fatty acids have anti-inflammatory properties.", "moderate"),
        ("hs-CRP", "H", "curcumin", "Curcumin (Turmeric Extract)", "Inflammation", "500-1000 mg daily", "Curcumin with piperine or liposomal form", "Curcumin has demonstrated anti-inflammatory effects in clinical trials.", "moderate"),
        ("CRP", "H", "omega_3", "Omega-3 Fatty Acids (EPA/DHA)", "Inflammation", "2000-3000 mg EPA+DHA daily", "High-EPA fish oil", "Elevated CRP indicates inflammation; omega-3 helps modulate inflammatory pathways.", "moderate"),
        ("CRP", "H", "curcumin", "Curcumin (Turmeric Extract)", "Inflammation", "500-1000 mg daily", "Curcumin with piperine or liposomal form", "Curcumin reduces inflammatory markers including CRP.", "moderate"),

        # === Thyroid ===
        ("TSH", "H", "selenium", "Selenium", "Thyroid", "100-200 mcg daily", "Selenomethionine", "High TSH suggests hypothyroidism. Selenium supports thyroid hormone conversion.", "moderate"),
        ("TSH", "H", "iodine", "Iodine", "Thyroid", "150-300 mcg daily", "Potassium iodide", "Iodine is essential for thyroid hormone synthesis.", "moderate"),
        ("TSH", "L", "selenium", "Selenium", "Thyroid", "100-200 mcg daily", "Selenomethionine", "Low TSH may indicate hyperthyroidism. Selenium supports thyroid regulation.", "low"),

        # === Metabolic ===
        ("HbA1c", "H", "berberine", "Berberine", "Metabolic", "500 mg 2-3 times daily", "Berberine HCl", "Berberine has demonstrated blood glucose-lowering effects.", "moderate"),
        ("HbA1c", "H", "chromium", "Chromium", "Metabolic", "200-1000 mcg daily", "Chromium picolinate", "Chromium enhances insulin sensitivity.", "moderate"),
        ("Glucose", "H", "berberine", "Berberine", "Metabolic", "500 mg 2-3 times daily", "Berberine HCl", "Elevated fasting glucose may respond to berberine supplementation.", "moderate"),
        ("Glucose", "H", "chromium", "Chromium", "Metabolic", "200-1000 mcg daily", "Chromium picolinate", "Chromium may improve glucose metabolism.", "low"),

        # === Liver ===
        ("Bilirubin", "H", "milk_thistle", "Milk Thistle (Silymarin)", "Liver", "200-400 mg daily", "Standardized silymarin extract (70-80%)", "Elevated bilirubin may indicate liver stress. Silymarin supports hepatocyte function and has hepatoprotective properties.", "moderate"),
        ("ALT", "H", "milk_thistle", "Milk Thistle (Silymarin)", "Liver", "200-400 mg daily", "Standardized silymarin extract (70-80%)", "Elevated ALT indicates liver cell damage. Milk thistle has hepatoprotective and antioxidant effects.", "moderate"),
        ("ALT", "H", "nac", "N-Acetyl Cysteine (NAC)", "Liver", "600-1200 mg daily", "NAC capsules", "NAC is a precursor to glutathione, the liver's primary antioxidant. Supports liver detoxification.", "moderate"),
        ("GGT", "H", "milk_thistle", "Milk Thistle (Silymarin)", "Liver", "200-400 mg daily", "Standardized silymarin extract (70-80%)", "Elevated GGT suggests liver stress or bile duct issues. Silymarin supports liver health.", "moderate"),
        ("GGT", "H", "nac", "N-Acetyl Cysteine (NAC)", "Liver", "600-1200 mg daily", "NAC capsules", "NAC supports glutathione production, aiding liver detoxification when GGT is elevated.", "moderate"),
        ("ALP", "H", "vitamin_d3", "Vitamin D3 (Cholecalciferol)", "Liver", "1000-2000 IU daily", "Cholecalciferol (D3)", "Elevated ALP can relate to bone metabolism; adequate vitamin D supports bone health.", "low"),
        ("Albumin", "L", "protein_support", "Protein / Amino Acids", "Liver", "Consider dietary protein increase", "Whey protein or essential amino acids", "Low albumin may indicate inadequate protein intake or liver impairment. Ensuring adequate protein supports albumin synthesis.", "low"),
        ("Total Protein", "L", "protein_support", "Protein / Amino Acids", "Liver", "Consider dietary protein increase", "Whey protein or essential amino acids", "Low total protein may reflect insufficient dietary protein or chronic illness. Adequate protein intake supports recovery.", "low"),

        # === Kidney ===
        ("eGFR", "L", "omega_3", "Omega-3 Fatty Acids (EPA/DHA)", "Kidney", "1000-2000 mg EPA+DHA daily", "Fish oil or algae oil", "Mildly reduced eGFR may benefit from omega-3's anti-inflammatory and renal-protective effects.", "low"),
        ("eGFR", "L", "coq10", "Coenzyme Q10 (CoQ10)", "Kidney", "100-200 mg daily", "Ubiquinol (reduced form)", "CoQ10 has antioxidant properties that may support kidney function in mild renal impairment.", "low"),
        ("Uric Acid", "H", "vitamin_c", "Vitamin C", "Kidney", "500-1000 mg daily", "Ascorbic acid or buffered vitamin C", "Vitamin C promotes uric acid excretion and may help reduce elevated levels.", "moderate"),
        ("Creatinine", "H", "omega_3", "Omega-3 Fatty Acids (EPA/DHA)", "Kidney", "1000-2000 mg EPA+DHA daily", "Fish oil or algae oil", "Elevated creatinine with reduced eGFR may benefit from omega-3's renal-protective effects.", "low"),

        # === Hormones ===
        ("Testosterone", "L", "zinc", "Zinc", "Hormones", "15-30 mg daily", "Zinc picolinate", "Zinc is essential for testosterone synthesis. Deficiency is associated with low testosterone.", "moderate"),
        ("Testosterone", "L", "vitamin_d3", "Vitamin D3 (Cholecalciferol)", "Hormones", "2000-5000 IU daily", "Cholecalciferol (D3)", "Vitamin D status is positively associated with testosterone levels.", "moderate"),
        ("Testosterone", "L", "magnesium", "Magnesium", "Hormones", "200-400 mg daily", "Magnesium glycinate", "Magnesium supports testosterone production, especially in physically active individuals.", "moderate"),
        ("Free Testosterone", "L", "zinc", "Zinc", "Hormones", "15-30 mg daily", "Zinc picolinate", "Zinc supports free testosterone levels by inhibiting aromatase enzyme.", "moderate"),
        ("SHBG", "H", "magnesium", "Magnesium", "Hormones", "200-400 mg daily", "Magnesium glycinate", "High SHBG reduces free testosterone. Magnesium may help modulate SHBG levels.", "low"),

        # === Haematology ===
        ("Haemoglobin", "L", "iron", "Iron", "Vitamins & Minerals", "18-27 mg daily", "Iron bisglycinate", "Low haemoglobin indicates anemia; iron supplementation addresses iron-deficiency anemia.", "strong"),
        ("MCV", "H", "methylcobalamin", "Methylcobalamin (B12)", "Vitamins & Minerals", "1000-2000 mcg daily", "Methylcobalamin (sublingual)", "High MCV (macrocytosis) often indicates B12 or folate deficiency.", "moderate"),
        ("MCV", "H", "methylfolate", "L-Methylfolate (5-MTHF)", "Vitamins & Minerals", "400-800 mcg daily", "L-Methylfolate", "High MCV can result from folate deficiency; methylfolate supports red blood cell maturation.", "moderate"),

        # === Urine-driven ===
        ("Microalbumin", "H", "omega_3", "Omega-3 Fatty Acids (EPA/DHA)", "Kidney", "1000-2000 mg EPA+DHA daily", "Fish oil or algae oil", "Elevated microalbumin indicates early kidney damage; omega-3 has renal-protective effects.", "moderate"),
        ("Microalbumin", "H", "coq10", "Coenzyme Q10 (CoQ10)", "Kidney", "100-200 mg daily", "Ubiquinol (reduced form)", "Elevated microalbumin suggests kidney stress; CoQ10 has antioxidant properties that may support kidney function.", "low"),
        ("Albumin:Creatinine Ratio", "H", "omega_3", "Omega-3 Fatty Acids (EPA/DHA)", "Kidney", "1000-2000 mg EPA+DHA daily", "Fish oil or algae oil", "Elevated ACR indicates renal protein loss; omega-3 fatty acids may offer renal protection.", "moderate"),
        ("Protein", "H", "omega_3", "Omega-3 Fatty Acids (EPA/DHA)", "Kidney", "1000-2000 mg EPA+DHA daily", "Fish oil or algae oil", "Proteinuria indicates renal stress; omega-3 may support kidney health.", "low"),

        # === Stool-driven ===
        ("Calprotectin", "H", "omega_3", "Omega-3 Fatty Acids (EPA/DHA)", "Gut Health", "2000-3000 mg EPA+DHA daily", "High-EPA fish oil", "Elevated calprotectin indicates intestinal inflammation; omega-3 has anti-inflammatory properties.", "moderate"),
        ("Calprotectin", "H", "curcumin", "Curcumin (Turmeric Extract)", "Gut Health", "500-1000 mg daily", "Curcumin with piperine or liposomal form", "Elevated calprotectin reflects gut inflammation; curcumin has demonstrated anti-inflammatory effects in IBD trials.", "moderate"),
        ("Elastase", "L", "digestive_enzymes", "Digestive Enzymes", "Gut Health", "1-2 capsules with meals", "Pancreatic enzyme complex (lipase, protease, amylase)", "Low elastase indicates pancreatic exocrine insufficiency; enzyme supplementation aids nutrient absorption.", "strong"),
        ("Zonulin", "H", "l_glutamine", "L-Glutamine", "Gut Health", "5-10 g daily", "L-Glutamine powder", "Elevated zonulin indicates increased intestinal permeability; L-glutamine supports gut barrier integrity.", "moderate"),
        ("Lactoferrin", "H", "probiotics", "Probiotics", "Gut Health", "10-50 billion CFU daily", "Multi-strain probiotic with Lactobacillus and Bifidobacterium", "Elevated lactoferrin indicates gut inflammation; probiotics may help restore microbial balance.", "moderate"),
        ("Lactoferrin", "H", "omega_3", "Omega-3 Fatty Acids (EPA/DHA)", "Gut Health", "2000-3000 mg EPA+DHA daily", "High-EPA fish oil", "Elevated lactoferrin reflects gut inflammation; omega-3 has anti-inflammatory effects.", "moderate"),

        # === Sperm-driven ===
        ("Sperm Concentration", "L", "zinc", "Zinc", "Reproductive Health", "15-30 mg daily", "Zinc picolinate", "Low sperm concentration may respond to zinc supplementation; zinc is essential for spermatogenesis.", "moderate"),
        ("Sperm Concentration", "L", "coq10", "Coenzyme Q10 (CoQ10)", "Reproductive Health", "200-300 mg daily", "Ubiquinol (reduced form)", "Low sperm concentration may benefit from CoQ10; it supports mitochondrial function in sperm cells.", "moderate"),
        ("Sperm Concentration", "L", "folate", "Folate (5-MTHF)", "Reproductive Health", "400-800 mcg daily", "L-Methylfolate", "Low sperm count is associated with folate deficiency; folate supports DNA synthesis during spermatogenesis.", "moderate"),
        ("Sperm Concentration", "L", "vitamin_d3", "Vitamin D3 (Cholecalciferol)", "Reproductive Health", "2000-5000 IU daily", "Cholecalciferol (D3)", "Vitamin D receptors are present in sperm; adequate D levels support sperm production.", "moderate"),
        ("Total Motility", "L", "coq10", "Coenzyme Q10 (CoQ10)", "Reproductive Health", "200-300 mg daily", "Ubiquinol (reduced form)", "Low motility may respond to CoQ10; it provides energy for sperm movement.", "moderate"),
        ("Total Motility", "L", "l_carnitine", "L-Carnitine", "Reproductive Health", "2-3 g daily", "L-Carnitine or Acetyl-L-Carnitine", "L-Carnitine supports fatty acid transport in sperm mitochondria, improving motility.", "moderate"),
        ("Total Motility", "L", "omega_3", "Omega-3 Fatty Acids (EPA/DHA)", "Reproductive Health", "1000-2000 mg EPA+DHA daily", "Fish oil", "Omega-3 fatty acids improve sperm membrane fluidity and motility.", "moderate"),
        ("Normal Morphology", "L", "vitamin_c", "Vitamin C", "Reproductive Health", "500-1000 mg daily", "Ascorbic acid", "Vitamin C protects sperm DNA from oxidative damage, supporting normal morphology.", "moderate"),
        ("Normal Morphology", "L", "vitamin_e", "Vitamin E", "Reproductive Health", "200-400 IU daily", "Mixed tocopherols", "Vitamin E is a potent antioxidant that protects sperm membranes from oxidative damage.", "moderate"),
        ("Normal Morphology", "L", "selenium", "Selenium", "Reproductive Health", "100-200 mcg daily", "Selenomethionine", "Selenium is essential for sperm morphology and protects against oxidative damage.", "moderate"),
        ("Normal Morphology", "L", "zinc", "Zinc", "Reproductive Health", "15-30 mg daily", "Zinc picolinate", "Zinc supports normal sperm morphology and is concentrated in seminal fluid.", "moderate"),
        ("Vitality", "L", "coq10", "Coenzyme Q10 (CoQ10)", "Reproductive Health", "200-300 mg daily", "Ubiquinol (reduced form)", "Low vitality may benefit from CoQ10; it supports sperm cell energy production.", "moderate"),
        ("Vitality", "L", "vitamin_e", "Vitamin E", "Reproductive Health", "200-400 IU daily", "Mixed tocopherols", "Vitamin E protects sperm viability by reducing oxidative stress.", "moderate"),
        ("Volume", "L", "zinc", "Zinc", "Reproductive Health", "15-30 mg daily", "Zinc picolinate", "Low semen volume may respond to zinc; zinc is concentrated in prostatic fluid.", "moderate"),
    ]

    # Reference data, seeded once from a person's request: on its own
    # connection, since hh_app has no write on a shared table (HUD-438).
    from . import db_context
    try:
        with db_context.cross_user("supplements.seed_mappings"), get_db_context() as seeding:
            for m in mappings:
                seeding.execute("""
                    INSERT INTO biomarker_supplement_mappings
                    (biomarker_name, flag_direction, ingredient_key, ingredient_name,
                     category, suggested_dose, suggested_form, reasoning, evidence_level)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (biomarker_name, flag_direction, ingredient_key) DO NOTHING
                """, m)
            seeding.commit()
    except Exception as e:  # noqa: BLE001
        logger.warning("supplements: mappings seed failed: %s", type(e).__name__)


def _match_mappings(biomarker_name: str, flag: str, all_mappings: list) -> list:
    """Flexibly match a biomarker name to supplement mappings.

    Tries exact match, case-insensitive, then substring containment
    to handle naming variations like 'Vitamin B12 (Active)' vs 'Vitamin B12'.
    """
    name_lower = biomarker_name.lower().strip()
    matches = []

    for m in all_mappings:
        if m["flag_direction"] != flag:
            continue
        mapping_name = m["biomarker_name"].lower().strip()

        # Exact case-insensitive match
        if name_lower == mapping_name:
            matches.append(m)
        # Biomarker name contains the mapping name (e.g. "Vitamin B12 (Active)" contains "Vitamin B12")
        elif mapping_name in name_lower:
            matches.append(m)
        # Mapping name contains the biomarker name
        elif name_lower in mapping_name:
            matches.append(m)

    return matches


def _calculate_biomarker_priority(
    value: Optional[float],
    ref_low: Optional[float],
    ref_high: Optional[float],
    flag: str,
) -> int:
    """Calculate priority score (0-100) based on how far out of range."""
    if value is None:
        return 50

    if flag == "H" and ref_high is not None and ref_high > 0:
        deviation = (value - ref_high) / ref_high
    elif flag == "L" and ref_low is not None and ref_low > 0:
        deviation = (ref_low - value) / ref_low
    else:
        return 50

    # Map deviation to priority: 0-10% -> 50-60, 10-30% -> 60-80, 30%+ -> 80-100
    if deviation <= 0.1:
        return 50 + int(deviation * 100)
    elif deviation <= 0.3:
        return 60 + int((deviation - 0.1) * 100)
    else:
        return min(100, 80 + int((deviation - 0.3) * 66))


def _evidence_to_confidence(evidence_level: Optional[str]) -> float:
    """Convert evidence level string to confidence score."""
    levels = {
        "strong": 0.8,
        "moderate": 0.6,
        "low": 0.4,
        "preliminary": 0.3,
    }
    return levels.get((evidence_level or "").lower(), 0.5)


def _get_user_drugs(conn, user_id: str) -> list[str]:
    """Medications the person has recorded: health_notes rows typed
    'medication' (title and content, lowercased, for the substring match
    in _check_contraindications).

    Never inferred from carried variants. The old query listed every drug
    with a dosage annotation at any carried rsID as if it were being
    taken; carrying a CYP2C19 allele says nothing about whether clopidogrel
    is prescribed. There is no medications table; when nothing is on
    record the interaction check has nothing to check, and says so."""
    try:
        rows = conn.execute("""
            SELECT n.title, n.content
            FROM health_notes n
            WHERE n.user_id = ? AND n.note_type = 'medication'
        """, (user_id,)).fetchall()
    except Exception:
        logger.exception("medication lookup failed for user %s", user_id)
        return []
    drugs = []
    for r in rows:
        for text in (r["title"], r["content"]):
            if text and text.strip():
                drugs.append(text.strip().lower())
    if not drugs:
        print("[SupplementEngine] no medications on record; drug-interaction check has nothing to check")
    return drugs


def _check_contraindications(ingredient_key: str, user_drugs: list[str]) -> list[dict]:
    """Check for supplement-drug interactions."""
    contraindications = []
    interacting_drugs = SUPPLEMENT_DRUG_INTERACTIONS.get(ingredient_key, [])

    for drug in interacting_drugs:
        for user_drug in user_drugs:
            if drug.lower() in user_drug.lower() or user_drug.lower() in drug.lower():
                contraindications.append({
                    "type": "drug_interaction",
                    "drug": drug,
                    "severity": "warning",
                    "message": f"Potential interaction between {ingredient_key.replace('_', ' ')} and {drug}. Consult your healthcare provider.",
                })

    return contraindications


def _select_references(ingredient_key: str, biomarker_triggers: list, genetic_triggers: list, max_refs: int = 10) -> list:
    """Select and rank references by relevance to the user's triggers."""
    all_refs = SUPPLEMENT_REFERENCES.get(ingredient_key, [])
    if not all_refs:
        return []

    # Build relevance context from triggers
    context_tags = set()
    for t in biomarker_triggers:
        context_tags.add(t.get("biomarker", "").lower().replace(" ", "_"))
        if t.get("flag") == "L":
            context_tags.add("deficiency")
        elif t.get("flag") == "H":
            context_tags.add("elevated")
    for t in genetic_triggers:
        context_tags.add(t.get("gene", "").lower())
        context_tags.add(t.get("rsid", "").lower())

    # Score each reference
    scored = []
    for ref in all_refs:
        score = sum(1 for tag in ref.get("relevance_tags", []) if tag in context_tags)
        scored.append((score, ref))

    # Sort: highest relevance first, then by original order
    scored.sort(key=lambda x: -x[0])
    return [ref for _, ref in scored[:max_refs]]


def _find_matching_products(conn, ingredient_key: str, limit: int = 5) -> list[dict]:
    """Find matching products from the supplement product catalog."""
    try:
        products = conn.execute("""
            SELECT sp.id, sp.name, sp.brand, sp.source, sp.serving_size, sp.warnings
            FROM supplement_products sp
            JOIN supplement_ingredient_index sii ON sp.id = sii.product_id
            WHERE sii.ingredient_key = ?
            LIMIT ?
        """, (ingredient_key, limit)).fetchall()

        return [dict(p) for p in products]
    except Exception:
        return []
