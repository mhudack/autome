"""Statistics models."""

from typing import Dict, List
from pydantic import BaseModel


class StatsOverview(BaseModel):
    """Overview statistics."""
    total_variants: int
    variants_with_rsid: int
    annotated_variants: int
    high_importance_count: int  # magnitude >= 3
    bad_repute_count: int
    good_repute_count: int
    # ClinVar statistics
    clinvar_variants: int = 0  # variants with ClinVar data
    pathogenic_count: int = 0  # pathogenic variants
    likely_pathogenic_count: int = 0  # likely pathogenic variants
    # Trait statistics
    trait_variants: int = 0  # variants related to physical traits
    # PharmGKB statistics
    pharmgkb_variants: int = 0  # variants with drug interaction data
    unique_drugs: int = 0  # number of unique drugs
    # GWAS Catalog statistics
    gwas_variants: int = 0  # variants with GWAS associations
    unique_traits: int = 0  # number of unique traits/diseases


class ChromosomeCount(BaseModel):
    """Variant count for a chromosome."""
    chromosome: str
    count: int
    annotated: int


class ChromosomeDistribution(BaseModel):
    """Variant distribution by chromosome."""
    chromosomes: List[ChromosomeCount]


class CategoryCount(BaseModel):
    """Count for a category."""
    category: str
    count: int


class ReputeDistribution(BaseModel):
    """Distribution by repute."""
    good: int
    bad: int
    neutral: int
    unknown: int
