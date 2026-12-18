"""Single-source Pydantic-backed MCP tool registry.

Each tool is declared once with its Pydantic argument model, description,
MCP 2025 annotations, activation category, feature/privacy gate, error
scrubbing rule, and APOE disclosure note. `inputSchema`, validation,
`TOOLS`, `TOOL_DESCRIPTIONS`, and all gate sets are derived from here so
schemas and implementations cannot drift.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any, Callable, Optional

from pydantic import BaseModel, ValidationError


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    handler: Callable[[Any], Any]
    read_only: bool = True
    destructive: bool = False
    idempotent: bool = True
    open_world: bool = False
    category: Optional[str] = None          # static activation source, "sql", "biometrics", or None
    not_counted_reason: Optional[str] = None
    gate: Optional[str] = None              # "mike_only" | "glp1" | "gratitude" | "habits"
    private: bool = False                   # zero telemetry, excluded from $mcp_tool_count
    scrub_group: Optional[str] = None       # "glp1" | "gratitude" | "recommendations" | "sets" | "wiki"
    apoe_disclosure: Optional[str] = None   # decision recorded in backend/services/disclosure.py
    direct_fn: Optional[Callable[..., Any]] = None  # optional underlying fn when direct wrapping is needed
    clearable_fields: tuple[str, ...] = ()  # optional fields where explicit null clears the stored value

    @property
    def annotations(self) -> dict[str, bool]:
        return {
            "readOnlyHint": self.read_only,
            "destructiveHint": self.destructive,
            "idempotentHint": self.idempotent,
            "openWorldHint": self.open_world,
        }


REGISTRY: dict[str, ToolSpec] = {}

_VALID_GATES = frozenset({"mike_only", "glp1", "gratitude", "habits"})
_VALID_SCRUB_GROUPS = frozenset({"glp1", "gratitude", "recommendations", "sets", "wiki"})


def _resolve_node(node: Any, defs: dict[str, Any]) -> Any:
    """Inline $ref and flatten Pydantic v2 Optional anyOf=[T, null] shapes."""
    if isinstance(node, list):
        return [_resolve_node(item, defs) for item in node]
    if not isinstance(node, dict):
        return node

    if "$ref" in node:
        ref_name = node["$ref"].rsplit("/", 1)[-1]
        resolved = _resolve_node(copy.deepcopy(defs.get(ref_name, {})), defs)
        # Preserve sibling metadata (e.g. description) if any
        for k, v in node.items():
            if k != "$ref" and k not in resolved:
                resolved[k] = _resolve_node(v, defs)
        return resolved

    out: dict[str, Any] = {}
    for k, v in node.items():
        if k in ("$defs", "title"):
            continue
        if k == "properties" and isinstance(v, dict):
            out[k] = {prop_name: _resolve_node(prop_schema, defs) for prop_name, prop_schema in v.items()}
            continue
        out[k] = _resolve_node(v, defs)

    # Flatten `anyOf: [<schema>, {"type": "null"}]` emitted for Optional[T]
    any_of = out.get("anyOf")
    if isinstance(any_of, list):
        non_null = [branch for branch in any_of if branch != {"type": "null"}]
        if len(non_null) == 1:
            merged = dict(non_null[0])
            for k, v in out.items():
                if k != "anyOf" and k not in merged:
                    merged[k] = v
            out = merged

    # Drop explicit `"default": null` to keep schemas compact
    if out.get("default") is None and "default" in out:
        del out["default"]

    return out


def clean_input_schema(
    model: type[BaseModel],
    clearable_fields: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Generate a compact, flat JSON Schema for an MCP tool's inputSchema."""
    raw = model.model_json_schema()
    defs = raw.get("$defs") or {}
    schema = _resolve_node(raw, defs)
    schema.setdefault("type", "object")
    props = schema.setdefault("properties", {})
    for field_name in clearable_fields:
        prop = props.get(field_name)
        if not isinstance(prop, dict):
            continue
        t = prop.get("type")
        if isinstance(t, str):
            prop["type"] = [t, "null"]
        elif isinstance(t, list) and "null" not in t:
            prop["type"] = [*t, "null"]
        if isinstance(prop.get("enum"), list) and None not in prop["enum"]:
            prop["enum"] = [*prop["enum"], None]
    return schema


def _format_validation_error(err: ValidationError) -> str:
    parts = []
    for e in err.errors():
        loc = ".".join(str(p) for p in e.get("loc", ()))
        msg = e.get("msg", "invalid value")
        parts.append(f"{loc}: {msg}" if loc else msg)
    return "Error: Invalid arguments — " + "; ".join(parts)


