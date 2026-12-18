#!/usr/bin/env python3
"""m235 (HUD-388): stored PRS source entries name the gated score they rest on,
so the APOE text gate hides a show-era insight that cites one without naming it.

    .venv/bin/python backend/migrations/test_m235_insight_prs_score_ids.py
"""

from __future__ import annotations

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from backend.migrations import m235_insight_prs_score_ids as M  # noqa: E402
from backend.services import disclosure as D  # noqa: E402
from backend.services.dna_insights import _dedupe_sources, _source_entry  # noqa: E402

_fails: list[str] = []


def check(name: str, ok: bool, detail=None) -> None:
    print(f"  {'ok  ' if ok else 'FAIL'} {name}" + ("" if ok or detail is None else f": {detail!r}"))
    if not ok:
        _fails.append(name)


GATED = sorted(D.REGION_PGS_IDS)[0]
UNGATED = "PGS999999"
TRAIT = "Apolipoprotein B levels"


def row(sources, provenance=None):
    return {"title": "Your lipid picture", "verdict": "Elevated", "body": "Your ApoB genetic score is at the 97th percentile.",
            "sources": json.dumps(sources), D.PROVENANCE: provenance}


def test_backfill():
    src = json.dumps([{"source": "PRS", "detail": TRAIT, "rsid": None}, {"source": "ClinVar", "detail": "x"}])
    out = M.backfill_sources(src, {M._norm(TRAIT): {GATED}})
    got = json.loads(out)
    check("gated id added to the PRS entry", got[0].get("pgs_id") == GATED, got)
    check("other sources untouched", got[1] == {"source": "ClinVar", "detail": "x"})
    check("no match, no change", M.backfill_sources(src, {"other": {GATED}}) is None)
    check("already named, no change", M.backfill_sources(out, {M._norm(TRAIT): {GATED}}) is None)
    check("junk json, no change", M.backfill_sources("not json", {}) is None)


def test_tiebreak_and_alzheimer():
    alz = sorted(D.ALZHEIMER_PGS_IDS)[0]
    entry = [{"source": "PRS", "detail": "Alzheimer's disease", "pgs_id": alz}]
    check("Alzheimer id hidden for show-era", D.insight_is_apoe(row(entry)))
    check("Alzheimer id hidden for hide-era too (Tier S)", D.insight_is_apoe(row(entry, "hide")))


def test_gate():
    plain = [{"source": "PRS", "detail": TRAIT}]
    check("unnamed score: visible before", not D.insight_is_apoe(row(plain)))
    named = json.loads(M.backfill_sources(json.dumps(plain), {M._norm(TRAIT): {GATED}}))
    check("show-era row naming a gated score is hidden", D.insight_is_apoe(row(named)))
    check("unknown provenance too", D.insight_is_apoe(row(named, None)))
    check("hide-era row is left to its own provenance", not D.insight_is_apoe(row(named, "hide")))
    check("ungated id stays visible", not D.insight_is_apoe(row([{"source": "PRS", "detail": TRAIT, "pgs_id": UNGATED}])))
    check("an APOE-excluded score name is not a gated id",
          not D.insight_is_apoe(row([{"source": "PRS", "detail": TRAIT, "pgs_id": GATED + "_xAPOE"}])))


def test_forward():
    base = {"source": "PRS", "trait": TRAIT, "detail": TRAIT, "pgs_id": GATED}
    check("new entry records the id", _source_entry(dict(base))["pgs_id"] == GATED)
    ex = dict(base, apoe_excluded=True, score_id=GATED + "_xAPOE")
    check("excluded score records its _xAPOE name", _source_entry(ex)["pgs_id"] == GATED + "_xAPOE")
    check("non-PRS entry gets none", "pgs_id" not in _source_entry({"source": "ClinVar", "detail": "x"}))
    two = _dedupe_sources([_source_entry(dict(base)), _source_entry(dict(base, pgs_id=UNGATED))])
    check("two scores for one trait both kept", len(two) == 2, two)


class Conn:
    def __init__(self):
        self.updates = []

    def execute(self, sql, params=None):
        s = " ".join(sql.split())
        res = type("R", (), {})()
        if s.startswith("SELECT id"):
            res.fetchall = lambda: [{"id": 1, "user_id": 7, "sources": json.dumps([{"source": "PRS", "detail": TRAIT}])},
                                    {"id": 2, "user_id": 7, "sources": json.dumps([{"source": "PRS", "detail": "Height"}])}]
        elif "FROM prs_scores" in s:
            res.fetchall = lambda: [{"pgs_id": GATED, "trait": TRAIT}, {"pgs_id": UNGATED, "trait": TRAIT},
                                    {"pgs_id": UNGATED, "trait": "Height"}]
        else:
            if s.startswith("UPDATE"):
                self.updates.append(params)
            res.fetchall = lambda: []
        return res

    def commit(self):
        pass


def test_migrate():
    c = Conn()
    M.migrate(c)
    check("only the gated row updated", len(c.updates) == 1 and c.updates[0][1] == 1, c.updates)
    check("a trait shared with an ungated score takes the gated id",
          json.loads(c.updates[0][0])[0]["pgs_id"] == GATED, c.updates)


if __name__ == "__main__":
    for t in (test_backfill, test_tiebreak_and_alzheimer, test_gate, test_forward, test_migrate):
        t()
    if _fails:
        print(f"{len(_fails)} failed")
        sys.exit(1)
    print("all ok")
