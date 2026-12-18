"""Writing a parsed array genome (spec §1, §3 load; §7 R10).

The only writer is the canonical loader, `genome_store.load_genome`, in its
atomic mode: one transaction under the per-user advisory lock, so a failed
or cancelled import never shows a partial genome. It applies §1's rule: an
array arriving behind whole-genome data writes no `variants` rows and records
concordance on its own (non-primary) source row.

The downstream chain (QC, annotations, APOE, PharmCAT, PRS, insights) is the
upload worker's job, not this function's, so the import kit can drive `load`
against a fake connection.
"""

from __future__ import annotations

from typing import Any, Optional

from ..contract import ImportContext, ImportSummary, ParseResult, WouldOverwrite

COLUMNS = ("chrom", "pos", "rsid", "ref", "alt", "genotype", "zygosity", "user_id",
           "assay", "strand_ambiguous", "no_call_reason")
BATCH = 50_000


def _esc(v: Any) -> str:
    if v is None:
        return "\\N"
    if isinstance(v, bool):
        return "t" if v else "f"
    return str(v).replace("\\", "\\\\").replace("\t", " ").replace("\n", " ").replace("\r", " ")


def copy_lines(result: ParseResult, user_id: int) -> list[str]:
    lines = []
    for rec in result.records:
        if rec.table != "variants":
            continue
        v = rec.values
        if int(v["user_id"]) != int(user_id):
            raise ValueError("a parsed record belongs to a different person than the import")
        lines.append("\t".join(_esc(v.get(c)) for c in COLUMNS))
    return lines


def source_of(result: ParseResult, ctx: ImportContext):
    from ...genome_store import GenomeSource
    src = next((r for r in result.records if r.table == "genome_sources"), None)
    if src is None:
        raise ValueError("parse result has no genome_sources record")
    v = src.values
    if int(v["user_id"]) != int(ctx.user_id):
        raise ValueError("the source record belongs to a different person than the import")
    return GenomeSource(kind="array", vendor=v.get("vendor"), chip=v.get("chip"),
                        build_in=v.get("build_in") or "GRCh37", file_sha256=v.get("file_sha256"),
                        job_id=ctx.options.get("job_id"), counts=dict(v.get("counts") or {}),
                        coverage=dict(v.get("coverage") or {}), sex_inferred=v.get("sex_inferred"))


def load(conn, result: ParseResult, ctx: ImportContext) -> ImportSummary:
    """Write the parse result for `ctx.user_id`. `conn` is a raw psycopg2
    connection (or anything with its `cursor/commit/rollback` surface); None
    takes one from the pool. `ctx.options`: `job_id` (recorded on the source
    row), `replace` (False refuses to replace an existing array genome with
    WouldOverwrite; default replaces, as spec §1 says), `log`."""
    from ...genome_store import load_genome

    log = ctx.options.get("log") or (lambda _m: None)
    user_id = ctx.user_id
    lines = copy_lines(result, user_id)
    source = source_of(result, ctx)

    def before_replace():
        if ctx.options.get("replace") is False:
            raise WouldOverwrite("This person already has a genome; importing would replace it.")

    owned = conn is None
    if owned:
        from ....database import get_raw_connection
        conn = get_raw_connection()
    try:
        outcome = load_genome(
            conn, user_id, source,
            (lines[i:i + BATCH] for i in range(0, len(lines), BATCH)), COLUMNS,
            log=log, atomic=True, drop_indexes=False, clear_bundles=True,
            before_replace=before_replace)
    finally:
        if owned:
            from ....database import return_raw_connection
            return_raw_connection(conn)

    s = result.summary
    out = ImportSummary(parsed=s.parsed, stored=s.stored, skipped=dict(s.skipped),
                        warnings=list(s.warnings), detected=dict(s.detected))
    out.detected.update({"primary": outcome.primary, "source_id": outcome.source_id,
                         "rows_written": outcome.rows, "replaced": outcome.replaced_kind})
    if outcome.concordance:
        c = outcome.concordance
        out.detected["concordance"] = {k: c.get(k) for k in ("sites", "agree", "rate", "sample_mismatch", "against")}
    if not outcome.primary:
        out.warnings.append("kept behind the whole genome: concordance recorded, no variants written")
    return out
