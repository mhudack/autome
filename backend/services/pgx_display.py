"""Display fields for a stored PharmCAT gene row (HUD-112). Additive only:
the stored row and every field the API already returns stay as they are
(iOS widgets decode API fields as required).

* `genotype_label`. PharmCAT gives a single-variant gene (VKORC1, IFNL3) no
  phenotype; its alleles are named for the one site, "rs9923231 reference
  (C)" / "rs9923231 variant (T)". The row is still called and its guidance
  is kept, so the page shows the genotype where the phenotype would be,
  and says "not determined" only when the site wasn't called. The label is
  the + strand genotype ("rs12979860 C/T"), or, for a site with a
  conventional name, that name on the gene's coding strand ("−1639 G/A").
  Withheld (null) when the call rests on positions filled as reference
  (whole genomes run PharmCAT with --missing-to-ref) that read depth
  doesn't confirm: a provisional "G/G" would read as a fact.

* `confirmation` / `confirmation_label`. A positive RYR1 or CACNA1S call
  (any allele other than "Reference") from a genotyping chip carries the
  same "Array genotype · not clinically confirmed" label as a chip ClinVar
  row (HUD-29 §4.6/§5): these are rare variants, where chip calls are
  unreliable (Weedon et al., BMJ 2021). A whole-genome row gets null for
  both. The field names and values match the ClinVar rows' own. A
  guidance entry resting on such a call carries the same two fields
  (`guidance_fields`).
"""

from __future__ import annotations

import re
from typing import Mapping

from .clinvar_rules import ARRAY_ROW_LABEL, CONFIRMATION_ARRAY_UNCONFIRMED

# PharmCAT's name for a single-position allele.
_SINGLE_SITE = re.compile(r"^(rs\d+) (?:reference|variant) \(([ACGT]+)\)$")

_COMPLEMENT = str.maketrans("ACGT", "TGCA")

# Sites with a conventional name, written on the gene's coding strand.
# VKORC1 is on the minus strand of chr16: rs9923231 C>T on GRCh38's +
# strand is VKORC1 −1639G>A (c.-1639G>A), the name CPIC, DPWG and the FDA
# label use.
SITE_NAMES: dict[str, tuple[str, bool]] = {
    # rsid: (name, gene on the minus strand)
    "rs9923231": ("−1639", True),
}

# Genes on chrX, where one allele is a hemizygous call. Anywhere else a
# single allele is not a genotype.
X_GENES = frozenset({"G6PD"})

# Malignant hyperthermia genes (CPIC RYR1/CACNA1S guideline).
MH_GENES = frozenset({"RYR1", "CACNA1S"})
_REFERENCE_ALLELE = "Reference"


def _alleles(diplotype: str) -> list[list[str]]:
    """Every candidate diplotype (ambiguous calls join them with ' | ') as
    its list of allele names."""
    return [[a.strip() for a in cand.split("/") if a.strip()]
            for cand in diplotype.split(" | ") if cand.strip()]


def single_variant_genotype(diplotype: str | None, status: str | None = "called",
                            gene: str | None = None) -> str | None:
    """The genotype of a single-variant gene's called diplotype, or None
    when the row isn't called or isn't a single-site diplotype. One allele
    is a genotype only on a chrX gene (hemizygous)."""
    if not diplotype or (status or "called") != "called":
        return None
    cands = _alleles(diplotype)
    if len(cands) != 1 or not 1 <= len(cands[0]) <= 2:
        return None
    if len(cands[0]) == 1 and (gene or "").upper() not in X_GENES:
        return None
    rsids, bases = set(), []
    for allele in cands[0]:
        m = _SINGLE_SITE.match(allele)
        if not m:
            return None
        rsids.add(m.group(1))
        bases.append(m.group(2))
    if len(rsids) != 1:
        return None
    rsid = rsids.pop()
    named = SITE_NAMES.get(rsid)
    if named:
        name, minus = named
        if minus:
            bases = [b.translate(_COMPLEMENT)[::-1] for b in bases]
        return f"{name} {'/'.join(bases)}"
    return f"{rsid} {'/'.join(bases)}"


def chip_unconfirmed(gene: str | None, diplotype: str | None, assay: str | None,
                     status: str | None = "called") -> bool:
    """True for a chip call of RYR1 or CACNA1S naming any allele other than
    the reference."""
    if (assay or "wgs") != "array" or (gene or "").upper() not in MH_GENES or not diplotype:
        return False
    if (status or "called") not in ("called", "ambiguous"):
        return False
    return any(a != _REFERENCE_ALLELE for cand in _alleles(diplotype) for a in cand)


def reference_positions_backed(row: Mapping) -> bool:
    """No positions filled as reference, or read depth confirms all of them
    (the same rule as evidence_tiers and the insights signal)."""
    return (row.get("n_positions_missing") or 0) == 0 or bool(row.get("missing_depth_ok"))


def display_fields(row: Mapping) -> dict:
    """The additive fields for one pharmcat_diplotypes row. The row needs
    gene, diplotype, status, assay, n_positions_missing and
    missing_depth_ok."""
    status = row.get("status") or "called"
    unconfirmed = chip_unconfirmed(row.get("gene"), row.get("diplotype"), row.get("assay"), status)
    label = (single_variant_genotype(row.get("diplotype"), status, row.get("gene"))
             if reference_positions_backed(row) else None)
    return {
        "genotype_label": label,
        "confirmation": CONFIRMATION_ARRAY_UNCONFIRMED if unconfirmed else None,
        "confirmation_label": ARRAY_ROW_LABEL if unconfirmed else None,
    }


def guidance_fields(genes: str | None, gene_rows) -> dict:
    """The additive fields for one guidance entry: `genes` is its
    comma-separated gene list, `gene_rows` the gene rows already carrying
    `display_fields`. An entry resting on a chip-unconfirmed gene carries
    that gene's confirmation fields; any other entry carries nulls."""
    unconfirmed = {(g.get("gene") or "").upper() for g in gene_rows
                   if g.get("confirmation") == CONFIRMATION_ARRAY_UNCONFIRMED}
    rests_on = {x.strip().upper() for x in (genes or "").split(",") if x.strip()}
    hit = bool(rests_on & unconfirmed)
    return {
        "confirmation": CONFIRMATION_ARRAY_UNCONFIRMED if hit else None,
        "confirmation_label": ARRAY_ROW_LABEL if hit else None,
    }
