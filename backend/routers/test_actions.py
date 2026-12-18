#!/usr/bin/env python3
"""Health actions: the pure helpers behind the router.

    .venv/bin/python backend/routers/test_actions.py

`_slug` is the dedupe key, so its edge cases are what decide whether a
dismissed action stays dismissed and whether two long titles collide.
`_effective` is the read-time state machine. `_clamp_recurrence` is the
guard on a model-supplied integer.
"""

import os
import sys
from datetime import date, datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.routers import actions as A  # noqa: E402

ROUTER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "actions.py")

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


# ─── _slug ──────────────────────────────────────────────────────────────────

def test_slug():
    check("plain title", A._slug("Get a baseline ECG") == "get-a-baseline-ecg")
    check("punctuation collapses", A._slug("Lp(a): re-test!!") == "lp-a-re-test")
    check("case-insensitive", A._slug("ECG") == A._slug("ecg"))
    check("leading and trailing junk trimmed", A._slug("  --Hello-- ") == "hello")
    for empty in ("", "   ", "---", "???", None):
        check(f"{empty!r} is rejected as empty", A._slug(empty) == "")
    short = A._slug("a" * 80)
    check("an 80-character slug is kept whole (existing keys stay valid)", short == "a" * 80)

    long_a = "Book the colonoscopy the gastroenterologist recommended for the Lynch-adjacent finding in MSH6 exon 5"
    long_b = "Book the colonoscopy the gastroenterologist recommended for the Lynch-adjacent finding in MSH6 exon 9"
    sa, sb = A._slug(long_a), A._slug(long_b)
    check("long slugs stay within the column's length", len(sa) <= 80 and len(sb) <= 80, f"{len(sa)} {len(sb)}")
    check("two long titles that agree for 80 characters do not collide", sa != sb)
    check("the hash suffix is eight hex characters", sa[-9] == "-" and len(sa) - sa.rfind("-") - 1 == 8
          and all(c in "0123456789abcdef" for c in sa[-8:]))
    check("the same long title always keys the same", A._slug(long_a) == sa)


# ─── _clamp_recurrence ──────────────────────────────────────────────────────

def test_clamp_recurrence():
    cases = [
        (None, None), (True, None), (False, None), ("12", None), ("", None), ([], None),
        (0, 1), (-5, 1), (1, 1), (12, 12), (120, 120), (121, 120), (999, 120),
        (6.0, 6), (6.7, 6), (float("nan"), None), (float("inf"), None),
    ]
    for value, want in cases:
        got = A._clamp_recurrence(value)
        check(f"recurrence {value!r} -> {want!r}", got == want, repr(got))
    check("bounds are 1..120", (A.RECURRENCE_MIN_MONTHS, A.RECURRENCE_MAX_MONTHS) == (1, 120))


# ─── _effective ─────────────────────────────────────────────────────────────

def row(**over):
    base = {"id": 1, "title": "t", "status": "open", "recurrence_months": None,
            "completed_at": None, "snoozed_until": None, "orphaned_at": None}
    base.update(over)
    return base


