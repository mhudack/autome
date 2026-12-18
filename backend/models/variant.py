"""Variant models."""

from typing import Optional, List
from pydantic import BaseModel


class Variant(BaseModel):
    """Basic variant information."""
    id: int
    chrom: str
    pos: int
    rsid: Optional[str] = None
    ref: str
    alt: str
    genotype: str
    zygosity: Optional[str] = None
    depth: Optional[int] = None
    quality: Optional[float] = None

    # SNPedia. Magnitude and repute are the genotype page's for the genotype
    # carried (user_allele_matches); the rsID-level values describe a
    # different genotype and are not substituted. magnitude_source says
    # which case this is: 'genotype' when the page was fetched, 'unresolved'
    # when SNPedia has the rsID but no genotype page value is bound, None
    # when SNPedia has nothing at the rsID. summary is the genotype page's
    # when there is one, else the rsID page's.
    magnitude: Optional[float] = None
    repute: Optional[str] = None
    summary: Optional[str] = None
    magnitude_source: Optional[str] = None
    # The rsID page's own magnitude — about the site, not this genotype.
    # Shown so an unresolved row can say what SNPedia rates the site.
    site_magnitude: Optional[float] = None

    # ClinVar annotation summary (from join)
    clinical_significance: Optional[str] = None
    clinvar_phenotype: Optional[str] = None
    gene_symbol: Optional[str] = None
    # ClinVar's evidence for that classification: review status as text, as
    # its 0-4 star scale, and when it was last evaluated.
    review_status: Optional[str] = None
    review_stars: Optional[int] = None
    # T1/T2/T3 of the ClinVar entry the row is joined to.
    evidence_tier: Optional[str] = None
    tier_rule: Optional[str] = None
    last_evaluated: Optional[str] = None

    # HUD-29 (additive). Where the call came from: 'wgs' or 'array'; an
    # array call trusted on a declared A/T or C/G strand is flagged. For a
    # ClinVar-joined row, `confirmation` is 'sequenced', 'array' (a chip
    # call whose ClinVar frequency passes the gate) or 'array_unconfirmed',
    # and `confirmation_label` is the fixed text a chip row carries.
    assay: Optional[str] = None
    strand_ambiguous: Optional[bool] = None
    confirmation: Optional[str] = None
    confirmation_label: Optional[str] = None
    max_af: Optional[float] = None
    # HUD-322 (additive): the call-quality grade of a sequenced call
    # ('ok', 'capped', 'demoted', 'excluded') and, when it isn't 'ok', why,
    # e.g. "low-confidence call, unconfirmed (depth 7, GQ 18)". An excluded
    # call is shown here and drives no finding or insight anywhere.
    call_quality: Optional[str] = None
    call_quality_label: Optional[str] = None
    # HUD-71 (additive): why a chip site is a no-call (no_call, nonref_het,
    # strand_mismatch, non_acgt, heterozygous_haploid, discordant_probes,
    # apoe_withheld, liftover_other_chrom); None on a call or a WGS row.
    no_call_reason: Optional[str] = None
    # True at APOE's two sites when the person's APOE is withheld (an
    # ε4-negative AncestryDNA file): the genotype reads ./. and nothing
    # derived from it is shown.
    withheld: Optional[bool] = None
    # HUD-66 (additive): an APOE site while the person has not chosen to see
    # APOE. Every result field is empty; `note` says why.
    hidden_by_preference: Optional[bool] = None
    note: Optional[str] = None


