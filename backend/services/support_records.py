"""Which records a support request may point at, and how one is read (HUD-68).

A report sent from the record in question carries a reference to it — a
table and an integer id — never a copy. An operator reads the record only
under the person's grant, only through `GET /api/operator/support/{id}/granted`,
and only through the resolvers below:

* REFERENCEABLE: table -> Spec. Hard-coded. A table that is not here cannot
  be referenced, and so cannot be granted or read. Each Spec lists its
  columns explicitly: no file paths, no raw JSON, nothing matching
  account_data._SECRET_COLUMN (test_support.py checks all three).
* IMPORT_SCOPES: the imports a record can belong to (upload_jobs,
  nutrition_imports, genome_sources), each with its own fixed reader. A
  genome import is the source, its job and its counts, never variant rows:
  variants are granted one record at a time (security review S4).

Ownership is checked in every query (`user_id = %s`, or through the parent
row), at creation and again on every read. "Missing" and "not yours" are the
same answer.

APOE (HUD-66): every spec has a gate. A record the gate says is about APOE
can be referenced only while the owner's preference is `show`; if they hide
APOE after granting, the read returns `hidden_by_preference` instead of the
row. The gate runs at read time, from the owner's preference as it is then.

Everything here takes the app's connection (`%s` placeholders) and the
owner's user id, and never commits.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Callable, Optional

from . import disclosure as DISC

# Rows an import read returns at most, per table. The import's own row and
# its counts always come back; the person's imported entries are capped.
IMPORT_ROW_CAP = 500


@dataclass(frozen=True)
class Spec:
    table: str
    noun: str                       # what the record is, for the person and the operator
    columns: tuple                  # returned to the operator, explicitly
    date_column: Optional[str] = None
    parent: Optional[tuple] = None  # (parent table, this table's key into it)
    gate: str = "none"              # 'none' | 'row' | 'insight' | 'text'
    gate_columns: tuple = ()        # read for the gate, never returned
    label_column: Optional[str] = None
    # (import table, column on this row holding the import's id) — or a
    # callable(conn, owner_id, row) -> import id for imports found another way.
    import_via: Optional[tuple] = None


def _upload_job_for_sha(conn, owner_id: int, row: dict) -> Optional[str]:
    sha = row.get("file_sha256")
    if not sha:
        return None
    r = conn.execute("SELECT id FROM upload_jobs WHERE user_id = %s AND file_sha256 = %s "
                     "ORDER BY created_at DESC LIMIT 1", (owner_id, sha)).fetchone()
    return str(r["id"]) if r else None


def _upload_job_for_report(conn, owner_id: int, row: dict) -> Optional[str]:
    rep = conn.execute("SELECT file_sha256 FROM blood_test_reports WHERE id = %s AND user_id = %s",
                       (row.get("report_id"), owner_id)).fetchone()
    return _upload_job_for_sha(conn, owner_id, dict(rep)) if rep else None


_BLOOD_RESULT_COLUMNS = (
    "id", "report_id", "biomarker_name", "biomarker_category", "value", "unit",
    "reference_low", "reference_high", "flag", "flag_critical", "canonical_id", "assay",
    "sample_condition", "original_name", "original_unit", "original_value", "unresolved",
    "value_comparator", "unit_inferred",
)
_BLOOD_REPORT_COLUMNS = ("id", "test_date", "lab_name", "parser", "date_source", "file_sha256",
                         "created_at")
_FOOD_COLUMNS = (
    "id", "log_date", "meal", "food_id", "food_name", "servings", "calories", "protein", "carbs",
    "fat", "fiber", "sugar", "sodium", "caffeine", "alcohol_drinks", "source", "import_id",
    "source_meal", "granularity", "created_at",
)
_JOB_COLUMNS = ("id", "job_type", "status", "progress_current", "progress_total", "error_code",
                "status_line", "created_at", "started_at", "completed_at")


REFERENCEABLE: dict[str, Spec] = {
    "blood_test_reports": Spec(
        "blood_test_reports", "blood test", _BLOOD_REPORT_COLUMNS, date_column="test_date",
        import_via=("upload_jobs", _upload_job_for_sha)),
    "blood_test_results": Spec(
        "blood_test_results", "blood test result", _BLOOD_RESULT_COLUMNS,
        parent=("blood_test_reports", "report_id"), label_column="biomarker_name",
        import_via=("upload_jobs", _upload_job_for_report)),
    "variants": Spec(
        "variants", "variant", (
            "id", "chrom", "pos", "rsid", "ref", "alt", "qual", "filter", "genotype", "zygosity",
            "allele_freq", "depth", "genotype_quality", "source_id", "assay", "strand_ambiguous",
            "no_call_reason", "created_at"),
        gate="row", label_column="rsid", import_via=("genome_sources", "source_id")),
    "pharmcat_diplotypes": Spec(
        "pharmcat_diplotypes", "gene result", (
            "id", "gene", "diplotype", "phenotype", "activity_score", "status", "tool_version",
            "generated_at", "n_positions_missing", "input_source", "assay", "positions_total",
            "positions_assayed", "coverage_note"),
        date_column="generated_at", gate="row", label_column="gene"),
    "food_log": Spec(
        "food_log", "food log entry", _FOOD_COLUMNS, date_column="log_date",
        import_via=("nutrition_imports", "import_id")),
    "manual_workouts": Spec(
        "manual_workouts", "workout", (
            "id", "name", "start_time", "end_time", "duration_seconds", "status", "calories",
            "timezone", "source", "source_app", "activity_type", "average_heart_rate",
            "max_heart_rate", "notes", "created_at"),
        date_column="start_time"),
    "strong_workouts": Spec(
        "strong_workouts", "workout", (
            "id", "date", "start_time", "name", "duration_seconds", "exercise_count", "set_count",
            "total_volume", "calories"),
        date_column="date"),
    "dna_insights": Spec(
        "dna_insights", "insight", (
            "id", "domain", "title", "verdict", "confidence", "body", "action", "summary",
            "technical_detail", "what_would_change", "evidence_tier", "tier_rule",
            "annotation_set", "prompt_version", "model", "min_depth", "mean_depth", "generated_at"),
        date_column="generated_at", gate="insight", gate_columns=("sources", "data_refs")),
    "life_insights": Spec(
        "life_insights", "insight", (
            "id", "domain", "title", "verdict", "confidence", "leverage", "body", "action",
            "generated_at"),
        date_column="generated_at", gate="insight", gate_columns=("evidence", "data_refs")),
}

IMPORT_NOUNS = {
    "upload_jobs": "upload",
    "nutrition_imports": "nutrition import",
    "genome_sources": "genome import",
}


class RecordUnavailable(Exception):
    """The record doesn't exist, isn't the owner's, or can't be referenced.
    One answer for all three (security review S8)."""


# ─── Values ───────────────────────────────────────────────────────────


def _plain(v: Any) -> Any:
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (bytes, bytearray, memoryview)):
        return None
    return v


def _row(r, columns) -> dict:
    d = dict(r)
    return {c: _plain(d.get(c)) for c in columns}


def _as_date(v: Any) -> Optional[date]:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if isinstance(v, str) and len(v) >= 10:
        try:
            return date.fromisoformat(v[:10])
        except ValueError:
            return None
    return None


def us_date(v: Any) -> Optional[str]:
    """Aug 14, 2026 (CLAUDE.md: en-US)."""
    d = _as_date(v)
    return f"{d:%b} {d.day}, {d.year}" if d else None


def parse_id(v: Any) -> int:
    """An integer id, or RecordUnavailable. Booleans and floats aren't ids."""
    if isinstance(v, bool):
        raise RecordUnavailable()
    if isinstance(v, int):
        n = v
    elif isinstance(v, str) and v.strip().isdigit() and len(v.strip()) <= 18:
        n = int(v.strip())
    else:
        raise RecordUnavailable()
    if n <= 0 or n > 2 ** 62:
        raise RecordUnavailable()
    return n


