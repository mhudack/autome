#!/usr/bin/env python3
"""The dashboard's "Body Composition" band in Biometrics opens Body Comp (HUD-436)."""

import os
import sys

SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "src")
failures = []


def check(name, cond):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}")
    if not cond:
        failures.append(name)


def read(*p):
    with open(os.path.join(SRC, *p)) as fh:
        return fh.read()


def _run():
    kit = read("components", "charts", "panelKit.tsx")
    bio = read("components", "charts", "BiometricsPanel.tsx")
    cal = read("components", "charts", "CaltrackPanel.tsx")
    sec = read("components", "dashboard", "BiometricsAndBody.tsx")
    routes = read("AppRoutes.tsx")
    check("Band takes an optional `to`", "to?: string" in kit)
    check("Band renders a Link when `to` is set", "<Link\n            to={to}" in kit)
    check("link has hover, focus and press states",
          all(c in kit for c in ("hover:underline", "focus-visible:underline", "active:opacity-60")))
    check("plain title stays a span without `to`", "<span className=\"text-[11px] font-semibold" in kit)
    i = bio.index('title="Body Composition"')
    check("Body Composition band defaults to /scales",
          "bodyCompositionTo = '/scales'" in bio and "to={bodyCompositionTo ?? undefined}" in bio[i:i + 90])
    check("Scores, Resting HR, HRV, and Blood Oxygen bands default to anchored /oura permalinks",
          "scoresTo = '/oura#scores'" in bio
          and "rhrTo = '/oura#resting-hr'" in bio
          and "hrvTo = '/oura#hrv'" in bio
          and "spo2To = '/oura#blood-oxygen'" in bio)
    check("Nutrition bands default to /food", "bandTo = '/food'" in cal and "to={bandTo ?? undefined}" in cal)
    check("Weight / Body Fat band moved out of CaltrackPanel", 'title="Weight / Body Fat"' not in cal)
    check("Nutrition section renamed from Food & Body", "Food &amp; Body" not in sec and ">\n          Nutrition\n" in sec)
    check("/scales route exists", 'path="/scales"' in routes)


if __name__ == "__main__":
    _run()
    sys.exit(1 if failures else 0)
