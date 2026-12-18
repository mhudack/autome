"""Shared helpers for the v2 MCP tool registry."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

Detail = Literal["summary", "standard", "full"]


class ToolArgs(BaseModel):
    """Base model for all v2 MCP tool arguments: reject unknown/legacy params."""

    model_config = ConfigDict(extra="forbid")

_MCP_DIR = str(Path(__file__).resolve().parent.parent.parent / "mcp_server")


def ds():
    """Return the dna_server module (adding mcp_server/ to sys.path once)."""
    if _MCP_DIR not in sys.path:
        sys.path.insert(0, _MCP_DIR)
    import dna_server
    return dna_server


def parse_result(raw: Any) -> Any:
    """Parse a JSON string returned by dna_server, or return raw as-is."""
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return raw
    return raw


def set_fields(model: Any, names: tuple[str, ...]) -> dict[str, Any]:
    """Extract only fields explicitly provided by the caller (preserving None)."""
    present = model.model_fields_set
    return {k: getattr(model, k) for k in names if k in present}


def days_to_months(days: int | None, default: int = 12) -> int:
    """Convert a day lookback into whole months (at least 1)."""
    if days is None:
        return default
    return max(1, round(days / 30.4375))


def err(message: str) -> str:
    """Consistent error string recognized by the MCP router as isError=true."""
    return f"Error: {message}"