# ─── Reading one record ───────────────────────────────────────────────


def _select(spec: Spec, extra: tuple = ()) -> str:
    cols = list(dict.fromkeys(spec.columns + spec.gate_columns + extra))
    if spec.parent:
        ptable, key = spec.parent
        return (f"SELECT {', '.join('c.' + c for c in cols)} FROM {spec.table} c "
                f"JOIN {ptable} p ON p.id = c.{key} WHERE c.id = %s AND p.user_id = %s")
    return f"SELECT {', '.join(cols)} FROM {spec.table} WHERE id = %s AND user_id = %s"


def fetch(conn, owner_id: int, table: str, rid: Any) -> tuple[Spec, dict]:
    """The owner's record, with the gate's columns, or RecordUnavailable."""
    spec = REFERENCEABLE.get(table) if isinstance(table, str) else None
    if spec is None:
        raise RecordUnavailable()
    rid = parse_id(rid)
    extra = ()
    if spec.import_via and isinstance(spec.import_via[1], str):
        extra = (spec.import_via[1],)
    if spec.parent:
        extra = extra + (spec.parent[1],)
    r = conn.execute(_select(spec, extra), (rid, owner_id)).fetchone()
    if not r:
        raise RecordUnavailable()
    return spec, dict(r)


def is_apoe(spec: Spec, row: dict) -> bool:
    if spec.gate == "row":
        return DISC.row_is_apoe(row)
    if spec.gate == "insight":
        return DISC.insight_is_apoe(row) or DISC.mentions_apoe(
            *(row.get(c) for c in spec.gate_columns))
    return False


