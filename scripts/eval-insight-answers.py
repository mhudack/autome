#!/usr/bin/env python3
"""Eval: which stored DNA insights leave "is this good, do I need to act?"
unanswered (HUD-334). Read-only; prints a failure rate and the failing
insight ids and titles, never the text.

    python3 scripts/eval-insight-answers.py [user_id ...]

With no ids, every person who has insights. Run it before and after a
regeneration to get the failure rate for each set. Output carries titles
(genetic topic names), so keep it on the box: do not paste it into Linear,
GitHub or chat.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import backend.db_owner  # noqa: E402,F401  (the schema owner: before anything opens the pool)

from backend.database import get_db_connection  # noqa: E402
from backend.services.insight_validator import answer_problems  # noqa: E402


def evaluate(rows):
    """rows: dicts with summary, body, action. Returns (failed, total)."""
    scored = [(r, answer_problems(r)) for r in rows]
    return [(r, p) for r, p in scored if p], len(scored)


def main(argv) -> int:
    conn = get_db_connection()
    try:
        ids = [int(a) for a in argv] or [r["user_id"] for r in conn.execute(
            "SELECT DISTINCT user_id FROM dna_insights ORDER BY user_id").fetchall()]
        worst = 0.0
        for uid in ids:
            rows = [dict(r) for r in conn.execute(
                "SELECT id, title, summary, body, action FROM dna_insights WHERE user_id = ?", [uid]).fetchall()]
            failed, total = evaluate(rows)
            rate = len(failed) / total if total else 0.0
            worst = max(worst, rate)
            print(f"user {uid}: {len(failed)} of {total} fail ({rate:.0%})")
            for r, probs in failed:
                print(f"  insight {r['id']} {r['title']!r}: " + "; ".join(p.split(' (')[0] for p in probs))
        return 1 if worst > 0 else 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
