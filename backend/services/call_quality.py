"""Whether one variant call is good enough to drive a result (HUD-322).

The geneticist's policy (HUD-322, with the answers to the edge cases given
the same day, Oct 19 2026):

  excluded   DP < 10, GQ < 20, the bundle's call_confidence 'low', or an
             imputed call. Never drives a flag, a finding or an insight;
             shown only on the variant page, as "low-confidence call,
             unconfirmed". Not a covered site.
  demoted    DP 10-14, call_confidence 'medium', a het with allele balance
             outside 0.25-0.75, or a hom-alt with allele balance under
             0.90: one evidence tier lower, confidence capped at
             preliminary, and never an insight's sole support.
  capped     a rare homozygous call, or a call in the MHC, KIR or a
             segmental-duplication gene: confidence capped at preliminary.
             No demotion of its own, and flags never stack below one tier.
  ok         everything else.

Separately, any rare (< 1%) P/LP call is "unconfirmed; needs clinical
confirmation", whatever its tier. Rare means the gnomAD grpmax AF is under
1%; a call with no population frequency on record counts as rare for these
rules, and its label says "no population frequency on record", never
"rare".

A field that is missing does not count against a call: a VCF without DP
or GQ, a VCF without the bundle's confidence. A genotyping-chip row has no
depth at all and has its own gate (clinvar_rules, spec §4.6); this module
is for sequenced calls.

Also here: the regions where a negative is never stated (a 0/0 block in
SMN1 or PMS2 can be the paralog's reads), from
backend/data/low_mappability_regions.tsv.

Pure: no database.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

MIN_DRIVE_DEPTH = 10
MIN_GQ = 20
REDUCED_DEPTH_MAX = 14          # DP 10-14 is demoted
COVERED_DEPTH = 20              # a call counts as covered only at DP >= 20 and GQ >= 20
AB_HET = (0.25, 0.75)
AB_HOM_MIN = 0.90
RARE_AF = 0.01

EXCLUDED, DEMOTED, CAPPED, OK = "excluded", "demoted", "capped", "ok"
LOW_CONFIDENCE_LABEL = "low-confidence call, unconfirmed"
UNCONFIRMED_LABEL = "unconfirmed; needs clinical confirmation"
NO_AF_NOTE = "no population frequency on record"

REGIONS_FILE = Path(__file__).resolve().parent.parent / "data" / "low_mappability_regions.tsv"
# KIR genes Ensembl places only on alternate haplotype contigs: matched by symbol.
ALT_ONLY_SYMBOLS = frozenset({"KIR2DL2", "KIR2DL5A", "KIR2DL5B", "KIR2DS1", "KIR2DS2", "KIR2DS3",
                              "KIR2DS5", "KIR3DS1"})
# Region kinds matched by position alone: the MHC as a whole (HLA genes match by "HLA-" prefix,
# the other MHC paralogs are mhcgene rows), the LPA KIV-2 repeat and the duplicated exons of
# CHEK2, PKD1 and NEB (the rest of those genes reads well).
POSITION_ONLY_KINDS = frozenset({"mhc", "kiv2", "dupexons"})
_TIER_DOWN = {"T1": "T2", "T2": "T3", "T3": "T3"}


def _chrom(c) -> str:
    c = str(c or "").strip()
    return c if c.startswith("chr") else f"chr{c}"


@lru_cache(maxsize=1)
def _regions() -> tuple[dict, frozenset]:
    by: dict[str, list[tuple[int, int, str]]] = {}
    names: set[str] = set(ALT_ONLY_SYMBOLS)
    for line in REGIONS_FILE.read_text().splitlines():
        if not line or line.startswith("#") or line.startswith("chrom\t"):
            continue
        c, s, e, name, kind, _src = line.split("\t")
        by.setdefault(c, []).append((int(s), int(e), name))
        if kind not in POSITION_ONLY_KINDS:
            names.add(name.upper())
    for c in by:
        by[c].sort()
    return by, frozenset(names)


def low_mappability(chrom: Optional[str] = None, pos: Optional[int] = None,
                    gene: Optional[str] = None) -> Optional[str]:
    """The region's name (MHC, PMS2, ...) when the site or gene is in one."""
    by, names = _regions()
    for g in str(gene or "").replace(",", ";").replace("|", ";").split(";"):
        g = g.strip().upper()
        if g and (g in names or g.startswith("HLA-")):
            return g
    if chrom is None or pos is None:
        return None
    try:
        p = int(pos)
    except (TypeError, ValueError):
        return None
    for s_, e_, name in by.get(_chrom(chrom)) or ():
        if s_ <= p <= e_:
            return name
    return None


