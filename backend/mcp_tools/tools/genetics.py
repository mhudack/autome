"""Genetics tools: variant lookup, clinical/polygenic risk, PGx, and DNA insights."""

from __future__ import annotations

import json
from typing import Literal, Optional

from pydantic import Field

from ..common import Detail, ToolArgs, ds, err, parse_result
from ..registry import register


class LookupVariantsArgs(ToolArgs):
    mode: Literal["rsid", "site", "search", "traits", "high_magnitude", "wgs", "alphagenome"] = Field(
        default="rsid",
        description=(
            "'rsid' (annotations + cached AVI/GENCODE), 'site' (depth/hom-ref status), "
            "'search', 'traits' (GWAS), 'high_magnitude' (SNPedia), 'wgs' (carrier/ACMG/AVI), "
            "or 'alphagenome' (research-only AVI molecular impact)."
        ),
    )
    rsid: Optional[str] = Field(default=None, description="rsID for rsid/site/alphagenome.")
    chrom: Optional[str] = Field(default=None, description="Chromosome (e.g. 'chr17') for site/alphagenome.")
    pos: Optional[int] = Field(default=None, description="GRCh38 position for site/alphagenome.")
    ref: Optional[str] = Field(default=None, description="Ref allele for alphagenome.")
    alt: Optional[str] = Field(default=None, description="Alt allele for alphagenome.")
    query: Optional[str] = Field(
        default=None,
        description="Search term, trait name, or gene symbol (wgs).",
    )
    carried_only: bool = Field(
        default=True,
        description="For traits: only carried risk/effect alleles.",
    )
    sort: Literal["p_value", "site"] = Field(
        default="p_value",
        description="For traits: 'p_value' or 'site'.",
    )
    min_magnitude: float = Field(default=3.0, description="Min SNPedia magnitude (high_magnitude).")
    limit: int = Field(default=20, description="Max rows.")


@register(
    name="lookup_variants",
    description=(
        "Inspect variants, site coverage/hom-ref status, GWAS traits, SNPedia hits, "
        "WGS analyses, or research-only AlphaGenome AVI molecular impact. Respects APOE disclosure."
    ),
    args_model=LookupVariantsArgs,
    read_only=True,
    category="genome",
    apoe_disclosure="gated: query_variant/get_site_call/score_variant_alphagenome hidden at sites; search/traits/high_magnitude use _hide_apoe; wgs uses wgs_stages.load",
)
def lookup_variants(args: LookupVariantsArgs) -> str:
    d = ds()
    m = args.mode
    if m == "rsid":
        if not args.rsid:
            return err("rsid is required for mode='rsid'.")
        return d.query_variant(rsid=args.rsid)
    if m == "site":
        if not args.rsid and (not args.chrom or args.pos is None):
            return err("Provide rsid or both chrom and pos for mode='site'.")
        return d.get_site_call(rsid=args.rsid, chrom=args.chrom, pos=args.pos)
    if m == "alphagenome":
        if not args.rsid and not (args.chrom and args.pos is not None and args.ref and args.alt):
            return err("Provide rsid or all of chrom, pos, ref, and alt for mode='alphagenome'.")
        return d.score_variant_alphagenome(
            rsid=args.rsid, chrom=args.chrom, pos=args.pos, ref=args.ref, alt=args.alt,
        )
    if m == "search":
        if not args.query:
            return err("query is required for mode='search'.")
        return d.search_variants(query=args.query, limit=args.limit)
    if m == "traits":
        return d.get_trait_associations(
            trait=args.query,
            limit=args.limit,
            carried_only=args.carried_only,
            sort=args.sort,
        )
    if m == "high_magnitude":
        return d.get_high_magnitude_variants(min_magnitude=args.min_magnitude, limit=args.limit)
    return d.get_wgs_analyses(gene=args.query)


class GeneticRiskArgs(ToolArgs):
    kind: Literal["pathogenic", "prs", "apoe", "absolute_risk", "prior_phenotype", "ancestry"] = Field(
        description=(
            "'pathogenic' (ClinVar P/LP variants), 'prs' (polygenic risk scores), "
            "'apoe' (APOE e2/e3/e4 diplotype), 'absolute_risk' (10-year/lifetime clinical + PRS risk), "
            "'prior_phenotype' (prior disease/screening context used in risk models), or 'ancestry' (PCA ancestry)."
        ),
    )
    condition: Optional[str] = Field(
        default=None,
        description="Trait/condition filter (for kind='prs', 'absolute_risk', or 'prior_phenotype').",
    )
    panel: str = Field(
        default="screening,clinical",
        description="PRS panel filter for kind='prs' (e.g. 'screening,clinical', 'all').",
    )
    include_superseded: bool = Field(default=False, description="Include superseded PRS models (kind='prs').")
    extremes_only: bool = Field(
        default=False,
        description="For kind='prs': return only extreme percentiles (>=85th or <=15th) ordered by distance from 50.",
    )
    min_review_stars: int = Field(
        default=1,
        description="Minimum ClinVar review stars for kind='pathogenic' (default 1; pass 0 to include 0-star entries).",
    )
    limit: int = Field(default=50, description="Maximum rows for kind='pathogenic'.")
    detail: Detail = Field(
        default="standard",
        description="Use detail='full' for per-score provenance/priors on kind='prs'.",
    )


