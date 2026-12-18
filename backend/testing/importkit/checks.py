"""The checks every importer gets (spec §6.3), and the fixture guard (F2).

Each check is a function returning a list of problems (empty = pass). The
runner decides which apply to a case; the meta-test (test_importkit.py)
proves each one fails on a deliberately broken importer, so a check that
can't fail doesn't survive.
"""

from __future__ import annotations

import gzip
import io
import json
import math
import re
import zipfile
from datetime import datetime, time as dtime
from pathlib import Path

from . import synth as _synth
from .diff import canonical_result

# ---------------------------------------------------------------- results --


def check_reconcile(result, reasons) -> list[str]:
    s = result.summary
    out = []
    if not isinstance(s.parsed, int) or not isinstance(s.stored, int):
        out.append(f"parsed/stored must be ints, got {s.parsed!r}/{s.stored!r}")
        return out
    skipped = sum(s.skipped.values()) if isinstance(s.skipped, dict) else None
    if skipped is None or s.parsed != s.stored + skipped:
        out.append(f"parsed {s.parsed} != stored {s.stored} + skipped {skipped} — a row was lost")
    unknown = sorted(set(s.skipped) - set(reasons)) if isinstance(s.skipped, dict) else []
    if unknown:
        out.append(f"skip reasons outside the closed set: {unknown}")
    bad = [k for k, v in (s.skipped or {}).items() if not isinstance(v, int) or v <= 0]
    if bad:
        out.append(f"skip counts must be positive ints: {bad}")
    if s.parsed <= 0:
        out.append("parsed 0 rows: a valid input must produce rows, an invalid one must raise")
    return out


def check_stored_matches(result, counted) -> list[str]:
    """summary.stored equals the records that are stored calls. `counted`
    is a predicate on a Record (None: every record counts)."""
    n = sum(1 for r in result.records if counted is None or counted(r))
    if result.summary.stored != n:
        return [f"summary.stored is {result.summary.stored} but {n} records count as stored"]
    return []


def check_deterministic(a: dict, b: dict) -> list[str]:
    if a != b:
        from .diff import compare
        return ["two parses of the same file differ: " + "; ".join(compare(a, b, limit=3))]
    return []


def check_user_swap(a, b, uid_a, uid_b) -> list[str]:
    """The same file parsed for two people differs only in user_id."""
    ca, cb = canonical_result(a), canonical_result(b)

    def strip(c, uid):
        for r in c["records"]:
            if str(r["values"].get("user_id")) == str(uid):
                r["values"]["user_id"] = "<owner>"
            r["key"] = [("<owner>" if str(k) == str(uid) else k) for k in r["key"]]
        return c
    if strip(ca, uid_a) != strip(cb, uid_b):
        return [f"parsing for user {uid_b} instead of {uid_a} changed more than user_id "
                f"(an owner taken from somewhere other than ctx.user_id?)"]
    return []


def check_keys(result, key_fields: dict, line_count) -> list[str]:
    out, seen = [], {}
    for r in result.records:
        if not isinstance(r.key, tuple):
            out.append(f"{r.table} key must be a tuple, got {type(r.key).__name__}")
            break
        try:
            hash(r.key)
        except TypeError:
            out.append(f"{r.table} key {r.key!r} is not hashable")
            break
        k = (r.table, r.key)
        if k in seen:
            out.append(f"duplicate key {r.table} {r.key!r} (lines {seen[k]} and {r.source_line})")
            if len(out) > 4:
                break
        seen[k] = r.source_line
        fields = key_fields.get(r.table)
        if fields and tuple(r.values.get(f) for f in fields) != tuple(r.key):
            out.append(f"{r.table} key {r.key!r} is not {fields} of its values")
        if not isinstance(r.source_line, int) or r.source_line < 1 or (
                line_count and r.source_line > line_count):
            out.append(f"{r.table} source_line {r.source_line!r} is outside the input (1..{line_count})")
    return out[:6]


_CONTROL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_INVISIBLE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]")


def _walk(v, path):
    if isinstance(v, dict):
        for k, x in v.items():
            yield from _walk(x, f"{path}.{k}")
    elif isinstance(v, (list, tuple)):
        for i, x in enumerate(v):
            yield from _walk(x, f"{path}[{i}]")
    else:
        yield path, v


