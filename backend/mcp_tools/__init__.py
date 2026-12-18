"""FullDNA MCP v2 tool catalog (single source of truth)."""

from __future__ import annotations

from . import tools as _tools  # noqa: F401 — populates registry.REGISTRY
from .registry import REGISTRY as TOOL_SPECS, ToolSpec, build_exports

_EXPORTS = build_exports()

TOOLS = _EXPORTS["TOOLS"]
TOOL_DESCRIPTIONS = _EXPORTS["TOOL_DESCRIPTIONS"]
MIKE_ONLY_TOOLS = _EXPORTS["MIKE_ONLY_TOOLS"]
GLP1_TOOLS = _EXPORTS["GLP1_TOOLS"]
GRATITUDE_TOOLS = _EXPORTS["GRATITUDE_TOOLS"]
PRIVATE_TOOLS = _EXPORTS["PRIVATE_TOOLS"]
HABITS_TOOLS = _EXPORTS["HABITS_TOOLS"]
SET_EDIT_TOOLS = _EXPORTS["SET_EDIT_TOOLS"]
WIKI_WRITE_TOOLS = _EXPORTS["WIKI_WRITE_TOOLS"]
RECOMMENDATION_TOOLS = _EXPORTS["RECOMMENDATION_TOOLS"]

MCP_INSTRUCTIONS = (
    "Autome personal health & genomics MCP server. "
    "Conventions: dates are YYYY-MM-DD (date, start_date, end_date) in the user's local timezone; "
    "lookbacks use days (integer); detail='summary'|'standard'|'full' controls payload size. "
    "Respect APOE disclosure gating: when APOE is withheld, never infer it from neighboring variants "
    "(e.g. TOMM40/APOC1). An empty pathogenic variant list is never a negative result."
)

__all__ = [
    "MCP_INSTRUCTIONS",
    "TOOL_SPECS",
    "ToolSpec",
    "TOOLS",
    "TOOL_DESCRIPTIONS",
    "MIKE_ONLY_TOOLS",
    "GLP1_TOOLS",
    "GRATITUDE_TOOLS",
    "PRIVATE_TOOLS",
    "HABITS_TOOLS",
    "SET_EDIT_TOOLS",
    "WIKI_WRITE_TOOLS",
    "RECOMMENDATION_TOOLS",
]
