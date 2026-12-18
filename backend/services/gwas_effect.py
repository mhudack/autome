"""How a GWAS hit reads for one person: effect-allele dosage and a signed,
typed effect size, rendered the same way everywhere.

The catalog gives an effect (risk) allele per SNP and an untyped number;
the importer types it (odds ratio or beta, with the beta's unit and
sign — pipeline/gwas_client.py) and user_allele_matches says how many
copies of the effect allele the person carries at the site
(backend/services/allele_matches.py). This module turns those columns
into the fields the API, the MCP tools and the insights signal hand out,
so "0/1" never reaches a reader as the whole story:

    1 effect allele, β=+0.038 unit (Savage 2018)

Dosage is asserted only where the genome has a call at the site. A
variants-only VCF has no row where the person is homozygous reference,
and no row is also what a no-call looks like, so absence is reported as
not assessed rather than as zero: `effect_allele_dosage` is None and
`dosage_basis` says why. Asserting zero from absence needs per-site
coverage (a gVCF or callable-regions BED), which the genome on record
does not carry.
"""

from __future__ import annotations

import re
from typing import Any, Optional


def allele_base(risk_allele: Optional[str]) -> Optional[str]:
    """`rs123-A` → `A`; the catalog's `?` → None."""
    if not risk_allele:
        return None
    base = risk_allele.rsplit("-", 1)[-1].strip().upper()
    return base if base and base != "?" else None


def other_allele(effect_base: Optional[str], ref: Optional[str], alt: Optional[str]) -> Optional[str]:
    """The site's other allele: whichever of ref/alt the effect allele is
    not. None at a multi-allelic site or when the effect allele is not
    one of the site's alleles."""
    if not effect_base or not ref:
        return None
    alts = [a.upper() for a in (alt or "").split(",") if a]
    if len(alts) != 1:
        return None
    ref = ref.upper()
    if effect_base == ref:
        return alts[0]
    if effect_base == alts[0]:
        return ref
    return None


def citation(first_author: Optional[str], date: Optional[str], pubmed_id: Optional[str] = None) -> Optional[str]:
    """`Savage 2018` from the catalog's FIRST AUTHOR and DATE; the PMID
    when there is no author."""
    year = (date or "")[:4] if (date or "")[:4].isdigit() else None
    surname = (first_author or "").split()[0] if first_author else None
    if surname and year:
        return f"{surname} {year}"
    if surname:
        return surname
    if pubmed_id:
        return f"PMID {pubmed_id}"
    return None


def ci_range(ci_95: Optional[str]) -> Optional[str]:
    """The bracketed 95% interval from the catalog's CI text, when it is
    numeric: `[0.032-0.044] unit increase` → `[0.032-0.044]`; `[NR]` → None."""
    m = re.search(r"\[([^\]]*\d[^\]]*)\]", ci_95 or "")
    return f"[{m.group(1).strip()}]" if m else None


def effect_phrase(row: dict[str, Any]) -> Optional[str]:
    """The typed effect size as text, with its interval and citation.

    beta:  β=+0.038 unit [0.032-0.044] (Savage 2018)  — sign from the direction
    or:    OR 1.08 [1.05-1.12] (Author 2019)
    untyped (no CI text to read): 6.80 as reported, type unknown
    None when the catalog gave no number."""
    or_beta = row.get("or_beta")
    if or_beta is None:
        return None
    cite = citation(row.get("first_author"), row.get("date"), row.get("pubmed_id"))
    ci = ci_range(row.get("ci_95"))
    suffix = (f" {ci}" if ci else "") + (f" ({cite})" if cite else "")
    kind = row.get("effect_type")
    if kind == "or":
        return f"OR {float(or_beta):.2f}{suffix}"
    if kind == "beta":
        unit = row.get("beta_unit")
        unit_s = f" {unit}" if unit else ""
        beta = row.get("beta")
        if beta is not None:
            return f"β={float(beta):+.3g}{unit_s}{suffix}"
        return f"β={float(or_beta):.3g}{unit_s}, direction not reported{suffix}"
    return f"{float(or_beta):.2f} as reported, type unknown{suffix}"


def dosage_phrase(copies: Optional[int], strand: Optional[str]) -> str:
    if copies is None:
        if strand == "ambiguous":
            return "effect-allele count unknown (strand-ambiguous site)"
        return "effect-allele count not assessed"
    return f"{copies} effect allele{'' if copies == 1 else 's'}"


def dosage_basis(copies: Optional[int], strand: Optional[str]) -> str:
    """Why the dosage is what it is. `observed` when the genome has a
    call at the site and the allele fits one strand; `ambiguous` at an
    A/T or C/G site; `no_call_at_site` when there is no row — which is
    homozygous reference or a no-call, and nothing on record says which."""
    if copies is not None:
        return "observed"
    if strand == "ambiguous":
        return "ambiguous"
    return "no_call_at_site"


def describe(row: dict[str, Any]) -> dict[str, Any]:
    """The reader-facing fields for one association × person.

    `row` carries the association columns (risk_allele, or_beta,
    effect_type, effect_direction, odds_ratio, beta, beta_unit,
    first_author, date, pubmed_id), the match columns (source_allele,
    copies, strand) and the site (ref, alt); any may be missing."""
    effect_base = row.get("source_allele") or allele_base(row.get("risk_allele"))
    copies = row.get("copies")
    strand = row.get("strand")
    return {
        "effect_allele": effect_base,
        "other_allele": other_allele(effect_base, row.get("ref"), row.get("alt")),
        "effect_allele_dosage": copies,
        "dosage_basis": dosage_basis(copies, strand),
        "strand": strand,
        "effect_type": row.get("effect_type"),
        "effect_direction": row.get("effect_direction"),
        "odds_ratio": row.get("odds_ratio"),
        "beta": row.get("beta"),
        "beta_unit": row.get("beta_unit"),
        "effect": effect_phrase(row),
        "dosage": dosage_phrase(copies, strand),
        "citation": citation(row.get("first_author"), row.get("date"), row.get("pubmed_id")),
    }


def summary_line(rsid: Optional[str], row: dict[str, Any]) -> str:
    """One line for a prompt or a log: `rs12206087: 1 effect allele (A),
    β=+0.038 unit (Savage 2018)`."""
    d = describe(row)
    allele = f" ({d['effect_allele']})" if d["effect_allele"] else ""
    effect = f", {d['effect']}" if d["effect"] else ""
    return f"{rsid or '?'}: {d['dosage']}{allele}{effect}"
