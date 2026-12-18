"""Canonical form of a parse, and golden-file comparison.

A golden (`expected.json`) is the whole normalized output of a parse:
every record sorted by (table, key), and the summary. It catches a change
nobody meant to make; it cannot catch a bug that was there when it was
written, which is why each case also has an oracle (case.json) written from
the rules rather than from the code.

`IMPORTKIT_UPDATE=1` rewrites goldens. It refuses under `CI`, so a golden
only ever changes on someone's machine, in a diff someone reads.
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import asdict, is_dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from .synth import canonical_json


def plain(v):
    """A JSON-safe, order-stable rendering of a value."""
    if isinstance(v, datetime):
        return {"$datetime": v.isoformat()}
    if isinstance(v, date):
        return {"$date": v.isoformat()}
    if isinstance(v, Decimal):
        return {"$decimal": str(v)}
    if isinstance(v, float):
        if not math.isfinite(v):
            return {"$float": str(v)}
        return v
    if isinstance(v, (list, tuple)):
        return [plain(x) for x in v]
    if isinstance(v, (set, frozenset)):
        return sorted((plain(x) for x in v), key=lambda x: json.dumps(x, sort_keys=True))
    if isinstance(v, dict):
        return {str(k): plain(x) for k, x in sorted(v.items(), key=lambda kv: str(kv[0]))}
    if is_dataclass(v):
        return plain(asdict(v))
    if isinstance(v, bytes):
        return {"$bytes": v.hex()}
    return v


def canonical_result(result) -> dict:
    recs = sorted(result.records, key=lambda r: (r.table, json.dumps(plain(r.key), sort_keys=True)))
    s = result.summary
    return {
        "records": [{"table": r.table, "key": plain(r.key), "values": plain(r.values),
                     "source_line": r.source_line} for r in recs],
        "summary": {"parsed": s.parsed, "stored": s.stored, "skipped": plain(s.skipped),
                    "warnings": plain(s.warnings), "detected": plain(s.detected)},
    }


def canonical_error(exc) -> dict:
    return {"error": type(exc).__name__, "code": getattr(exc, "code", None), "message": str(exc)}


def compare(actual: dict, expected: dict, limit: int = 8) -> list[str]:
    """Human-sized differences between two canonical results."""
    out = []
    if "error" in actual or "error" in expected:
        if actual != expected:
            out.append(f"expected {json.dumps(expected)[:200]}, got {json.dumps(actual)[:200]}")
        return out
    if actual["summary"] != expected["summary"]:
        for k in sorted(set(actual["summary"]) | set(expected["summary"])):
            a, e = actual["summary"].get(k), expected["summary"].get(k)
            if a != e:
                out.append(f"summary.{k}: expected {json.dumps(e)[:160]}, got {json.dumps(a)[:160]}")
    ka = {(r["table"], json.dumps(r["key"])): r for r in actual["records"]}
    ke = {(r["table"], json.dumps(r["key"])): r for r in expected["records"]}
    for k in sorted(set(ke) - set(ka))[:limit]:
        out.append(f"missing record {k[0]} {k[1]}")
    for k in sorted(set(ka) - set(ke))[:limit]:
        out.append(f"unexpected record {k[0]} {k[1]}")
    changed = [k for k in sorted(set(ka) & set(ke)) if ka[k] != ke[k]]
    for k in changed[:limit]:
        a, e = ka[k], ke[k]
        fields = sorted(set(a["values"]) | set(e["values"]))
        diffs = [f"{f}: {e['values'].get(f)!r} → {a['values'].get(f)!r}" for f in fields
                 if a["values"].get(f) != e["values"].get(f)]
        if a["source_line"] != e["source_line"]:
            diffs.append(f"source_line: {e['source_line']} → {a['source_line']}")
        out.append(f"changed {k[0]} {k[1]}: " + "; ".join(diffs[:6]))
    extra = len(set(ke) ^ set(ka)) + len(changed) - min(limit, len(set(ke) - set(ka))) \
        - min(limit, len(set(ka) - set(ke))) - min(limit, len(changed))
    if extra > 0:
        out.append(f"… and {extra} more record differences")
    return out


def golden_text(obj: dict) -> str:
    """Canonical JSON, one record per line: small enough to commit, and a
    changed record is a one-line diff."""
    if "records" not in obj:
        return canonical_json(obj)
    head = json.dumps(obj["summary"], sort_keys=True, ensure_ascii=True)
    lines = [json.dumps(r, sort_keys=True, ensure_ascii=True, separators=(",", ":")) for r in obj["records"]]
    return '{"summary": ' + head + ',\n "records": [\n' + ",\n".join(lines) + "\n]}\n"


class GoldenRefused(RuntimeError):
    pass


def update_requested() -> bool:
    if os.environ.get("IMPORTKIT_UPDATE") != "1":
        return False
    if os.environ.get("CI"):
        raise GoldenRefused("IMPORTKIT_UPDATE=1 is refused under CI: goldens change on a "
                            "developer's machine, in a reviewed diff")
    return True


def check_golden(path: Path, actual: dict) -> list[str]:
    """[] when it matches (or was rewritten on request); else the problems."""
    if update_requested():
        path.write_text(golden_text(actual))
        return []
    if not path.exists():
        return [f"no golden {path.name}: run with IMPORTKIT_UPDATE=1, then review the diff "
                f"against the case's oracle before committing it"]
    expected = json.loads(path.read_text())
    return compare(actual, expected)
