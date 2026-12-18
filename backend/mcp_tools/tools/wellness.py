"""Habits, mood, GLP-1 (private), and gratitude (private) tools."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import Field

from ..common import ToolArgs, days_to_months, ds, err
from ..registry import register


class HabitsArgs(ToolArgs):
    view: Literal["list", "summary", "completions"] = Field(
        default="list",
        description="'list' (habits with rolling 7-day counts & day streaks), 'summary' (completion rates), or 'completions' (daily log).",
    )
    habit_id: Optional[int] = Field(default=None, description="Filter completions by habit_id (for view='completions').")
    days: int = Field(default=30, description="Lookback window in days (for view='completions').")
    include_archived: bool = Field(default=False, description="Include archived habits (for view='list').")


@register(
    name="get_habits",
    description=(
        "Read tracked habits, rolling 7-day completion counts, day streaks, summary rates, "
        "or daily completion logs."
    ),
    args_model=HabitsArgs,
    read_only=True,
    category="habits",
    gate="habits",
)
def get_habits(args: HabitsArgs) -> str:
    d = ds()
    if args.view == "summary":
        return d.get_habits_summary()
    if args.view == "completions":
        return d.get_habit_completions(habit_id=args.habit_id, days=args.days)
    return d.get_habits(include_archived=args.include_archived)


class MoodArgs(ToolArgs):
    view: Literal["summary", "history"] = Field(
        default="summary",
        description="'summary' (latest PHQ-9/GAD-7 & check-in status) or 'history' (assessment & mood history).",
    )
    days: Optional[int] = Field(
        default=None,
        description="Lookback window in days for view='history' (default ~365 days / 12 months).",
    )


@register(
    name="get_mood",
    description="Read mood & mental health assessments (PHQ-9 low mood, GAD-7 anxiety, and check-in history).",
    args_model=MoodArgs,
    read_only=True,
    category="mood",
)
def get_mood(args: MoodArgs) -> str:
    d = ds()
    if args.view == "history":
        return d.get_mood_history(months=days_to_months(args.days, default=12))
    return d.get_mood_summary()


class Glp1ReadArgs(ToolArgs):
    start_date: Optional[str] = Field(default=None, description="Start date (YYYY-MM-DD).")
    end_date: Optional[str] = Field(default=None, description="End date (YYYY-MM-DD).")


@register(
    name="get_glp1",
    description="Read GLP-1 regimen, dose log, estimated pharmacokinetics, and logged symptoms.",
    args_model=Glp1ReadArgs,
    read_only=True,
    not_counted_reason="private (HUD-140)",
    gate="glp1",
    private=True,
    scrub_group="glp1",
)
def get_glp1(args: Glp1ReadArgs) -> str:
    return ds().get_glp1_log(start_date=args.start_date, end_date=args.end_date)


class LogGlp1Args(ToolArgs):
    kind: Literal["dose", "symptom"] = Field(description="Log a GLP-1 'dose' or a 'symptom'.")
    regimen_id: Optional[int] = Field(default=None, description="Regimen ID (for kind='dose'; defaults to active regimen).")
    status: Literal["taken", "late", "missed"] = Field(default="taken", description="Dose status (for kind='dose'): taken, late, or missed.")
    taken_at: Optional[str] = Field(default=None, description="ISO timestamp when dose was taken.")
    tz: Optional[str] = Field(default=None, description="IANA timezone (e.g. 'Europe/London').")
    date: Optional[str] = Field(default=None, description="Local date (YYYY-MM-DD; required for missed doses, optional for symptoms).")
    site: Optional[str] = Field(
        default=None,
        description="Injection site for kind='dose' (abdomen_left, abdomen_right, thigh_left, thigh_right, upper_arm_left, upper_arm_right).",
    )
    note: Optional[str] = Field(default=None, description="Optional note (for kind='dose').")
    client_id: Optional[str] = Field(default=None, description="UUID idempotency key (for kind='dose').")
    symptom: Optional[str] = Field(
        default=None,
        description="Symptom for kind='symptom' (nausea, vomiting, diarrhea, constipation, heartburn, fatigue, headache, abdominal_pain, cannot_keep_fluids_down).",
    )
    severity: Optional[int] = Field(
        default=None,
        description="Symptom severity for kind='symptom': 0=none, 1=mild, 2=moderate, 3=severe.",
    )


@register(
    name="log_glp1",
    description=(
        "Log a GLP-1 medication dose (kind='dose') or side-effect symptom (kind='symptom'). "
        "Record only what the user tells you — never suggest a dose, timing, or injection site. "
        "If they describe severe abdominal pain, vomiting, or inability to keep fluids down, advise contacting a clinician promptly."
    ),
    args_model=LogGlp1Args,
    read_only=False,
    destructive=False,
    idempotent=False,
    not_counted_reason="write",
    gate="glp1",
    private=True,
    scrub_group="glp1",
)
def log_glp1(args: LogGlp1Args) -> str:
    d = ds()
    if args.kind == "symptom":
        if not args.symptom or args.severity is None:
            return err("kind='symptom' requires symptom and severity.")
        return d.log_glp1_symptom(symptom=args.symptom, severity=args.severity, date=args.date)
    return d.log_glp1_dose(
        regimen_id=args.regimen_id,
        status=args.status,
        taken_at=args.taken_at,
        tz=args.tz,
        local_date=args.date,
        site=args.site,
        note=args.note,
        client_id=args.client_id,
    )


class GratitudeArgs(ToolArgs):
    start_date: Optional[str] = Field(default=None, description="Start date (YYYY-MM-DD).")
    end_date: Optional[str] = Field(default=None, description="End date (YYYY-MM-DD).")
    days: Optional[int] = Field(default=None, description="Days to look back (default 7 when dates omitted).")


@register(
    name="get_gratitude",
    description="Read the user's private gratitude journal entries.",
    args_model=GratitudeArgs,
    read_only=True,
    not_counted_reason="private (HUD-320)",
    gate="gratitude",
    private=True,
    scrub_group="gratitude",
)
def get_gratitude(args: GratitudeArgs) -> str:
    return ds().get_gratitude_entries(
        start_date=args.start_date,
        end_date=args.end_date,
        days=7 if args.days is None else args.days,
    )