@register(
    name="get_genetic_risk",
    description=(
        "Read clinical & polygenic genetic risk: ClinVar pathogenic/likely pathogenic variants, "
        "polygenic risk scores (PRS), APOE status, absolute risk models, prior phenotype status, "
        "and PCA ancestry. When APOE disclosure is withheld/hidden, never infer APOE status from "
        "neighboring variants (e.g. TOMM40/APOC1). On absolute_risk, prs_status: withheld applies "
        "to incidence-x-PRS rows only — the standard clinical estimate remains valid."
    ),
    args_model=GeneticRiskArgs,
    read_only=True,
    category="genome",
    apoe_disclosure="gated: pathogenic=_hide_apoe, prs=load_scores, apoe=hidden_by_preference, absolute_risk=load_risk, prior_phenotype=load_status, ancestry=none",
)
def get_genetic_risk(args: GeneticRiskArgs) -> str:
    d = ds()
    k = args.kind
    if k == "pathogenic":
        return d.get_pathogenic_variants(limit=args.limit, min_review_stars=args.min_review_stars)
    if k == "prs":
        return d.get_prs(
            trait=args.condition,
            panel=args.panel,
            include_superseded=args.include_superseded,
            detail=(args.detail == "full"),
            extremes_only=args.extremes_only,
        )
    if k == "apoe":
        return d.get_apoe_status()
    if k == "absolute_risk":
        return d.get_absolute_risk(condition=args.condition)
    if k == "prior_phenotype":
        return d.get_prior_phenotype_status(condition=args.condition)
    return d.get_ancestry()


class PgxArgs(ToolArgs):
    gene: Optional[str] = Field(default=None, description="Pharmacogene symbol (e.g. 'CYP2C19', 'SLCO1B1').")
    drug: Optional[str] = Field(default=None, description="Drug name (e.g. 'clopidogrel', 'simvastatin').")
    view: Literal["profile", "interactions", "both"] = Field(
        default="profile",
        description="'profile' (PharmCAT diplotypes & CPIC guidelines), 'interactions' (PharmGKB drug-variant interactions), or 'both'. If drug is given, defaults to interactions.",
    )
    limit: int = Field(default=50, description="Max interaction rows when reading PharmGKB interactions.")


@register(
    name="get_pgx",
    description=(
        "Read pharmacogenomics: PharmCAT star-allele diplotypes & CPIC drug guidelines (view='profile') "
        "and/or PharmGKB variant-drug interactions (view='interactions' or when drug is passed)."
    ),
    args_model=PgxArgs,
    read_only=True,
    category="genome",
    apoe_disclosure="gated: PharmGKB interactions run through _hide_apoe; PharmCAT profile has no APOE",
)
def get_pgx(args: PgxArgs) -> str:
    d = ds()
    if args.view == "both":
        prof = parse_result(d.get_pgx_profile(gene=args.gene))
        inter = parse_result(d.get_drug_interactions(drug=args.drug, gene=args.gene, limit=args.limit))
        out: dict = {"profile": prof, "interactions": inter}
        if isinstance(prof, dict) and "data_version" in prof:
            out["data_version"] = prof["data_version"]
        return json.dumps(out)
    if args.view == "interactions" or (args.drug and args.view == "profile"):
        return d.get_drug_interactions(drug=args.drug, gene=args.gene, limit=args.limit)
    return d.get_pgx_profile(gene=args.gene)


class DnaInsightsArgs(ToolArgs):
    query: Optional[str] = Field(default=None, description="Keyword search across DNA insights (all tokens must match).")
    domain: Optional[str] = Field(
        default=None,
        description="Filter by domain ('heart-metabolic', 'cancer', 'brain', 'immune', 'medications', 'nutrition-fitness', 'sleep', 'carrier', 'traits', 'other').",
    )
    confidence: Optional[Literal["established", "likely", "preliminary"]] = Field(
        default=None,
        description="Filter by confidence level ('established', 'likely', or 'preliminary').",
    )
    evidence_tier: Optional[Literal["T1", "T2", "T3"]] = Field(
        default=None,
        description="Filter by evidence tier ('T1' strong, 'T2' moderate, 'T3' weak/early research).",
    )
    actionable_only: bool = Field(
        default=False,
        description="When true, return only insights that carry a concrete action.",
    )
    gene: Optional[str] = Field(
        default=None,
        description="Filter to insights referencing a specific gene symbol (e.g. 'SLCO1B1', 'UGT1A1').",
    )
    view: Literal["full", "brief"] = Field(
        default="full",
        description="'full' (default insight list with live lab overlays) or 'brief' (compact single-call executive dossier: strong/actionable insights, non-normal CPIC PGx, and lab-vs-prior highlights).",
    )
    limit: int = Field(default=50, description="Maximum insights to return.")


@register(
    name="get_dna_insights",
    description=(
        "Read or search curated AI-synthesized DNA insights with live linked lab overlays and "
        "lab-reconciled contradictory finding pairs (reconciliations). "
        "Use view='brief' for a compact executive summary (T1/T2 + actionable findings + non-normal CPIC PGx + prior-phenotype highlights) in one call. "
        "Respects APOE disclosure preference."
    ),
    args_model=DnaInsightsArgs,
    read_only=True,
    category="genome",
    apoe_disclosure="gated: insight_exclude_sql + drop_apoe_insights + names_apoe short-circuit; brief PGx/labs gated via drop_apoe/apoe_hidden",
)
def get_dna_insights(args: DnaInsightsArgs) -> str:
    d = ds()
    has_structured_filters = bool(
        args.domain or args.confidence or args.evidence_tier or args.actionable_only or args.gene or args.view == "brief"
    )
    if args.query and not has_structured_filters:
        return d.search_dna_insights(query=args.query, limit=args.limit)
    return d.get_dna_insights(
        domain=args.domain,
        confidence=args.confidence,
        limit=args.limit,
        evidence_tier=args.evidence_tier,
        actionable_only=args.actionable_only,
        gene=args.gene,
        view=args.view,
        query=args.query,
    )
