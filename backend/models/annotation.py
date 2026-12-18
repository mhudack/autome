"""Annotation models."""

from typing import Optional, List
from pydantic import BaseModel


class SNPediaAnnotation(BaseModel):
    """SNPedia annotation for an rsID."""
    rsid: str
    magnitude: Optional[float] = None
    repute: Optional[str] = None
    summary: Optional[str] = None
    gene: Optional[str] = None
    chromosome: Optional[str] = None
    position: Optional[int] = None
    categories: Optional[List[str]] = None


class GenotypeAnnotation(BaseModel):
    """Genotype-specific annotation (e.g., rs1234(A;G))."""
    rsid: str
    genotype: str
    magnitude: Optional[float] = None
    repute: Optional[str] = None
    summary: Optional[str] = None