def check_normalized(result, units: dict, raw_text: bool = False) -> list[str]:
    """Timestamps carry a zone, floats are finite, strings are trimmed and
    single-line, and every field with a declared unit/validator passes it.
    Unless `raw_text`, markup and formula-looking strings are refused too."""
    out = []
    for r in result.records:
        for path, v in _walk(r.values, r.table):
            if isinstance(v, datetime) and v.tzinfo is None:
                out.append(f"{path} is a naive datetime (no zone)")
            elif isinstance(v, dtime) and v.tzinfo is None and False:
                pass
            elif isinstance(v, float) and not math.isfinite(v):
                out.append(f"{path} is {v}")
            elif isinstance(v, str):
                if v != v.strip():
                    out.append(f"{path} has surrounding whitespace: {v[:20]!r}")
                elif any(c in v for c in "\r\n\t\x00") or _CONTROL.search(v):
                    out.append(f"{path} contains a control character")
                elif _INVISIBLE.search(v):
                    out.append(f"{path} contains a zero-width or bidi character (N-T1)")
                elif not raw_text and "<script" in v.lower():
                    out.append(f"{path} stored markup from the file")
                elif not raw_text and v[:1] in ("=", "+", "@"):
                    out.append(f"{path} starts with a spreadsheet formula character")
            elif isinstance(v, bytes):
                out.append(f"{path} is bytes")
        for field, validate in units.items():
            table, _, col = field.partition(".")
            if table != r.table or col not in r.values:
                continue
            problem = validate(r.values[col])
            if problem:
                out.append(f"{field}={r.values[col]!r}: {problem}")
        if len(out) >= 6:
            break
    return list(dict.fromkeys(out))[:6]


def message_problems(exc, input_path: Path) -> list[str]:
    """D5: a refusal is a fixed sentence plus counts, ≤ 300 characters,
    and never quotes the file."""
    msg = str(exc)
    out = []
    if len(msg) > 300:
        out.append(f"message is {len(msg)} characters (max 300)")
    if not msg.strip():
        out.append("empty message")
    for line, tokens in _input_text(input_path):
        if len(line) >= 20 and line in msg:
            out.append(f"message quotes a line of the file: {line[:40]!r}…")
            break
        hit = next((t for t in tokens if t in msg), None)
        if hit:
            out.append(f"message quotes a value from the file: {hit!r}")
            break
    return out


def _input_text(path: Path):
    try:
        raw = path.read_bytes()[: 4 << 20]
    except OSError:
        return
    if raw[:2] == b"\x1f\x8b":
        try:
            raw = gzip.decompress(raw)[: 4 << 20]
        except Exception:  # noqa: BLE001
            return
    elif raw[:4] == b"PK\x03\x04":
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                infos = [i for i in z.infolist() if not i.is_dir()]
                raw = z.read(infos[0])[: 4 << 20] if infos else b""
        except Exception:  # noqa: BLE001
            return
    text = raw.decode("utf-8", "replace")
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        tokens = []
        if not s.startswith("#"):
            tokens = [t for t in re.split(r"[\s,\"';]+", s)
                      if len(t) >= 5 and re.search(r"\d", t) and not t.isdigit()]
        yield s, tokens


# ----------------------------------------------------------------- guard --
#
# F2: nothing under fixtures/ may be, or look like, a real person's data.
# A synthetic input carries the marker; a vendored one names its source,
# hash and licence; nothing is genome-sized; nobody in the family is named.

MARKER = "SYNTHETIC FIXTURE"
MAX_ROWS = 5000                  # a real array file has ~600,000
MAX_INPUT_BYTES = 1 << 20
MAX_TREE_BYTES = 16 << 20
GENOTYPE_ROW = re.compile(r"^(rs|i)\d+[\t, ]+\S+[\t, ]+\d+[\t, ]+([ACGTDI\-0]{1,2}|[ACGTDI0][\t ]+[ACGTDI0])\s*$")
DENY = [re.compile(p) for p in (
    r"(?i)[a-z0-9._%+-]+@(?!example\.(?:com|org|net|invalid)\b)[a-z0-9.-]+\.[a-z]{2,}",
    r"(?i)\b(?:SW|NW|SE|N|E|W|EC|WC|CB|PE)\d{1,2}[A-Z]?\s?\d[A-Z]{2}\b",   # UK postcodes
)]
REAL_HEADER = re.compile(r"(?i)generated by (23andme|ancestrydna)|MyHeritage DNA raw data|"
                         r"FamilyTreeDNA|LivingDNA")
VENDORED_FORBIDDEN_EXT = {".vcf", ".bam", ".cram", ".bcf", ".fastq", ".fq"}


def _decoded(path: Path) -> list[tuple[str, bytes]]:
    """(name, bytes) for the file itself or each member of an archive. A
    workbook is one unit: its shared strings and sheets, concatenated, so
    the marker in a text cell is found (HUD-27 §6)."""
    raw = path.read_bytes()
    if _synth.is_xlsx(raw):
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            names = [n for n in z.namelist() if n == "xl/sharedStrings.xml" or
                     (n.startswith("xl/worksheets/") and n.endswith(".xml"))]
            return [(f"{path.name}!xl", b"\n".join(z.read(n) for n in sorted(names)))]
    if path.suffix == ".gz" or raw[:2] == b"\x1f\x8b":
        try:
            return [(path.name, gzip.decompress(raw))]
        except Exception:  # noqa: BLE001
            return [(path.name, raw)]
    if path.suffix == ".zip" or raw[:4] == b"PK\x03\x04":
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                return [(f"{path.name}!{i.filename}", z.read(i)) for i in z.infolist() if not i.is_dir()]
        except Exception:  # noqa: BLE001
            return [(path.name, raw)]
    return [(path.name, raw)]


_MARKER_EXEMPT = {"oracle.tsv"}