def _date_of(conn, owner_id: int, spec: Spec, row: dict) -> Optional[str]:
    if spec.date_column:
        return us_date(row.get(spec.date_column))
    if spec.parent and spec.parent[0] == "blood_test_reports":
        p = conn.execute("SELECT test_date FROM blood_test_reports WHERE id = %s AND user_id = %s",
                         (row.get(spec.parent[1]), owner_id)).fetchone()
        return us_date(p["test_date"]) if p else None
    return None


def import_of(conn, owner_id: int, spec: Spec, row: dict) -> Optional[tuple[str, str]]:
    """(import table, import id) for the import this record came from, if
    it came from one the owner still has."""
    if not spec.import_via:
        return None
    itable, how = spec.import_via
    iid = how(conn, owner_id, row) if callable(how) else row.get(how)
    if iid in (None, ""):
        return None
    # The import must exist and be the owner's.
    if itable == "upload_jobs":
        ok = conn.execute("SELECT 1 FROM upload_jobs WHERE id = %s AND user_id = %s",
                          (str(iid), owner_id)).fetchone()
    else:
        try:
            n = parse_id(iid)
        except RecordUnavailable:
            return None
        ok = conn.execute(f"SELECT 1 FROM {itable} WHERE id = %s AND user_id = %s",
                          (n, owner_id)).fetchone()
    return (itable, str(iid)) if ok else None


@dataclass
class Reference:
    table: str
    id: int
    noun: str
    record_label: str
    import_table: Optional[str] = None
    import_id: Optional[str] = None
    import_label: Optional[str] = None
    import_description: Optional[str] = None
    extra: dict = field(default_factory=dict)

    def public(self) -> dict:
        """For the person's own screens only. The operator gets table + id + noun."""
        return {"table": self.table, "id": self.id, "noun": self.noun,
                "record_label": self.record_label,
                "import_available": self.import_table is not None,
                "import_label": self.import_label,
                "import_description": self.import_description}


def check_reference(conn, owner_id: int, table: Any, rid: Any) -> Reference:
    """Validate a reference for the owner: an allowed table, an integer id,
    a row that exists and is theirs (through its parent where it has one),
    and not an APOE record unless they've chosen to see APOE. Raises
    RecordUnavailable, the same for every failure."""
    spec, row = fetch(conn, owner_id, table, rid)
    if spec.gate != "none" and is_apoe(spec, row) and DISC.apoe_disclosure(conn, owner_id) != "show":
        raise RecordUnavailable()
    label = record_label(conn, owner_id, spec, row)
    imp = import_of(conn, owner_id, spec, row)
    ilabel = idesc = None
    if imp:
        idesc = describe_import(conn, owner_id, imp[0], imp[1])
        ilabel = f"the whole {IMPORT_NOUNS[imp[0]]} it came from ({idesc})"
    return Reference(spec.table, int(row["id"]), spec.noun, label,
                     imp[0] if imp else None, imp[1] if imp else None, ilabel, idesc)


def record_label(conn, owner_id: int, spec: Spec, row: dict) -> str:
    """The record in the person's own words: its name where it has one
    ("Ferritin on Aug 14, 2026", "rs1000", "CYP2C19 on Oct 2, 2026"), else
    its noun and date ("this blood test from Aug 14, 2026"). For the
    person's screens only; an operator gets the noun."""
    when = _date_of(conn, owner_id, spec, row)
    name = row.get(spec.label_column) if spec.label_column else None
    name = " ".join(str(name).split())[:80] if name not in (None, "", ".") else None
    if name:
        return f"{name} on {when}" if when else name
    return f"this {spec.noun}" + (f" from {when}" if when else "")


def _n(count: int, one: str, many: str) -> str:
    return f"{count:,} {one if count == 1 else many}"