def make_callable(spec: ToolSpec) -> Callable[..., Any]:
    """Wrap a ToolSpec handler as a kwargs-accepting function validated by Pydantic."""
    if spec.direct_fn is not None:
        return spec.direct_fn

    def _run(**kwargs: Any) -> Any:
        try:
            parsed = spec.args_model.model_validate(kwargs)
        except ValidationError as exc:
            return _format_validation_error(exc)
        return spec.handler(parsed)

    _run.__name__ = spec.name
    _run.__doc__ = spec.description
    _run.__tool_spec__ = spec  # type: ignore[attr-defined]
    return _run


def register(
    *,
    name: str,
    description: str,
    args_model: type[BaseModel],
    read_only: bool = True,
    destructive: bool = False,
    idempotent: bool = True,
    open_world: bool = False,
    category: Optional[str] = None,
    not_counted_reason: Optional[str] = None,
    gate: Optional[str] = None,
    private: bool = False,
    scrub_group: Optional[str] = None,
    apoe_disclosure: Optional[str] = None,
    direct_fn: Optional[Callable[..., Any]] = None,
    clearable_fields: tuple[str, ...] = (),
) -> Callable[[Callable[[Any], Any]], Callable[[Any], Any]]:
    """Register a tool in the single-source MCP registry."""
    if gate is not None and gate not in _VALID_GATES:
        raise ValueError(f"Unknown MCP gate {gate!r} on tool {name!r}")
    if scrub_group is not None and scrub_group not in _VALID_SCRUB_GROUPS:
        raise ValueError(f"Unknown MCP scrub_group {scrub_group!r} on tool {name!r}")
    if gate in ("glp1", "gratitude") and not private:
        raise ValueError(f"Private gate {gate!r} on tool {name!r} must set private=True")

    def decorator(fn: Callable[[Any], Any]) -> Callable[[Any], Any]:
        if name in REGISTRY:
            raise ValueError(f"Duplicate MCP tool registration: {name}")
        REGISTRY[name] = ToolSpec(
            name=name,
            description=description,
            args_model=args_model,
            handler=fn,
            read_only=read_only,
            destructive=destructive,
            idempotent=idempotent,
            open_world=open_world,
            category=category,
            not_counted_reason=not_counted_reason,
            gate=gate,
            private=private,
            scrub_group=scrub_group,
            apoe_disclosure=apoe_disclosure,
            direct_fn=direct_fn,
            clearable_fields=clearable_fields,
        )
        return fn

    return decorator


def build_exports() -> dict[str, Any]:
    """Derive TOOLS, TOOL_DESCRIPTIONS, and all gate/scrub sets from REGISTRY."""
    tools: dict[str, Callable[..., Any]] = {}
    descriptions: dict[str, dict[str, Any]] = {}
    mike_only: set[str] = set()
    glp1: set[str] = set()
    gratitude: set[str] = set()
    private: set[str] = set()
    habits: set[str] = set()
    set_edit: set[str] = set()
    wiki_write: set[str] = set()
    recommendations: set[str] = set()

    for name, spec in REGISTRY.items():
        tools[name] = make_callable(spec)
        descriptions[name] = {
            "description": spec.description,
            "inputSchema": clean_input_schema(spec.args_model, spec.clearable_fields),
            "annotations": spec.annotations,
        }
        if spec.gate == "mike_only":
            mike_only.add(name)
        elif spec.gate == "glp1":
            glp1.add(name)
        elif spec.gate == "gratitude":
            gratitude.add(name)
        elif spec.gate == "habits":
            habits.add(name)
        if spec.private:
            private.add(name)
        if spec.scrub_group == "sets":
            set_edit.add(name)
        elif spec.scrub_group == "wiki":
            wiki_write.add(name)
        elif spec.scrub_group == "recommendations":
            recommendations.add(name)

    return {
        "TOOLS": tools,
        "TOOL_DESCRIPTIONS": descriptions,
        "MIKE_ONLY_TOOLS": frozenset(mike_only),
        "GLP1_TOOLS": frozenset(glp1),
        "GRATITUDE_TOOLS": frozenset(gratitude),
        "PRIVATE_TOOLS": frozenset(private),
        "HABITS_TOOLS": frozenset(habits),
        "SET_EDIT_TOOLS": frozenset(set_edit),
        "WIKI_WRITE_TOOLS": frozenset(wiki_write),
        "RECOMMENDATION_TOOLS": frozenset(recommendations),
    }