class PharmGKBAnnotation(BaseModel):
    """PharmGKB drug interaction annotation."""
    gene: Optional[str] = None
    drug: Optional[str] = None
    phenotype_category: Optional[str] = None
    significance: Optional[str] = None
    phenotype: Optional[str] = None
    evidence_level: Optional[str] = None
    clinical_annotation_id: Optional[str] = None
    pmid: Optional[str] = None
    summary: Optional[str] = None
    # T1/T2/T3 by rule (backend/services/evidence_tiers.py).
    evidence_tier: Optional[str] = None
    tier_rule: Optional[str] = None
    # The person's genotype in letters, PharmGKB's spelling of it, and the
    # per-genotype text that applies; strand says how the letters were read.
    user_genotype: Optional[str] = None
    pharmgkb_genotype: Optional[str] = None
    genotype_text: Optional[str] = None
    strand: Optional[str] = None


class GWASAnnotation(BaseModel):
    """GWAS Catalog trait association."""
    trait: Optional[str] = None
    mapped_trait: Optional[str] = None
    p_value: Optional[float] = None
    or_beta: Optional[float] = None
    ci_95: Optional[str] = None
    risk_allele: Optional[str] = None
    risk_allele_freq: Optional[float] = None
    gene: Optional[str] = None
    mapped_gene: Optional[str] = None
    study: Optional[str] = None
    pubmed_id: Optional[str] = None
    sample_size: Optional[str] = None
    # What or_beta is: 'or' | 'beta' | None, and which way the risk allele
    # moves the trait: 'increase' | 'decrease' | None (parsed from the
    # catalog's 95% CI text at import; 87% of catalog rows are betas).
    effect_type: Optional[str] = None
    effect_direction: Optional[str] = None
    # or_beta split by type: an odds ratio, or a beta signed by its
    # direction in the catalog's unit ('unit', 'SD', 'z-score', 'mg/dL'...).
    odds_ratio: Optional[float] = None
    beta: Optional[float] = None
    beta_unit: Optional[str] = None
    first_author: Optional[str] = None
    date: Optional[str] = None
    # The effect rendered with its citation: "β=+0.038 unit (Savage 2018)".
    effect: Optional[str] = None
    evidence_tier: Optional[str] = None
    tier_rule: Optional[str] = None
    # The risk allele on the forward strand and the copies the person
    # carries (None when the catalog reported no allele or it is ambiguous).
    risk_base: Optional[str] = None
    risk_copies: Optional[int] = None
    strand: Optional[str] = None


class CitedInsight(BaseModel):
    """An insight whose sources cite this rsID (HUD-367 "Cited in"): what it
    is called and how strong its evidence is, never its verdict, so the
    result is not restated on a second page."""
    id: int
    title: str
    domain: str
    evidence_tier: str


class VariantDetail(Variant):
    """Detailed variant with full annotation."""
    allele_freq: Optional[float] = None
    genotype_quality: Optional[int] = None
    filter: Optional[str] = None
    gene: Optional[str] = None
    chromosome: Optional[str] = None
    categories: Optional[List[str]] = None

    # Additional ClinVar fields (review status, stars and date are on Variant)
    clinvar_gene: Optional[str] = None
    clinvar_origin: Optional[str] = None
    clinvar_id: Optional[int] = None

    # PharmGKB drug interactions that apply to the genotype carried, and
    # the annotations at this rsID written for other genotypes only.
    pharmgkb_annotations: Optional[List[PharmGKBAnnotation]] = None
    other_genotypes: Optional[List[PharmGKBAnnotation]] = None

    # GWAS trait associations
    gwas_annotations: Optional[List[GWASAnnotation]] = None

    # HUD-367 (additive): the person's insights that cite this rsID, under
    # the same APOE disclosure as /api/dna/insights. Null when there is no
    # rsID or the site is hidden; [] when nothing cites it.
    cited_in: Optional[List[CitedInsight]] = None


class VariantListResponse(BaseModel):
    """Paginated variant list response."""
    data: List[Variant]
    total: int
    page: int
    page_size: int
    has_more: bool
    # HUD-66 (additive): APOE sites are left out of every list while the
    # person has not chosen to see APOE. True on every list then, whatever
    # it found, so the flag says nothing about the genome.
    apoe_hidden: Optional[bool] = None
