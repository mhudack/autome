#!/usr/bin/env python3
"""The vendored scores' APOE share (HUD-109 §1.4, phase A part).

backend/data/pgs_catalog/apoe_share.json, from scripts/apoe_score_share.py,
records each vendored artifact's region and APOE share per superpopulation,
computed exactly against the artifact's reference SD. Here:

  * every vendored artifact is covered, and its count of dropped rows
    matches what the current LD list and span would drop (a list change
    without a rerun fails here);
  * every vendored score with an APOE share >= 0.5% in any superpopulation
    is hidden while APOE is (Alzheimer's, led by the region, or
    REGION_WEIGHTED_PGS_IDS), and each REGION_WEIGHTED id earned its place;
  * the two the geneticist measured come out as measured (PGS000019 EUR
    2.0%, PGS002269 AFR 5.1%).

The selected pgsc_calc scores are phase B; the file says so.

    .venv/bin/python backend/services/test_apoe_score_share.py
"""

from __future__ import annotations

import glob
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from backend.services import disclosure as DISC  # noqa: E402

SHARE = os.path.join(ROOT, "backend", "data", "pgs_catalog", "apoe_share.json")
REF = os.path.join(ROOT, "backend", "data", "prs_reference")

_fails: list[str] = []


def check(name: str, ok: bool, detail=None) -> None:
    print(f"  {'ok  ' if ok else 'FAIL'} {name}" + ("" if ok or detail is None else f": {detail!r}"))
    if not ok:
        _fails.append(name)


def test_share():
    data = json.load(open(SHARE))
    v = data["vendored"]
    arts = {}
    for path in glob.glob(os.path.join(REF, "PGS*.json")):
        if not re.fullmatch(r"PGS\d{6}\.json", os.path.basename(path)):
            continue          # the full artifacts, not their .xapoe versions
        a = json.load(open(path))
        arts[a["pgs_id"]] = a
    if arts:
        check("every vendored artifact is covered", set(v) == set(arts), sorted(set(arts) ^ set(v)))
    else:
        print("  skip local PRS artifacts not downloaded (run scripts/download-reference-data.sh)")
    for pid, a in sorted(arts.items()):
        rows = [x for x in a.get("variants") or [] if x.get("chrom") in ("chr19", "19")
                and (DISC.in_apoe_region("chr19", x["pos"]) or DISC.position_hidden("chr19", x["pos"], x.get("ref")))]
        if pid in v:
            check(f"{pid}: dropped rows match the current list ({len(rows)})", v[pid]["dropped_rows"] == len(rows),
                  v[pid]["dropped_rows"])
            check(f"{pid}: every dropped row matched a panel record", v[pid]["matched"] == v[pid]["dropped_rows"])
    over = {pid for pid, x in v.items() if x["max_apoe_share"] >= data["threshold"]}
    check("every vendored score with APOE share >= 0.5% somewhere is gated", over <= DISC.APOE_PGS_IDS,
          sorted(over - DISC.APOE_PGS_IDS))
    vendored_weighted = DISC.REGION_WEIGHTED_PGS_IDS & set(v)
    check("each REGION_WEIGHTED id that is vendored measures >= 0.5%", vendored_weighted <= over,
          sorted(vendored_weighted - over))
    s19, s2269 = v["PGS000019"]["share"], v["PGS002269"]["share"]
    check("PGS000019: EUR APOE share 2.0% (as the geneticist measured)", abs(s19["EUR"]["apoe"] - 0.020) < 0.002,
          s19["EUR"])
    check("PGS002269: AFR APOE share 5.1%", abs(s2269["AFR"]["apoe"] - 0.051) < 0.002, s2269["AFR"])
    check("PGS000061: EUR 12.9%", abs(v["PGS000061"]["share"]["EUR"]["apoe"] - 0.129) < 0.003)
    check("every share is exact (artifact SD), never approximated", all(x["method"] == "exact" for x in v.values()))
    check("the selection is phase B, and the file says so",
          data["selection"] is None and "phase B" in data["selection_note"])


def _run() -> int:
    try:
        test_share()
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        _fails.append(f"{type(e).__name__}: {e}")
    print(f"\n{'all passed' if not _fails else f'{len(_fails)} failed'}")
    return 1 if _fails else 0


if __name__ == "__main__":
    sys.exit(_run())
