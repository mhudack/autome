"""SQL escape hatch, support feedback drafts, and team goals."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import Field, create_model

from ..common import ToolArgs, ds, err
from ..registry import register
from ...services import support as SUP, support_records as REC


class QuerySqlArgs(ToolArgs):
    action: Literal["query", "tables", "describe"] = Field(
        default="query",
        description="'query' (run read-only SELECT), 'tables' (list queryable tables & row counts), or 'describe' (columns, types, and join keys for one table).",
    )
    sql: Optional[str] = Field(default=None, description="Read-only SELECT query (required for action='query').")
    table: Optional[str] = Field(default=None, description="Table name (required for action='describe').")


@register(
    name="query_sql",
    description=(
        "Explore the health database schema (action='tables' or 'describe') or run a read-only "
        "SQL SELECT query (action='query') scoped to the caller under row-level security. "
        "Respects APOE disclosure gating."
    ),
    args_model=QuerySqlArgs,
    read_only=True,
    category="sql",
    not_counted_reason="sql",
    apoe_disclosure="gated: query runs through SQL_GATED scoper + RLS; tables/describe counts run through scoper + reader role",
)
def query_sql(args: QuerySqlArgs) -> str:
    d = ds()
    if args.action == "tables":
        return d.list_tables()
    if args.action == "describe":
        if not args.table:
            return err("table is required for action='describe'.")
        return d.describe_table(name=args.table)
    if not args.sql:
        return err("sql is required for action='query'.")
    return d.run_sql_query(sql=args.sql)


# Dynamically bind kind and record_table enums to backend.services.support so
# the schema never drifts from what support / support_records accept.
_KindLiteral = Literal[tuple(SUP.KINDS)]  # type: ignore[valid-type]
_RecordTableLiteral = Literal[tuple(sorted(REC.REFERENCEABLE))]  # type: ignore[valid-type]

SendFeedbackArgs = create_model(
    "SendFeedbackArgs",
    __base__=ToolArgs,
    message=(str, Field(description="Draft message describing the bug, data issue, question, or idea.")),
    kind=(_KindLiteral, Field(default="problem", description="Feedback category (problem, question, idea, other).")),
    record_table=(Optional[_RecordTableLiteral], Field(default=None, description="Optional table name of the record being referenced.")),
    record_id=(Optional[int], Field(default=None, description="Optional numeric row ID of the referenced record.")),
)


@register(
    name="send_feedback",
    description=(
        "Save a support or feedback draft for the user to review in the app. "
        "This tool does not send anything on its own — user confirmation is required "
        "before any message is transmitted."
    ),
    args_model=SendFeedbackArgs,
    read_only=False,
    destructive=False,
    idempotent=False,
    not_counted_reason="write (a support draft, HUD-68)",
    apoe_disclosure="none: saves a support draft; a record reference to APOE is refused unless shown (support_records.check_reference)",
)
def send_feedback(args) -> str:
    # Delegate to dna_server.send_feedback which only calls create_draft (never sends).
    return ds().send_feedback(
        message=args.message,
        kind=args.kind,
        record_table=args.record_table,
        record_id=args.record_id,
    )
