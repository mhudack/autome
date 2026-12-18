"""Health briefing & personal profile tools."""

from __future__ import annotations

import json
from typing import Literal, Optional

from pydantic import Field

from ..common import ToolArgs, ds, parse_result
from ..registry import register


class HealthBriefingArgs(ToolArgs):
    include_stats: bool = Field(
        default=False,
        description="Also include database record counts and freshness stats.",
    )
    include_correlations: bool = Field(
        default=False,
        description="Also include statistically verified cross-record correlations (fast-moving daily/lagged, labs & interventions, and genetics × record).",
    )


@register(
    name="get_health_briefing",
    description=(
        "Get a comprehensive overview of the user's health profile (personal conditions, "
        "family history, questionnaire, notes) and optionally database counts/freshness "
        "or statistically verified cross-record correlations. Good starting point for broad health questions."
    ),
    args_model=HealthBriefingArgs,
    read_only=True,
    not_counted_reason="meta",
    apoe_disclosure="gated: summary is user-entered history; include_stats uses _apoe_hidden variant counts; include_correlations runs through correlations APOE gating",
)
def get_health_briefing(args: HealthBriefingArgs) -> str:
    d = ds()
    summary = parse_result(d.get_health_summary())
    if not args.include_stats and not args.include_correlations:
        return json.dumps(summary) if isinstance(summary, (dict, list)) else str(summary)
    out = dict(summary) if isinstance(summary, dict) else {"summary": summary}
    if args.include_stats:
        stats = parse_result(d.get_database_stats())
        out["database_stats"] = stats
        if "data_version" not in out and isinstance(stats, dict) and "data_version" in stats:
            out["data_version"] = stats["data_version"]
    if args.include_correlations:
        corr = parse_result(d.get_correlations())
        out["correlations"] = corr
        if "data_version" not in out and isinstance(corr, dict) and "data_version" in corr:
            out["data_version"] = corr["data_version"]
    return json.dumps(out)


ProfileSection = Literal["conditions", "family_history", "questionnaire", "notes", "actions"]


class HealthProfileArgs(ToolArgs):
    sections: Optional[list[ProfileSection]] = Field(
        default=None,
        description="Profile sections to fetch (default: all).",
    )
    note_type: Optional[str] = Field(
        default=None,
        description="Filter health notes by type ('general', 'allergy', 'surgery', 'medication', 'lifestyle', 'other').",
    )
    action_status: Optional[Literal["open", "done", "dismissed", "snoozed", "all"]] = Field(
        default=None,
        description="Filter health actions by status (default 'open').",
    )


@register(
    name="get_health_profile",
    description=(
        "Read structured personal health history: diagnosed conditions, family medical history, "
        "lifestyle questionnaire, health notes, and personalized health actions."
    ),
    args_model=HealthProfileArgs,
    read_only=True,
    category="medical",
    apoe_disclosure="gated: actions run through action_exclude_sql + drop_apoe_insights",
)
def get_health_profile(args: HealthProfileArgs) -> str:
    d = ds()
    wanted = args.sections or ["conditions", "family_history", "questionnaire", "notes", "actions"]
    if len(wanted) == 1:
        sec = wanted[0]
        if sec == "conditions":
            return d.get_personal_conditions()
        if sec == "family_history":
            return d.get_family_history()
        if sec == "questionnaire":
            return d.get_health_questionnaire()
        if sec == "notes":
            return d.get_health_notes(note_type=args.note_type)
        if sec == "actions":
            return d.get_health_actions(status=args.action_status or "open")

    out: dict = {}
    data_version = None
    for sec in wanted:
        if sec == "conditions":
            val = parse_result(d.get_personal_conditions())
        elif sec == "family_history":
            val = parse_result(d.get_family_history())
        elif sec == "questionnaire":
            val = parse_result(d.get_health_questionnaire())
        elif sec == "notes":
            val = parse_result(d.get_health_notes(note_type=args.note_type))
        elif sec == "actions":
            val = parse_result(d.get_health_actions(status=args.action_status or "open"))
        else:
            continue
        if isinstance(val, dict) and "data_version" in val and data_version is None:
            data_version = val["data_version"]
        out[sec] = val
    if data_version is not None:
        out["data_version"] = data_version
    return json.dumps(out)