def _text(data: bytes) -> str:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            pass
    return data.decode("utf-8", "replace")


def guard_fixture_tree(root: Path) -> list[str]:
    root = Path(root)
    problems = []
    if not root.exists():
        return problems
    total = 0
    provenance = {}
    for case_json in sorted(root.rglob("case.json")):
        try:
            provenance[case_json.parent] = json.loads(case_json.read_text()).get("provenance")
        except Exception as e:  # noqa: BLE001
            problems.append(f"{case_json}: unreadable case.json ({e})")
    for p in sorted(root.rglob("*")):
        if not p.is_file() or "__pycache__" in p.parts:
            continue
        rel = p.relative_to(root)
        size = p.stat().st_size
        total += size
        if p.suffix in VENDORED_FORBIDDEN_EXT:
            problems.append(f"{rel}: {p.suffix} files do not belong in fixtures")
        if p.suffix == ".py" or p.name in ("case.json", "expected.json", "oracle.tsv") or \
                p.name.startswith("LICENSE") or p.name in ("PROVENANCE", "README"):
            text = p.read_text(encoding="utf-8", errors="replace")
            for rx in DENY:
                m = rx.search(text)
                if m:
                    problems.append(f"{rel}: deny-listed text {m.group(0)!r}")
                    break
            continue
        prov = provenance.get(p.parent)
        is_input = prov is not None
        members = _decoded(p)
        marked = False
        for name, data in members:
            text = _text(data)
            lines = text.splitlines()
            rows = sum(1 for ln in lines if GENOTYPE_ROW.match(ln.strip()))
            data_rows = sum(1 for ln in lines if ln.strip() and not ln.startswith("#"))
            if rows > MAX_ROWS or data_rows > MAX_ROWS * 2:
                problems.append(f"{rel}!{name}: {max(rows, data_rows):,} rows — genome-sized, refuse "
                                f"(cap {MAX_ROWS:,})")
            if len(data) > (MAX_INPUT_BYTES * 2 if is_input else MAX_INPUT_BYTES * 4):
                problems.append(f"{rel}!{name}: {len(data):,} bytes decompressed, over the cap")
            for rx in DENY:
                m = rx.search(text)
                if m:
                    problems.append(f"{rel}!{name}: deny-listed text {m.group(0)!r}")
                    break
            head = "\n".join(lines[:40])
            synthetic = MARKER in head
            marked = marked or synthetic
            if is_input and prov.get("kind") == "synthetic" and not synthetic and (rows or len(members) > 1):
                problems.append(f"{rel}!{name}: synthetic input without the {MARKER!r} marker")
            if REAL_HEADER.search(head) and not synthetic and not (is_input and prov.get("kind") == "vendored"):
                problems.append(f"{rel}!{name}: a real vendor header without the {MARKER!r} marker")
            if rows and not is_input and not synthetic and p.parent.name not in ("_vendor", "snps"):
                problems.append(f"{rel}!{name}: genotype rows outside a case with provenance")
        # Every synthetic input carries the marker somewhere near its top, not
        # only the genotype-shaped ones: a food export pasted into a case
        # has no genotype rows and would otherwise pass.
        if is_input and prov.get("kind") == "synthetic" and not marked and size and \
                p.name not in _MARKER_EXEMPT:
            problems.append(f"{rel}: synthetic input without the {MARKER!r} marker")
        if size > MAX_INPUT_BYTES and is_input:
            problems.append(f"{rel}: {size:,} bytes, over the {MAX_INPUT_BYTES:,}-byte input cap")
    for case_dir, prov in provenance.items():
        rel = case_dir.relative_to(root)
        if not isinstance(prov, dict) or prov.get("kind") not in ("synthetic", "vendored"):
            problems.append(f"{rel}/case.json: provenance must be {{kind: synthetic|vendored, …}}")
            continue
        if prov["kind"] == "vendored":
            lic = prov.get("license")
            if not prov.get("source") or not lic:
                problems.append(f"{rel}/case.json: vendored input needs source and license")
                continue
            if not any((d / lic).exists() for d in (case_dir, *case_dir.parents)
                       if root in (d, *d.parents)):
                problems.append(f"{rel}: license file {lic} not found beside the case or above it")
            want = prov.get("sha256")
            inp = case_dir / json.loads((case_dir / "case.json").read_text()).get("input", "input.txt")
            if want and inp.exists():
                import hashlib
                if hashlib.sha256(inp.read_bytes()).hexdigest() != want:
                    problems.append(f"{rel}: vendored input does not match its recorded sha256")
    if total > MAX_TREE_BYTES:
        problems.append(f"{root}: {total:,} bytes of fixtures, over {MAX_TREE_BYTES:,}")
    return problems


def check_domains_have_tests(imports_root: Path) -> list[str]:
    out = []
    for d in sorted(Path(imports_root).iterdir()):
        if d.is_dir() and not d.name.startswith((".", "_")) and d.name != "__pycache__":
            if not (d / f"test_import_{d.name}.py").exists():
                out.append(f"{d}: no test_import_{d.name}.py — cases nobody runs")
    return out
