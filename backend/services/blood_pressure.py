"""Home blood-pressure protocol: sittings, not raw readings.

Clinical home-monitoring guidance (ESH 2021 practice guidelines; NICE
NG136) treats a run of readings taken minutes apart as one *sitting*, and
handles the well-documented alerting artifact — the first reading of a
sitting runs systematically high (this dataset has a sitting that opens
133/69 and settles to 117/65 two minutes later):

  * readings within SESSION_GAP of the previous one belong to one sitting
  * a sitting with 2+ readings discards the first and averages the rest
  * a lone reading stands as its own sitting value (nothing to discard)
  * period statistics average sitting values, never raw readings

NICE additionally discards the whole first *day* of a formal 7-day
monitoring block; that rule only makes sense inside a deliberate block, so
it is applied by callers that know they are looking at one (none yet), not
here.

Every aggregate the app shows or feeds to the insights generator should go
through this module — averaging raw readings double-counts exactly the
readings the protocol exists to exclude.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

# Readings further apart than this start a new sitting. Guidance sessions
# are 1-2 minutes apart; 30 minutes is generous enough to hold a slow
# sitting together and small enough that morning and evening never merge.
SESSION_GAP_MINUTES = 30


def _parse_ts(value: Any) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def sessionize(readings: list[dict]) -> list[dict]:
    """Group raw readings (any order) into sittings and compute each
    sitting's protocol value.

    Returns sittings sorted newest-first:
      {timestamp, date, n_readings, discarded_first,
       systolic, diastolic, heart_rate}
    """
    valid = [
        {**r, "_ts": _parse_ts(r.get("timestamp") or r.get("date"))}
        for r in readings
        if r.get("systolic") and r.get("diastolic")
    ]
    valid = [r for r in valid if r["_ts"] is not None]
    valid.sort(key=lambda r: r["_ts"])

    groups: list[list[dict]] = []
    for r in valid:
        if groups and (r["_ts"] - groups[-1][-1]["_ts"]).total_seconds() <= SESSION_GAP_MINUTES * 60:
            groups[-1].append(r)
        else:
            groups.append([r])

    sessions = []
    for g in groups:
        # The protocol's core move: the first reading of a multi-reading
        # sitting is the alerting artifact — drop it.
        used = g[1:] if len(g) > 1 else g
        hr = [r["heart_rate"] for r in used if r.get("heart_rate")]
        sessions.append({
            "timestamp": g[0]["_ts"].isoformat(),
            "date": g[0]["_ts"].date().isoformat(),
            "n_readings": len(g),
            "discarded_first": len(g) > 1,
            "systolic": round(sum(r["systolic"] for r in used) / len(used)),
            "diastolic": round(sum(r["diastolic"] for r in used) / len(used)),
            "heart_rate": round(sum(hr) / len(hr)) if hr else None,
        })
    sessions.sort(key=lambda s: s["timestamp"], reverse=True)
    return sessions


def summarize(readings: list[dict]) -> Optional[dict]:
    """Protocol-correct period summary: averages over sitting values."""
    sessions = sessionize(readings)
    if not sessions:
        return None
    hr = [s["heart_rate"] for s in sessions if s["heart_rate"]]
    return {
        "sessions": len(sessions),
        "readings": len(readings),
        "avg_systolic": round(sum(s["systolic"] for s in sessions) / len(sessions)),
        "avg_diastolic": round(sum(s["diastolic"] for s in sessions) / len(sessions)),
        "avg_heart_rate": round(sum(hr) / len(hr)) if hr else None,
        "latest": sessions[0],
        "method": "ESH/NICE home-monitoring protocol: readings grouped into "
                  "sittings; first reading of each multi-reading sitting "
                  "discarded; averages taken over sitting values",
    }
