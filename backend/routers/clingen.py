"""ClinGen API endpoints for expert-curated gene/variant data."""

import time
from typing import Optional, List
from fastapi import APIRouter, Query, HTTPException, Depends
from pydantic import BaseModel

from ..database import get_db
from ..auth.dependencies import require_auth, User

router = APIRouter(prefix="/clingen", tags=["clingen"])


class GeneValidityRecord(BaseModel):
    id: int
    gene_symbol: str
    hgnc_id: Optional[str]
    disease: Optional[str]
    mondo_id: Optional[str]
    moi: Optional[str]  # Mode of inheritance
    classification: Optional[str]
    online_report: Optional[str]
    classification_date: Optional[str]
    gcep: Optional[str]  # Gene Curation Expert Panel


class VariantPathogenicityRecord(BaseModel):
    id: int
    variant_id: Optional[str]
    gene_symbol: Optional[str]
    caid: Optional[str]  # ClinGen Allele Registry ID
    disease: Optional[str]
    classification: Optional[str]
    criteria: Optional[str]
    report_link: Optional[str]
    vcep: Optional[str]  # Variant Curation Expert Panel


class DosageSensitivityRecord(BaseModel):
    id: int
    gene_symbol: str
    hgnc_id: Optional[str]
    haploinsufficiency: Optional[str]
    haploinsufficiency_desc: Optional[str]
    triplosensitivity: Optional[str]
    triplosensitivity_desc: Optional[str]
    online_report: Optional[str]


class GeneValidityResponse(BaseModel):
    items: List[GeneValidityRecord]
    total: int
    page: int
    page_size: int
    total_pages: int


class VariantPathogenicityResponse(BaseModel):
    items: List[VariantPathogenicityRecord]
    total: int
    page: int
    page_size: int
    total_pages: int


class DosageSensitivityResponse(BaseModel):
    items: List[DosageSensitivityRecord]
    total: int
    page: int
    page_size: int
    total_pages: int


class ClinGenSummary(BaseModel):
    gene_validity_count: int
    variant_pathogenicity_count: int
    dosage_sensitivity_count: int
    definitive_genes: int
    pathogenic_variants: int


@router.get("/summary", response_model=ClinGenSummary)
def get_clingen_summary(
    user: User = Depends(require_auth),
    conn=Depends(get_db),
):
    """Get summary statistics for ClinGen data."""
    summary = {
        'gene_validity_count': 0,
        'variant_pathogenicity_count': 0,
        'dosage_sensitivity_count': 0,
        'definitive_genes': 0,
        'pathogenic_variants': 0,
    }

    try:
        cursor = conn.execute("SELECT COUNT(*) FROM clingen_gene_validity")
        summary['gene_validity_count'] = cursor.fetchone()[0]

        cursor = conn.execute("SELECT COUNT(*) FROM clingen_gene_validity WHERE classification = 'Definitive'")
        summary['definitive_genes'] = cursor.fetchone()[0]
    except Exception:
        pass

    try:
        cursor = conn.execute("SELECT COUNT(*) FROM clingen_variants")
        summary['variant_pathogenicity_count'] = cursor.fetchone()[0]

        cursor = conn.execute("SELECT COUNT(*) FROM clingen_variants WHERE classification = 'Pathogenic'")
        summary['pathogenic_variants'] = cursor.fetchone()[0]
    except Exception:
        pass

    try:
        cursor = conn.execute("SELECT COUNT(*) FROM clingen_dosage")
        summary['dosage_sensitivity_count'] = cursor.fetchone()[0]
    except Exception:
        pass

    return summary


@router.get("/gene-validity", response_model=GeneValidityResponse)
def get_gene_validity(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    gene: Optional[str] = Query(None, description="Filter by gene symbol"),
    classification: Optional[str] = Query(None, description="Filter by classification"),
    search: Optional[str] = Query(None, description="Search gene or disease"),
    user: User = Depends(require_auth),
    conn=Depends(get_db),
):
    """Get gene-disease validity curations from ClinGen."""
    query = "SELECT * FROM clingen_gene_validity WHERE 1=1"
    count_query = "SELECT COUNT(*) FROM clingen_gene_validity WHERE 1=1"
    params: list = []

    if gene:
        query += " AND UPPER(gene_symbol) = UPPER(%s)"
        count_query += " AND UPPER(gene_symbol) = UPPER(%s)"
        params.append(gene)

    if classification:
        query += " AND classification = %s"
        count_query += " AND classification = %s"
        params.append(classification)

    if search:
        query += " AND (UPPER(gene_symbol) LIKE UPPER(%s) OR UPPER(disease) LIKE UPPER(%s))"
        count_query += " AND (UPPER(gene_symbol) LIKE UPPER(%s) OR UPPER(disease) LIKE UPPER(%s))"
        params.extend([f"%{search}%", f"%{search}%"])

    cursor = conn.execute(count_query, params)
    total = cursor.fetchone()[0]

    query += " ORDER BY classification DESC, gene_symbol LIMIT %s OFFSET %s"
    offset = (page - 1) * page_size
    cursor = conn.execute(query, params + [page_size, offset])

    items = []
    for row in cursor.fetchall():
        items.append(GeneValidityRecord(
            id=row['id'],
            gene_symbol=row['gene_symbol'],
            hgnc_id=row['hgnc_id'],
            disease=row['disease'],
            mondo_id=row['mondo_id'],
            moi=row['moi'],
            classification=row['classification'],
            online_report=row['online_report'],
            classification_date=row['classification_date'],
            gcep=row['gcep'],
        ))

    return GeneValidityResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        total_pages=(total + page_size - 1) // page_size,
    )