def test_effective():
    today = date(2026, 9, 26)
    out = A._effective(row(), today)
    check("an open action stays open", out["status"] == "open" and out["due_again"] is False)
    check("not orphaned by default", out["orphaned"] is False)

    out = A._effective(row(status="done", recurrence_months=6,
                           completed_at=datetime(2026, 1, 1)), today)
    check("done + recurrence lapsed -> open, due again", out["status"] == "open" and out["due_again"])

    out = A._effective(row(status="done", recurrence_months=6,
                           completed_at="2026-01-01T10:00:00"), today)
    check("completed_at as ISO text works too", out["status"] == "open" and out["due_again"])

    out = A._effective(row(status="done", recurrence_months=12,
                           completed_at=datetime(2026, 1, 1)), today)
    check("done + recurrence not yet lapsed stays done", out["status"] == "done" and not out["due_again"])

    out = A._effective(row(status="done", recurrence_months=None,
                           completed_at=datetime(2020, 1, 1)), today)
    check("done without recurrence never comes back", out["status"] == "done")

    out = A._effective(row(status="done", recurrence_months=6, completed_at="garbage"), today)
    check("an unparseable completed_at is left alone", out["status"] == "done")

    out = A._effective(row(status="snoozed", snoozed_until=date(2026, 9, 26)), today)
    check("a snooze that has ended reopens", out["status"] == "open")
    out = A._effective(row(status="snoozed", snoozed_until="2026-09-25"), today)
    check("snoozed_until as text reopens", out["status"] == "open")
    out = A._effective(row(status="snoozed", snoozed_until=date(2026, 9, 27)), today)
    check("a snooze still running stays snoozed", out["status"] == "snoozed")
    out = A._effective(row(status="snoozed", snoozed_until="nope"), today)
    check("an unparseable snooze is left alone", out["status"] == "snoozed")

    out = A._effective(row(orphaned_at=datetime(2026, 9, 26)), today)
    check("orphaned_at surfaces as a flag, the status is untouched",
          out["orphaned"] is True and out["status"] == "open")
    out = A._effective(row(status="dismissed"), today)
    check("dismissed stays dismissed", out["status"] == "dismissed")


# ─── The extract route, read from the source ───────────────────────────────

def test_extract_route_shape():
    with open(ROUTER) as fh:
        src = fh.read()
    route = src[src.index("_EXTRACT_TIMEOUT_MS = "):]
    fn = route.index("async def extract_actions(")
    signature = route[fn:route.index('"""', fn)]
    check("extract is operator-only", "Depends(require_operator)" in signature)
    check("only eligible insights feed the extraction", "rows = eligible_insights(conn, user_id)" in route)
    gate = src[src.index("def _action_eligible_fields("):src.index("def eligible_insights(")]
    check("the gate needs T1", '!= "T1"' in gate)
    check("and a phenotype trigger or an ACMG SF gene", "data_refs" in gate and "ACMG_SF_V32" in gate)
    check("inserted actions carry the tier", "dedupe_key, evidence_tier)" in route and "'T1')" in route)
    audit = src[src.index("def audit_actions("):src.index("def _build_extract_payload(")]
    check("the audit records why it dismissed", "dismiss_reason = ?" in audit)
    check("extraction runs in a thread, not inside the request",
          "spawn(_run_extraction" in route)
    check("the background call has a budget beyond the buffered cap",
          "_EXTRACT_TIMEOUT_MS = 300_000" in route)
    check("the route answers 202", '@router.post("/extract", status_code=202)' in route)
    check("status is readable", '@router.get("/extract/status")' in route)
    check("dismissed titles go in the prompt under their own block",
          "PREVIOUSLY DISMISSED — do not propose again in any wording" in route)
    check("the prompt rule covers dismissed titles", "PREVIOUSLY DISMISSED" in A._EXTRACT_PROMPT)
    check("the extraction is tool-less (HUD-136)", "claude_extract.extract_text(" in route
          and "ask_claude" not in route)
    check("a duplicate in-flight extraction is a 409", "HTTPException(409" in route)
    check("recurrence is clamped on insert", "_clamp_recurrence(it.get(\"recurrence_months\"))" in route)
    check("empty slugs are skipped", "if not title or not key:" in route)
    check("the processed count is reported", '"processed": processed' in route)
    create = src[src.index('@router.post("")'):src.index('class ActionUpdate')]
    check("manual creation refuses an empty key", "HTTPException(400" in create)
    check("manual creation clamps recurrence", "_clamp_recurrence(body.recurrence_months)" in create)


def _run():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            fn()
    print()
    if failures:
        print(f"\033[31m{len(failures)} failed\033[0m: {', '.join(failures)}")
        return 1
    print("\033[32mall passed\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