def describe_import(conn, owner_id: int, import_table: str, import_id: str) -> str:
    """What an import grant would show, with counts (privacy review: say
    what the upload holds): "a blood test report, 46 results"."""
    if import_table == "upload_jobs":
        reports = [int(dict(r)["id"]) for r in conn.execute(
            "SELECT r.id FROM blood_test_reports r JOIN upload_jobs j ON j.file_sha256 = r.file_sha256 "
            "AND j.user_id = r.user_id WHERE j.id = %s AND j.user_id = %s",
            (str(import_id), owner_id)).fetchall()]
        results = 0
        if reports:
            results = int(dict(conn.execute(
                "SELECT count(*) AS n FROM blood_test_results WHERE report_id = ANY(%s)",
                (reports,)).fetchone())["n"])
        if not reports:
            return "the upload's status, no results"
        head = "a blood test report" if len(reports) == 1 else _n(len(reports), "blood test report", "blood test reports")
        return f"{head}, {_n(results, 'result', 'results')}"
    if import_table == "nutrition_imports":
        r = dict(conn.execute(
            "SELECT count(*) AS n, count(DISTINCT log_date) AS days FROM food_log "
            "WHERE user_id = %s AND import_id = %s", (owner_id, parse_id(import_id))).fetchone())
        return (f"a nutrition import, {_n(int(r['n']), 'food log entry', 'food log entries')} "
                f"over {_n(int(r['days']), 'day', 'days')}")
    if import_table == "genome_sources":
        return "a genome import: the file's details and counts, no variant rows"
    return "an import"


def reference_is_gated(table: Any) -> bool:
    """Whether operator screens show a reference to this table as its noun
    alone. Every table that HAS an APOE gate is masked, for every record in
    it, without looking at the record: masking only the APOE ones would make
    the mask itself say "this is APOE" (security re-review). Decided by the
    table, so it carries nothing about the row."""
    spec = REFERENCEABLE.get(table) if isinstance(table, str) else None
    return bool(spec and spec.gate != "none")


# ─── Reading under a grant ────────────────────────────────────────────


@dataclass
class GrantedRead:
    outcome: str                     # 'read' | 'hidden_by_preference' | 'gone'
    table: str
    record_id: str
    data: dict = field(default_factory=dict)
    row_count: int = 0


def _hidden(table: str, rid: str) -> GrantedRead:
    return GrantedRead("hidden_by_preference", table, rid,
                       {"hidden_by_preference": True, "status": DISC.HIDDEN}, 0)


def read_record(conn, owner_id: int, table: str, rid: Any) -> GrantedRead:
    """The record scope: one row (a blood test brings its results)."""
    try:
        spec, row = fetch(conn, owner_id, table, rid)
    except RecordUnavailable:
        return GrantedRead("gone", str(table), str(rid))
    if spec.gate != "none" and is_apoe(spec, row) and DISC.apoe_hidden(conn, owner_id):
        return _hidden(spec.table, str(rid))
    data = {spec.table: [_row(row, spec.columns)]}
    n = 1
    if spec.table == "blood_test_reports":
        results = _rows(conn, f"SELECT {', '.join(_BLOOD_RESULT_COLUMNS)} FROM blood_test_results "
                              "WHERE report_id = %s ORDER BY id LIMIT %s",
                        (row["id"], IMPORT_ROW_CAP), _BLOOD_RESULT_COLUMNS)
        data["blood_test_results"] = results
        n += len(results)
    return GrantedRead("read", spec.table, str(rid), data, n)


def _rows(conn, sql: str, params, columns) -> list[dict]:
    return [_row(r, columns) for r in conn.execute(sql, params).fetchall()]


def _job(conn, owner_id: int, job_id: Optional[str]) -> list[dict]:
    if not job_id:
        return []
    return _rows(conn, f"SELECT {', '.join(_JOB_COLUMNS)} FROM upload_jobs WHERE id = %s AND user_id = %s",
                 (str(job_id), owner_id), _JOB_COLUMNS)


