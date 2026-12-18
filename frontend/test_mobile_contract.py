#!/usr/bin/env python3
"""Guards for the Mobile Contract (THEME.md + AGENTS.md/CLAUDE.md).

Ensures mobile-first rules stay documented in AGENTS.md/CLAUDE.md and THEME.md,
and pins the key mobile layout/ergonomics primitives so future desktop edits
don't silently regress phone screens.
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
SRC = os.path.join(HERE, "src")

failures: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


def read(*parts: str) -> str:
    with open(os.path.join(*parts), encoding="utf-8") as fh:
        return fh.read()


def _run() -> None:
    theme_md = read(REPO, "THEME.md")
    modal = read(SRC, "components", "common", "ModalDialog.tsx")
    layout = read(SRC, "components", "layout", "Layout.tsx")
    controls = read(SRC, "components", "common", "controls.ts")
    workouts_card = read(SRC, "components", "dashboard", "WorkoutsCard.tsx")
    supps = read(SRC, "pages", "Supplements.tsx")
    supp_detail = read(SRC, "pages", "SupplementDetail.tsx")
    quick_modals = read(SRC, "components", "supplements", "SupplementQuickModals.tsx")

    check("THEME.md documents the Mobile contract",
          "## Mobile contract" in theme_md and "mobileSheet" in theme_md)
    check("scripts/snap-ui.mjs visual audit tool exists",
          os.path.exists(os.path.join(REPO, "scripts", "snap-ui.mjs")))

    check("ModalDialog supports mobileSheet bottom-sheet docking on < sm",
          "mobileSheet?: boolean" in modal and "bottom-0 top-auto" in modal)
    check("Layout mobile header Search/Menu buttons meet 44px touch target",
          "w-11 h-11" in layout and "px-2 sm:px-6 lg:px-8" in layout)
    check("Shared action/toggle pills expand touch height on < sm while keeping sm:+ compact",
          "min-h-[38px] sm:min-h-0" in controls and "min-h-[36px] sm:min-h-0" in controls)

    check("WorkoutsCard uses 2-up mobile weekly pulse grid (no grid-cols-1 vertical pile)",
          "grid grid-cols-2" in workouts_card and "sm:grid-cols-3" in workouts_card)
    check("WorkoutsCard renders compact inline sparklines on mobile (< md)",
          "width={52} height={18}" in workouts_card)

    check("Supplements filter bar uses single horizontal pill rail on mobile",
          "overflow-x-auto no-scrollbar" in supps)
    check("Supplements row uses MobileActionSheet overflow on mobile instead of 4 wrapped pills",
          "MobileActionSheet" in supps and "sm:hidden" in supps and "hidden sm:inline-flex" in supps)
    check("SupplementDetail uses MobileActionSheet overflow and full-width mobile kind rail",
          "MobileActionSheet" in supp_detail and "overflow-x-auto no-scrollbar" in supp_detail)
    check("Supplement quick modals dock as mobileSheet bottom sheets on phone",
          quick_modals.count("mobileSheet") >= 4)

    bio_panel = read(SRC, "components", "charts", "BiometricsPanel.tsx")
    cal_panel = read(SRC, "components", "charts", "CaltrackPanel.tsx")
    workouts_page = read(SRC, "pages", "Workouts.tsx")
    oura_page = read(SRC, "pages", "Oura.tsx")
    workout_log_hook = read(SRC, "hooks", "useWorkoutLog.ts")
    workouts_home_hook = read(SRC, "hooks", "useWorkoutsHome.ts")

    check("Dashboard Biometrics and Nutrition charts use edge-to-edge inset mobile axes",
          "compactAxis = width < 480" in bio_panel and "compactAxis = width < 480" in cal_panel)
    check("Ongoing workouts stay fresh on return and render OngoingWorkoutBanner on Dashboard and /workouts",
          "staleTime: FRESH_ON_RETURN_MS" in workout_log_hook
          and "staleTime: FRESH_ON_RETURN_MS" in workouts_home_hook
          and "OngoingWorkoutBanner" in workouts_card
          and "OngoingWorkoutBanner" in workouts_page)
    check("VO2 max is integrated into BiometricsPanel, /oura, WorkoutsCard, and /workouts",
          'title="VO2 Max"' in bio_panel
          and 'id="vo2-max"' in oura_page
          and "VO2 max" in workouts_card
          and 'data-workouts-section="vo2-max"' in workouts_page)
    check("Blood Oxygen & Breathing is integrated into BiometricsPanel and /oura",
          'title="Blood Oxygen & Breathing"' in bio_panel
          and 'id="blood-oxygen"' in oura_page)

    index_css = read(SRC, "index.css")
    vv_hook = read(SRC, "hooks", "useVisualViewportTop.ts")
    wiki_sidebar = read(SRC, "components", "wiki", "WikiSidebar.tsx")
    login_page = read(SRC, "pages", "Login.tsx")
    check("iOS top safe area & keyboard visual-viewport guard is wired (HUD-506)",
          "scroll-padding-top: calc(3.5rem + env(safe-area-inset-top, 0px)" in index_css
          and "scroll-padding-top: calc(4rem + env(safe-area-inset-top, 0px)" in index_css
          and "scroll-padding-bottom: max(1rem, env(safe-area-inset-bottom, 0px))" in index_css
          and "useVisualViewportTop" in layout
          and "data-safe-area-top-shield" in layout
          and "pt-[env(safe-area-inset-top)]" in layout
          and "translate3d(0, ${vvTop}px, 0)" in layout
          and "useVisualViewportTop" in login_page
          and "data-safe-area-top-shield" in login_page
          and "pt-[env(safe-area-inset-top,0px)]" in login_page
          and "translate3d(0, ${vvTop}px, 0)" in login_page
          and "computeVisualViewportTop" in vv_hook
          and "flex flex-wrap items-center gap-2" in wiki_sidebar)

    import subprocess
    vv_js = (
        "import fs from 'node:fs';"
        "const src = fs.readFileSync(process.argv[1], 'utf8');"
        "const m = src.match(/export function computeVisualViewportTop[\\s\\S]*?^}/m);"
        "if (!m) throw new Error('missing computeVisualViewportTop');"
        "const fnSrc = m[0].replace(/^export\\s+/, '').replace(/\\([^)]*\\)\\s*:\\s*number/, '(vv)');"
        "const fn = new Function(`${fnSrc}; return computeVisualViewportTop;`)();"
        "const cases = ["
        "  [null, 0], [undefined, 0], [{offsetTop: 0, scale: 1}, 0],"
        "  [{offsetTop: -24, scale: 1}, 0], [{offsetTop: 0.4, scale: 1}, 0],"
        "  [{offsetTop: 0.5, scale: 1}, 0], [{offsetTop: 0.6, scale: 1}, 1],"
        "  [{offsetTop: 120.4, scale: 1}, 120], [{offsetTop: 120.6, scale: 1}, 121],"
        "  [{offsetTop: 180, scale: 1.01}, 180], [{offsetTop: 180, scale: 1.02}, 0],"
        "  [{offsetTop: 180, scale: 2}, 0], [{offsetTop: NaN, scale: 1}, 0],"
        "  [{offsetTop: Infinity, scale: 1}, 0],"
        "];"
        "for (const [inp, exp] of cases) {"
        "  const got = fn(inp);"
        "  if (got !== exp) throw new Error(`expected ${exp} for ${JSON.stringify(inp)}, got ${got}`);"
        "}"
    )
    res = subprocess.run(
        ["node", "--input-type=module", "-e", vv_js, os.path.join(SRC, "hooks", "useVisualViewportTop.ts")],
        capture_output=True, text=True,
    )
    check("computeVisualViewportTop handles keyboard pan, overscroll, pinch-zoom, and dismiss",
          res.returncode == 0, (res.stderr or res.stdout).strip())


if __name__ == "__main__":
    _run()
    if failures:
        print(f"\nFAILED ({len(failures)}): {', '.join(failures)}")
        sys.exit(1)
    print("\nall passed")
