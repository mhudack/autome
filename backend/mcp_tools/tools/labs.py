"""Blood tests / lab biomarkers and medical document tools."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import Field

from ..common import ToolArgs, ds, err
from ..registry import register


class LabsArgs(ToolArgs):
    view: Literal["latest", "summary", "results", "flagged", "trend", "biomarkers"] = Field(
        default="latest",
        description=(
            "'latest' (most recent test panel), 'summary' (all test dates & counts), "
            "'results' (filtered biomarker rows), 'flagged' (out-of-range results), "
            "'trend' (longitudinal history for one biomarker), or 'biomarkers' (list available biomarkers)."
        ),
    )
    date: Optional[str] = Field(default=None, description="Blood test date (YYYY-MM-DD) for view='results'.")
    biomarker: Optional[str] = Field(
        default=None,
        description="Biomarker name for view='trend' (e.g. 'ApoB', 'HbA1c', 'Vitamin D').",
    )
    category: Optional[str] = Field(default=None, description="Category filter for view='results' or 'biomarkers'.")
    flag: Optional[Literal["H", "L", "A"]] = Field(
        default=None,
        description="Flag filter for view='flagged': 'H' (high), 'L' (low), or 'A' (abnormal).",
    )
    limit: int = Field(default=100, description="Maximum rows for view='results'.")


@register(
    name="get_labs",
    description=(
        "Read blood test panels, flagged out-of-range markers, biomarker lists, or longitudinal "
        "trends for a single biomarker."
    ),
    args_model=LabsArgs,
    read_only=True,
    category="labs",
)
def get_labs(args: LabsArgs) -> str:
    d = ds()
    v = args.view
    if v == "summary":
        return d.get_blood_test_summary()
    if v == "latest":
        return d.get_latest_blood_test()
    if v == "flagged":
        return d.get_flagged_blood_results(flag=args.flag)
    if v == "biomarkers":
        return d.list_biomarkers(category=args.category)
    if v == "trend":
        if not args.biomarker:
            return err("biomarker is required for view='trend'.")
        return d.get_biomarker_trend(biomarker_name=args.biomarker)
    return d.get_blood_test_results(test_date=args.date, category=args.category, limit=args.limit)


class MedicalDocumentsArgs(ToolArgs):
    document_id: Optional[int] = Field(
        default=None,
        description="Document ID to fetch full extracted text and metadata (omit to list documents).",
    )
    category: Optional[str] = Field(default=None, description="Filter by category when listing.")
    limit: int = Field(default=50, description="Max documents to list.")


@register(
    name="get_medical_documents",
    description="List stored medical documents/notes or read a specific document's full text by document_id.",
    args_model=MedicalDocumentsArgs,
    read_only=True,
    category="medical",
)
def get_medical_documents(args: MedicalDocumentsArgs) -> str:
    d = ds()
    if args.document_id is not None:
        return d.get_medical_document(document_id=args.document_id)
    return d.list_medical_documents(category=args.category, limit=args.limit)


class AddMedicalDocumentArgs(ToolArgs):
    title: str = Field(description="Document or note title.")
    body: Optional[str] = Field(default=None, description="Markdown/plain-text body (required unless pdf_base64 is provided).")
    pdf_base64: Optional[str] = Field(default=None, description="Base64-encoded PDF file to attach and extract text from.")
    date: Optional[str] = Field(default=None, description="Document date (YYYY-MM-DD).")
    category: Optional[Literal["note", "letter", "report", "referral", "result"]] = Field(
        default=None,
        description="Document category: 'note', 'letter', 'report', 'referral', or 'result' (defaults to 'note' for text notes, 'letter' for PDFs).",
    )
    source: Optional[str] = Field(default=None, description="Provider, clinic, or origin.")


@register(
    name="add_medical_document",
    description="Store a new medical note (body) or PDF medical document (pdf_base64) in the user's record.",
    args_model=AddMedicalDocumentArgs,
    read_only=False,
    destructive=False,
    idempotent=False,
    not_counted_reason="write",
)
def add_medical_document(args: AddMedicalDocumentArgs) -> str:
    d = ds()
    if args.pdf_base64:
        return d.add_medical_document_pdf(
            title=args.title,
            pdf_base64=args.pdf_base64,
            body=args.body,
            doc_date=args.date,
            category=args.category or "letter",
            source=args.source,
        )
    if not args.body:
        return err("Provide body or pdf_base64.")
    return d.add_medical_note(
        title=args.title,
        body=args.body,
        doc_date=args.date,
        category=args.category or "note",
        source=args.source,
    )
