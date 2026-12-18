"""Supplement stack read & lifecycle management tools."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import Field

from ..common import ToolArgs, ds, err, set_fields
from ..registry import register


class SupplementsArgs(ToolArgs):
    status: Literal["current", "past", "all", "summary"] = Field(
        default="current",
        description="'current' (active stack), 'past' (stopped/paused), 'all' (full history), or 'summary' (grouped by timing/category).",
    )


@register(
    name="get_supplements",
    description="Read the user's current, past, or full supplement & medication stack, or a grouped timing summary.",
    args_model=SupplementsArgs,
    read_only=True,
    category="supplements",
)
def get_supplements(args: SupplementsArgs) -> str:
    d = ds()
    if args.status == "summary":
        return d.get_supplements_summary()
    return d.get_supplements(filter=args.status)


_DOSE_FIELDS = (
    "dose_amount", "dose_unit", "timing", "evening_amount",
    "form", "frequency", "brand", "notes",
)
_DETAIL_FIELDS = ("name", "notes", "category")


class ManageSupplementArgs(ToolArgs):
    action: Literal["add", "update_dose", "update_details", "pause", "resume", "stop", "delete"] = Field(
        description="Lifecycle mutation to perform on the supplement stack.",
    )
    supplement_id: Optional[int] = Field(
        default=None,
        description="Supplement ID (required for all actions except 'add').",
    )
    name: Optional[str] = Field(default=None, description="Supplement name (required for action='add').")
    dose_amount: Optional[float] = None
    dose_unit: Optional[str] = None
    timing: Optional[str] = None
    evening_amount: Optional[float] = None
    form: Optional[str] = None
    frequency: Optional[str] = None
    brand: Optional[str] = None
    category: Optional[str] = None
    date: Optional[str] = Field(
        default=None,
        description="Effective date (YYYY-MM-DD): start_date for add/resume, effective_date for update_dose, end_date for pause/stop.",
    )
    start_date: Optional[str] = Field(default=None, description="Explicit start date (YYYY-MM-DD) for add/resume.")
    end_date: Optional[str] = Field(default=None, description="Explicit end date (YYYY-MM-DD) for add/pause/stop.")
    notes: Optional[str] = None


@register(
    name="manage_supplement",
    description=(
        "WRITES to the health record — only call when explicitly requested by the user. "
        "Add a supplement, change its dose (preserves dose history), edit its name/category/notes, "
        "pause/resume/stop it, or delete it permanently."
    ),
    args_model=ManageSupplementArgs,
    read_only=False,
    destructive=True,
    idempotent=False,
    not_counted_reason="write",
    clearable_fields=(
        "dose_amount", "dose_unit", "timing", "evening_amount",
        "form", "frequency", "brand", "category", "notes",
    ),
)
def manage_supplement(args: ManageSupplementArgs) -> str:
    d = ds()
    a = args.action
    if a == "add":
        if not args.name:
            return err("action='add' requires name.")
        return d.add_supplement(
            name=args.name,
            dose_amount=args.dose_amount,
            dose_unit=args.dose_unit,
            timing=args.timing,
            evening_amount=args.evening_amount,
            form=args.form,
            frequency=args.frequency,
            brand=args.brand,
            category=args.category,
            start_date=args.start_date or args.date,
            end_date=args.end_date,
            notes=args.notes,
        )

    if args.supplement_id is None:
        return err(f"action='{a}' requires supplement_id.")

    if a == "update_dose":
        return d.update_supplement_dose(
            supplement_id=args.supplement_id,
            effective_date=args.date or args.start_date,
            **set_fields(args, _DOSE_FIELDS),
        )
    if a == "update_details":
        return d.update_supplement_details(
            supplement_id=args.supplement_id,
            **set_fields(args, _DETAIL_FIELDS),
        )
    if a == "pause":
        return d.pause_supplement(
            supplement_id=args.supplement_id,
            end_date=args.end_date or args.date,
            notes=args.notes,
        )
    if a == "resume":
        return d.resume_supplement(
            supplement_id=args.supplement_id,
            start_date=args.start_date or args.date,
            **set_fields(args, _DOSE_FIELDS),
        )
    if a == "stop":
        return d.stop_supplement(
            supplement_id=args.supplement_id,
            end_date=args.end_date or args.date,
            notes=args.notes,
        )
    return d.delete_supplement(supplement_id=args.supplement_id)
