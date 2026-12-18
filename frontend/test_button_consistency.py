#!/usr/bin/env python3
"""Primary and secondary action pill consistency across pages (HUD-479).

Every page's primary header CTA (Upload PDF, Upload study, New workout,
New habit, New supplement, Connect Oura/Withings, etc.) uses ACTION_PILL_CLS
(filled ink pill), and secondary header actions (Sync, Share, Recalculate,
Close upload) use SECONDARY_PILL_CLS from components/common/controls.ts.
"""

import os
import sys

SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "src")
failures: list[str] = []


def check(name: str, cond: bool) -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}")
    if not cond:
        failures.append(name)


def read(*parts: str) -> str:
    with open(os.path.join(SRC, *parts)) as fh:
        return fh.read()


def _run() -> None:
    controls = read("components", "common", "controls.ts")
    empty = read("components", "common", "EmptyState.tsx")
    labs = read("pages", "BloodTests.tsx")
    imaging = read("pages", "ImagingPanel.tsx")
    oura = read("pages", "Oura.tsx")
    withings = read("pages", "Withings.tsx")
    mood = read("pages", "Mood.tsx")
    bio = read("pages", "BiologicalAge.tsx")
    share = read("components", "ShareBioAge.tsx")
    basic = read("components", "health-history", "BasicInfoSection.tsx")
    photos = read("components", "body", "ProgressPhotos.tsx")

    check("controls.ts exports both ACTION_PILL_CLS and SECONDARY_PILL_CLS",
          "export const ACTION_PILL_CLS" in controls and "export const SECONDARY_PILL_CLS" in controls)
    check("EmptyState.tsx re-exports SECONDARY_PILL_CLS from controls.ts",
          "export { SECONDARY_PILL_CLS }" in empty)
    check("Labs Upload PDF uses ACTION_PILL_CLS (same filled ink pill as New workout)",
          "ACTION_PILL_CLS" in labs and 'to="/upload?type=lab"\n          className={`${ACTION_PILL_CLS} print:hidden`}' in labs)
    check("ImagingPanel uses ACTION_PILL_CLS to upload and SECONDARY_PILL_CLS to close",
          "showUpload ? SECONDARY_PILL_CLS : ACTION_PILL_CLS" in imaging)
    check("Oura & Withings headers use shared ACTION_PILL_CLS and SECONDARY_PILL_CLS (no local pill copy)",
          "const pill =" not in oura and "ACTION_PILL_CLS" in oura and "SECONDARY_PILL_CLS" in oura
          and "const pill =" not in withings and "ACTION_PILL_CLS" in withings and "SECONDARY_PILL_CLS" in withings)
    check("Mood PageHeader uses shared ACTION_PILL_CLS and SECONDARY_PILL_CLS",
          "const pill =" not in mood and "due[a.key] ? ACTION_PILL_CLS : SECONDARY_PILL_CLS" in mood)
    check("BiologicalAge Recalculate and ShareBioAge Share use SECONDARY_PILL_CLS",
          "SECONDARY_PILL_CLS" in bio and "SECONDARY_PILL_CLS" in share)
    check("BasicInfoSection Save buttons use ACTION_PILL_CLS (no rounded-lg drift)",
          "ACTION_PILL_CLS" in basic and "bg-neutral-900 dark:bg-white text-white dark:text-black rounded-lg" not in basic)
    check("ProgressPhotos uses CardAddButton and ACTION_PILL_CLS",
          "<CardAddButton" in photos and "ACTION_PILL_CLS" in photos)

    dash_empty = read("components", "dashboard", "DashboardCardEmpty.tsx")
    dash_page = read("pages", "Dashboard.tsx")
    bio_body = read("components", "dashboard", "BiometricsAndBody.tsx")
    workouts_card = read("components", "dashboard", "WorkoutsCard.tsx")
    check("DashboardCardEmpty uses shared ACTION_PILL_CLS, SECONDARY_PILL_CLS, and prose-body",
          "ACTION_PILL_CLS" in dash_empty and "SECONDARY_PILL_CLS" in dash_empty and "prose-body" in dash_empty)
    check("Workouts, Biometrics, Nutrition, and Habits blank states all share DashboardCardEmpty",
          "<DashboardCardEmpty" in workouts_card
          and bio_body.count("<DashboardCardEmpty") == 2
          and "<DashboardCardEmpty" in dash_page)
    check("Biometrics blank state offers both Connect Oura and Connect Withings as equal outlined pills without local pill copies",
          "Connect Oura" in bio_body and "Connect Withings" in bio_body
          and bio_body.count("outline: true") >= 2
          and "rounded-full text-[10px]" not in bio_body)

    supps = read("pages", "Supplements.tsx")
    supp_detail = read("pages", "SupplementDetail.tsx")
    supp_hooks = read("hooks", "useSupplements.ts")
    check("Supplements and SupplementDetail use shared controls (no window.alert, no bg-red-600 solid buttons, no bg-neutral-50 inputs)",
          "ACTION_PILL_CLS" in supps and "SECONDARY_PILL_CLS" in supps and "FIELD_CLS" in supps
          and "ACTION_PILL_CLS" in supp_detail and "SECONDARY_PILL_CLS" in supp_detail and "FIELD_CLS" in supp_detail
          and "window.alert" not in supp_detail
          and "bg-red-600" not in supp_detail
          and "bg-neutral-50 dark:bg-neutral-800" not in supps)
    check("Supplement mutations invalidate supplement-impact cache and key StopSupplementModal",
          supp_hooks.count("['supplement-impact'") >= 5
          and "key={pendingStop?.id" in supps
          and "key={stoppingOpen ?" in supp_detail)


if __name__ == "__main__":
    _run()
    if failures:
        print(f"\n{len(failures)} failed")
        sys.exit(1)
    print("\nall passed")
