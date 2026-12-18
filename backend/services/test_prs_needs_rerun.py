"""HUD-248: the /api/genome/prs page must not re-score the panel because a
pgsc_calc row (own config hash, never rewritten by the stage) was read."""
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from backend.services import prs_stage as S


def _conn(rows):
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE prs_scores (user_id, pgs_id, source, config_hash, genome_version, superseded_by)")
    c.executemany("INSERT INTO prs_scores VALUES (?,?,?,?,?,?)", [tuple(r) + (None,) * (6 - len(r)) for r in rows])
    return c


def _run():
    S.config_hash = lambda: "cur"
    S.P._genome_version = lambda conn, uid: "g1"
    cases = [
        ("empty", [], "no stored scores"),
        ("in_app current", [(1, "A", "in_app", "cur", "g1")], None),
        ("in_app stale config", [(1, "A", "in_app", "old", "g1")], "config changed"),
        ("in_app stale genome", [(1, "A", None, "cur", "g0")], "genome changed"),
        ("pgsc row first, in_app current", [(1, "A", "pgsc_calc", "sel", "g1"), (1, "B", "in_app", "cur", "g1")], None),
        ("pgsc only", [(1, "A", "pgsc_calc", "sel", "g1")], None),
        ("pgsc only, genome changed", [(1, "A", "pgsc_calc", "sel", "g0")], "genome changed"),
        ("retired stale in_app row ignored", [(1, "A", "in_app", "old", "g0", "X"), (1, "B", "in_app", "cur", "g1")], None),
        ("pgsc first, stale in_app second", [(1, "A", "pgsc_calc", "sel", "g1"), (1, "B", "in_app", "old", "g1")], "config changed"),
        ("other user", [(2, "A", "in_app", "old", "g0")], "no stored scores"),
    ]
    bad = 0
    for name, rows, want in cases:
        got = S.needs_rerun(_conn(rows), 1)
        if got != want:
            bad += 1
            print(f"FAIL {name}: got {got!r}, want {want!r}")
    return bad


if __name__ == "__main__":
    sys.exit(1 if _run() else 0)
