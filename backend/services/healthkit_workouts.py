"""Deciding which Apple Health workouts to keep.

The rule, chosen deliberately: **import what other apps wrote, skip what Oura
wrote, and never re-import our own writes.**

Oura is skipped because it already reaches FullDNA through its own API, in more
detail than HealthKit carries. A Peloton ride typically lands twice — once in
`oura_workouts` via that API, and once in Health from Peloton directly — and
importing both puts every cardio session in the history twice.

FullDNA is skipped for a sharper reason: the app PUSHES its manual workouts
into Apple Health. Reading them back would re-import our own writes as though
they were new, and each import would look like a fresh workout to the next one.
That is the loop the nutrition module's header warns about, arrived at from the
other direction.

This lives on the server rather than on the phone on purpose. Bundle
identifiers change, apps get renamed, and a rule that only exists inside a
shipped binary needs a TestFlight build and Apple's review to correct. Here it
is a deploy.
"""

from __future__ import annotations

import logging
import os
import re
from typing import Optional

logger = logging.getLogger(__name__)

# Matched against the bundle identifier first, then the display name. Bundle
# ids are the reliable half — a display name is localised and user-visible,
# and "Oura" is a plausible name for something that is not Oura.
SKIP_BUNDLE_PREFIXES = (
    "com.ouraring.",        # Oura — already arrives via its own API, richer
    os.getenv("APNS_BUNDLE_ID", "com.example.autome"),   # us — reading our own writes back is a loop
)

# Fallback for a row whose bundle id did not survive the trip. Deliberately
# anchored: `\boura\b` and not `oura`, so "Journal" and "Pomodouro" are safe.
SKIP_NAME_PATTERNS = (
    re.compile(r"\boura\b", re.I),
    re.compile(r"\bfulldna\b", re.I),
)


def skip_reason(bundle_id: Optional[str], source_name: Optional[str]) -> Optional[str]:
    """Why this workout should not be imported, or None to keep it."""
    b = (bundle_id or "").strip().lower()
    for prefix in SKIP_BUNDLE_PREFIXES:
        if b.startswith(prefix):
            return f"written by {prefix.rstrip('.')}"

    name = (source_name or "").strip()
    if name:
        for pattern in SKIP_NAME_PATTERNS:
            if pattern.search(name):
                return f"written by {name}"
    return None


def clean_name(activity: Optional[str], source_name: Optional[str]) -> str:
    """What to call the workout.

    HealthKit gives an activity type, not a title — every Peloton ride is
    "Cycling". The app that recorded it is the useful other half, so the name
    carries both when they differ: "Cycling (Peloton)". A session named after
    only its activity is indistinguishable from every other one in a list.
    """
    act = (activity or "").strip() or "Workout"
    src = (source_name or "").strip()
    if not src or src.lower() in act.lower():
        return act
    return f"{act} ({src})"