@router.get("/variants", response_model=VariantPathogenicityResponse)
def get_variant_pathogenicity(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    gene: Optional[str] = Query(None, description="Filter by gene symbol"),
    classification: Optional[str] = Query(None, description="Filter by classification"),
    search: Optional[str] = Query(None, description="Search variant, gene, or disease"),
    user: User = Depends(require_auth),
    conn=Depends(get_db),
):
    """Get expert-curated variant pathogenicity from ClinGen."""
    query = "SELECT * FROM clingen_variants WHERE 1=1"
    count_query = "SELECT COUNT(*) FROM clingen_variants WHERE 1=1"
    params: list = []

    if gene:
        query += " AND UPPER(gene_symbol) = UPPER(%s)"
        count_query += " AND UPPER(gene_symbol) = UPPER(%s)"
        params.append(gene)

    if classification:
        query += " AND classification = %s"
        count_query += " AND classification = %s"
        params.append(classification)

    if search:
        query += " AND (UPPER(gene_symbol) LIKE UPPER(%s) OR UPPER(disease) LIKE UPPER(%s) OR UPPER(variant_id) LIKE UPPER(%s))"
        count_query += " AND (UPPER(gene_symbol) LIKE UPPER(%s) OR UPPER(disease) LIKE UPPER(%s) OR UPPER(variant_id) LIKE UPPER(%s))"
        params.extend([f"%{search}%", f"%{search}%", f"%{search}%"])

    cursor = conn.execute(count_query, params)
    total = cursor.fetchone()[0]

    query += " ORDER BY classification DESC, gene_symbol LIMIT %s OFFSET %s"
    offset = (page - 1) * page_size
    cursor = conn.execute(query, params + [page_size, offset])

    items = []
    for row in cursor.fetchall():
        items.append(VariantPathogenicityRecord(
            id=row['id'],
            variant_id=row['variant_id'],
            gene_symbol=row['gene_symbol'],
            caid=row['caid'],
            disease=row['disease'],
            classification=row['classification'],
            criteria=row['criteria'],
            report_link=row['report_link'],
            vcep=row['vcep'],
        ))

    return VariantPathogenicityResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        total_pages=(total + page_size - 1) // page_size,
    )


@router.get("/dosage", response_model=DosageSensitivityResponse)
def get_dosage_sensitivity(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    gene: Optional[str] = Query(None, description="Filter by gene symbol"),
    search: Optional[str] = Query(None, description="Search gene"),
    user: User = Depends(require_auth),
    conn=Depends(get_db),
):
    """Get dosage sensitivity data from ClinGen."""
    query = "SELECT * FROM clingen_dosage WHERE 1=1"
    count_query = "SELECT COUNT(*) FROM clingen_dosage WHERE 1=1"
    params: list = []

    if gene:
        query += " AND UPPER(gene_symbol) = UPPER(%s)"
        count_query += " AND UPPER(gene_symbol) = UPPER(%s)"
        params.append(gene)

    if search:
        query += " AND UPPER(gene_symbol) LIKE UPPER(%s)"
        count_query += " AND UPPER(gene_symbol) LIKE UPPER(%s)"
        params.append(f"%{search}%")

    cursor = conn.execute(count_query, params)
    total = cursor.fetchone()[0]

    query += " ORDER BY gene_symbol LIMIT %s OFFSET %s"
    offset = (page - 1) * page_size
    cursor = conn.execute(query, params + [page_size, offset])

    items = []
    for row in cursor.fetchall():
        items.append(DosageSensitivityRecord(
            id=row['id'],
            gene_symbol=row['gene_symbol'],
            hgnc_id=row['hgnc_id'],
            haploinsufficiency=row['haploinsufficiency'],
            haploinsufficiency_desc=row['haploinsufficiency_desc'],
            triplosensitivity=row['triplosensitivity'],
            triplosensitivity_desc=row['triplosensitivity_desc'],
            online_report=row['online_report'],
        ))

    return DosageSensitivityResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        total_pages=(total + page_size - 1) // page_size,
    )
