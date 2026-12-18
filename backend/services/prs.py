"""Polygenic risk score (PRS) engine — Phase 1: alignment + scoring (#56).

This is the *deterministic, statistical core* of the PRS feature, kept
completely separate from the descriptive Tier-1 traits browser. It deliberately
produces only a **raw score + coverage**, never a percentile — a percentile is
meaningless without the ancestry-matched reference distribution (Phase 2), and
the spec forbids surfacing one without it.

Decisions captured on issue #56:
  - Reference panel: 1000 Genomes (Phase 2).
  - Ancestry: inferred via PCA (Phase 3).
  - Missing score variants: the runtime scorer (prs_scoring.py) treats a site
    with no row as homozygous reference — the call set is whole-genome and
    stores non-reference calls — and fills a site whose call cannot be read
    (no-call, haploid token, mismatched alleles) with the panel's mean
    dosage, 2 x effect-allele frequency, which is what `score_genome` below
    does with `panel_eaf`.
  - Build: GRCh38 (matches the call set); prefer PGS Catalog *harmonized*
    GRCh38 scoring files so no liftover is needed.

Nothing here touches the DB or the network; everything is injected, so the
alignment maths is unit-testable on known cases (an acceptance criterion).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

_COMPLEMENT = {"A": "T", "T": "A", "C": "G", "G": "C"}
_AMBIGUOUS = {frozenset({"A", "T"}), frozenset({"C", "G"})}


@dataclass
class ScoreVariant:
    chrom: str            # normalized to "chrN"
    pos: int
    effect_allele: str
    other_allele: str
    weight: float
    rsid: Optional[str] = None

    @property
    def key(self) -> str:
        return f"{self.chrom}:{self.pos}"


@dataclass
class ScoreResult:
    pgs_id: Optional[str]
    raw_score: float
    n_total: int                      # variants in the scoring file
    n_used: int                       # scored from the user's own calls
    n_mean_substituted: int           # filled from panel allele frequency
    n_missing: int                    # no call and no panel freq → skipped
    n_ambiguous_dropped: int          # strand-ambiguous A/T or C/G, dropped
    notes: list = field(default_factory=list)

    @property
    def n_covered(self) -> int:
        return self.n_used + self.n_mean_substituted

    @property
    def coverage(self) -> float:
        """Fraction of (non-ambiguous) score variants with a real call."""
        denom = self.n_total - self.n_ambiguous_dropped
        return (self.n_used / denom) if denom else 0.0


def _norm_chrom(c: str) -> str:
    c = str(c).strip()
    return c if c.startswith("chr") else f"chr{c}"


def is_strand_ambiguous(a: str, b: str) -> bool:
    return frozenset({a.upper(), b.upper()}) in _AMBIGUOUS


def parse_pgs_scoring_file(lines) -> tuple[Optional[str], list[ScoreVariant]]:
    """Parse a PGS Catalog scoring file (harmonized or native).

    Handles the `#`-comment header (which carries `#pgs_id=...`) and the
    tab-separated body. Prefers harmonized GRCh38 columns (`hm_chr`, `hm_pos`)
    when present, falling back to the native `chr_name`/`chr_position`.
    """
    pgs_id: Optional[str] = None
    header: Optional[list[str]] = None
    variants: list[ScoreVariant] = []

    for raw in lines:
        line = raw.rstrip("\n")
        if not line:
            continue
        if line.startswith("#"):
            meta = line[1:].strip()
            if meta.lower().startswith("pgs_id"):
                pgs_id = meta.split("=", 1)[-1].strip()
            continue
        cols = line.split("\t")
        if header is None:
            header = [c.strip() for c in cols]
            continue
        row = dict(zip(header, cols))

        chrom = row.get("hm_chr") or row.get("chr_name")
        pos = row.get("hm_pos") or row.get("chr_position")
        effect = row.get("effect_allele")
        other = row.get("other_allele") or row.get("hm_inferOtherAllele")
        weight = row.get("effect_weight")
        if not (chrom and pos and effect and weight):
            continue
        try:
            variants.append(ScoreVariant(
                chrom=_norm_chrom(chrom),
                pos=int(pos),
                effect_allele=effect.strip().upper(),
                other_allele=(other or "").strip().upper(),
                weight=float(weight),
                rsid=(row.get("rsID") or row.get("hm_rsID") or "").strip() or None,
            ))
        except (ValueError, TypeError):
            continue

    return pgs_id, variants


def effect_dosage(alleles: tuple[str, str], effect: str, other: str) -> Optional[int]:
    """Count of the effect allele in a diploid call, aligning strand if needed.

    `alleles` is the user's called pair, e.g. ("A", "G"). Returns 0/1/2, or
    None when the call can't be reconciled with the score's alleles even after a
    strand flip (a genuine mismatch that should be skipped, not guessed)."""
    a = tuple(x.upper() for x in alleles)
    pair = {effect.upper(), other.upper()}
    called = set(a)

    if called <= pair:
        return sum(1 for x in a if x == effect.upper())

    # Try the reverse strand (complement both called alleles).
    flipped = tuple(_COMPLEMENT.get(x, x) for x in a)
    if set(flipped) <= pair:
        return sum(1 for x in flipped if x == effect.upper())

    return None


def score_genome(
    variants: list[ScoreVariant],
    user_calls: dict,
    panel_eaf: Optional[dict] = None,
    pgs_id: Optional[str] = None,
    drop_ambiguous: bool = True,
) -> ScoreResult:
    """Compute raw PRS = Σ(dosage × weight) over aligned variants.

    Args:
      user_calls: {"chrN:pos": (allele1, allele2)} of the user's genotype calls.
      panel_eaf:  {"chrN:pos": effect_allele_frequency} for mean-dosage
                  substitution of variants the user has no call for. The EAF
                  must already be expressed for the score's effect allele.
      drop_ambiguous: drop strand-ambiguous A/T and C/G sites (recommended —
                  strand can't be resolved from alleles alone).
    """
    panel_eaf = panel_eaf or {}
    res = ScoreResult(
        pgs_id=pgs_id, raw_score=0.0, n_total=len(variants),
        n_used=0, n_mean_substituted=0, n_missing=0, n_ambiguous_dropped=0,
    )

    for v in variants:
        if drop_ambiguous and v.other_allele and is_strand_ambiguous(v.effect_allele, v.other_allele):
            res.n_ambiguous_dropped += 1
            continue

        call = user_calls.get(v.key)
        if call is not None:
            dosage = effect_dosage(call, v.effect_allele, v.other_allele or v.effect_allele)
            if dosage is None:
                # Call exists but doesn't match the score alleles — try panel.
                call = None
            else:
                res.raw_score += dosage * v.weight
                res.n_used += 1
                continue

        if call is None:
            eaf = panel_eaf.get(v.key)
            if eaf is not None:
                res.raw_score += (2.0 * eaf) * v.weight   # mean-dosage substitution
                res.n_mean_substituted += 1
            else:
                res.n_missing += 1

    return res