def _read_upload_job(conn, owner_id: int, iid: str, hidden: bool) -> Optional[dict]:
    job = _job(conn, owner_id, iid)
    if not job:
        return None
    out = {"upload_jobs": job}
    sha = conn.execute("SELECT file_sha256 FROM upload_jobs WHERE id = %s AND user_id = %s",
                       (iid, owner_id)).fetchone()
    if sha and sha["file_sha256"]:
        reports = _rows(conn, f"SELECT {', '.join(_BLOOD_REPORT_COLUMNS)} FROM blood_test_reports "
                              "WHERE user_id = %s AND file_sha256 = %s ORDER BY id",
                        (owner_id, sha["file_sha256"]), _BLOOD_REPORT_COLUMNS)
        out["blood_test_reports"] = reports
        ids = [r["id"] for r in reports]
        if ids:
            out["blood_test_results"] = _rows(
                conn, f"SELECT {', '.join(_BLOOD_RESULT_COLUMNS)} FROM blood_test_results "
                      "WHERE report_id = ANY(%s) ORDER BY id LIMIT %s",
                (ids, IMPORT_ROW_CAP), _BLOOD_RESULT_COLUMNS)
    return out


_NUTRITION_COLUMNS = ("id", "job_id", "vendor", "container", "date_from", "date_to", "days_imported",
                      "days_skipped_conflict", "rows_stored", "status", "error_code", "created_at",
                      "updated_at")


def _read_nutrition_import(conn, owner_id: int, iid: str, hidden: bool) -> Optional[dict]:
    try:
        n = parse_id(iid)
    except RecordUnavailable:
        return None
    imp = _rows(conn, f"SELECT {', '.join(_NUTRITION_COLUMNS)} FROM nutrition_imports "
                      "WHERE id = %s AND user_id = %s", (n, owner_id), _NUTRITION_COLUMNS)
    if not imp:
        return None
    return {
        "nutrition_imports": imp,
        "upload_jobs": _job(conn, owner_id, imp[0].get("job_id")),
        "food_log": _rows(conn, f"SELECT {', '.join(_FOOD_COLUMNS)} FROM food_log "
                                "WHERE user_id = %s AND import_id = %s ORDER BY log_date, id LIMIT %s",
                          (owner_id, n, IMPORT_ROW_CAP), _FOOD_COLUMNS),
    }


_GENOME_SOURCE_COLUMNS = ("id", "kind", "vendor", "chip", "build_in", "build_out", "job_id",
                          "is_primary", "imported_at", "superseded_at", "counts", "call_counts")


def _read_genome_source(conn, owner_id: int, iid: str, hidden: bool) -> Optional[dict]:
    """The source, its job and its counts. Never variant rows (S4)."""
    try:
        n = parse_id(iid)
    except RecordUnavailable:
        return None
    r = conn.execute(f"SELECT {', '.join(_GENOME_SOURCE_COLUMNS)} FROM genome_sources "
                     "WHERE id = %s AND user_id = %s", (n, owner_id)).fetchone()
    if not r:
        return None
    r = dict(r)
    if hidden and r.get("kind") == "array" and r.get("vendor") == "ancestry":
        # The same rule as SQL_GATED["genome_sources"]: an AncestryDNA chip
        # source can say the APOE result, so it is hidden while APOE is.
        return {"hidden_by_preference": True}
    scrubbed = DISC.scrub_source(r)
    return {"genome_sources": [_row(scrubbed, _GENOME_SOURCE_COLUMNS)],
            "upload_jobs": _job(conn, owner_id, r.get("job_id"))}


IMPORT_SCOPES: dict[str, Callable] = {
    "upload_jobs": _read_upload_job,
    "nutrition_imports": _read_nutrition_import,
    "genome_sources": _read_genome_source,
}


def read_import(conn, owner_id: int, ref_table: str, ref_id: Any, import_table: str,
                import_id: str) -> GrantedRead:
    """The import scope. The referenced record must still be the owner's,
    and still belong to the import the grant named."""
    reader = IMPORT_SCOPES.get(import_table)
    if reader is None:
        return GrantedRead("gone", str(import_table), str(import_id))
    try:
        spec, row = fetch(conn, owner_id, ref_table, ref_id)
    except RecordUnavailable:
        return GrantedRead("gone", import_table, str(import_id))
    hidden = DISC.apoe_hidden(conn, owner_id)
    if spec.gate != "none" and hidden and is_apoe(spec, row):
        return _hidden(import_table, str(import_id))
    if import_of(conn, owner_id, spec, row) != (import_table, str(import_id)):
        return GrantedRead("gone", import_table, str(import_id))
    data = reader(conn, owner_id, str(import_id), hidden)
    if data is None:
        return GrantedRead("gone", import_table, str(import_id))
    if data.get("hidden_by_preference"):
        return _hidden(import_table, str(import_id))
    count = sum(len(v) for v in data.values() if isinstance(v, list))
    return GrantedRead("read", import_table, str(import_id), data, count)