def is_rare(af: Optional[float]) -> bool:
    """Rare for these rules: grpmax AF under 1%, or none on record."""
    return af is None or af < RARE_AF


def _num(v) -> Optional[float]:
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def assess(call: dict[str, Any]) -> dict[str, Any]:
    """One sequenced call → {grade, flags, label, unconfirmed, covered}.

    `call` keys (all optional): depth, genotype_quality (or gq), zygosity,
    call_confidence, call_origin, allele_balance, chrom, pos, gene, rsid,
    popmax_af (gnomAD grpmax; None when not on record), pathogenic, assay.
    """
    depth = _num(call.get("depth"))
    gq = _num(call.get("genotype_quality", call.get("gq")))
    conf = str(call.get("call_confidence") or "").lower() or None
    origin = str(call.get("call_origin") or "").lower() or None
    zyg = str(call.get("zygosity") or "").lower()
    ab = _num(call.get("allele_balance"))
    af = _num(call.get("popmax_af"))
    flags: list[str] = []
    out: dict[str, Any] = {"grade": OK, "flags": flags, "label": None, "unconfirmed": False, "covered": True}

    if call.get("assay") == "array":
        return out

    reasons = []
    if depth is not None and depth < MIN_DRIVE_DEPTH:
        reasons.append(f"depth {int(depth)}")
    if gq is not None and gq < MIN_GQ:
        reasons.append(f"GQ {int(gq)}")
    if conf == "low":
        reasons.append("the bundle rates the call low confidence")
    if origin == "imputed":
        reasons.append("imputed, not observed")
    if reasons:
        out.update(grade=EXCLUDED, label=f"{LOW_CONFIDENCE_LABEL} ({', '.join(reasons)})", covered=False)
        flags.append("excluded")
        return out

    demote = []
    if depth is not None and depth <= REDUCED_DEPTH_MAX:
        demote.append(f"depth {int(depth)}")
    if conf == "medium":
        demote.append("the bundle rates the call medium confidence")
    if ab is not None:
        if zyg in ("heterozygous", "het") and not (AB_HET[0] <= ab <= AB_HET[1]):
            demote.append(f"allele balance {ab:.2f}")
        elif zyg in ("homozygous_alt", "hom_alt") and ab < AB_HOM_MIN:
            demote.append(f"allele balance {ab:.2f}")
    cap = []
    region = low_mappability(call.get("chrom"), call.get("pos"), call.get("gene"))
    if region:
        cap.append(f"in {region}, a low-mappability region")
        flags.append("low_mappability")
    # Rare homozygous needs evidence of rarity: a known AF under 1%, or no
    # rsID at all (a site dbSNP never saw). A common SNP whose frequency
    # just isn't cached is not capped (geneticist review). The P/LP
    # "unconfirmed" label below still reads a missing AF as rare.
    no_rsid = not str(call.get("rsid") or "").lower().startswith("rs")
    if zyg in ("homozygous_alt", "hom_alt") and ((af is not None and af < RARE_AF) or (af is None and no_rsid)):
        cap.append("rare homozygous call" if af is not None else f"homozygous call, {NO_AF_NOTE}")
        flags.append("rare_homozygous")
    if demote:
        flags.append("demoted")
        out.update(grade=DEMOTED)
    elif cap:
        out.update(grade=CAPPED)
    if demote or cap:
        out["label"] = "low confidence (" + "; ".join(demote + cap) + ")"
    if call.get("pathogenic") and is_rare(af):
        out["unconfirmed"] = True
        flags.append("unconfirmed")
        note = UNCONFIRMED_LABEL + (f" ({NO_AF_NOTE})" if af is None else "")
        out["label"] = f"{out['label']}; {note}" if out["label"] else note
    covered = (depth is None or depth >= COVERED_DEPTH) and (gq is None or gq >= MIN_GQ) and not region
    out["covered"] = covered
    return out


def demote_tier(tier: Optional[str]) -> str:
    return _TIER_DOWN.get(tier or "T3", "T3")


def apply_to_tier(tier: str, rule: Optional[str], q: dict[str, Any]) -> tuple[str, str]:
    """(tier, rule) after a call's quality: one tier down when demoted, with
    the reason on the rule so the stored tier can be audited."""
    if q.get("grade") == DEMOTED:
        return demote_tier(tier), f"{rule or ''}; demoted one tier: {q.get('label')}".lstrip("; ")
    if q.get("label"):
        return tier, f"{rule or ''}; {q.get('label')}".lstrip("; ")
    return tier, rule or ""


def caps_confidence(q: dict[str, Any]) -> bool:
    """Whether the call caps an insight's confidence at preliminary."""
    return q.get("grade") in (DEMOTED, CAPPED)
