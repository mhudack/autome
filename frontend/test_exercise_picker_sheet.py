#!/usr/bin/env python3
"""The Add Exercise sheet fits above the iOS keyboard on phones (HUD-289).

Reads the source: the sheet is sized from the visual viewport (height and
offset, with 100dvh as the fallback), every phone-only class has its sm:
override so desktop is unchanged, the body scroll lock is restored on
unmount, and the create button appears once per width.
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "frontend", "src", "components", "WorkoutLogger.tsx")

failures = []
checked = []


def check(name, cond):
    checked.append(name)
    print(f"  {'ok  ' if cond else 'FAIL'} {name}")
    if not cond:
        failures.append(name)


def main():
    src = open(SRC).read()
    start = src.index("function useVisualViewport")
    end = src.index("function NewExerciseForm")
    picker = src[start:end]

    check("listens to visualViewport resize and scroll",
          "addEventListener('resize'" in picker and "addEventListener('scroll'" in picker)
    check("height and offset come from the visual viewport",
          "vv.height" in picker and "vv.offsetTop" in picker)
    check("sheet height falls back to 100dvh", "h-[var(--vvh,100dvh)]" in picker)
    check("sheet follows the viewport offset on phones only",
          "translate-y-[var(--vvt,0px)]" in picker and "sm:translate-y-0" in picker)
    check("desktop keeps the centered 80vh card",
          all(c in picker for c in ("sm:items-center", "sm:h-auto", "sm:max-h-[80vh]",
                                    "sm:max-w-lg", "sm:rounded-2xl", "sm:p-4")))
    check("phone sheet anchors at the top", "items-start" in picker)
    check("search input is 16px on phones", "text-base sm:text-sm" in picker)
    check("search input autofocuses", "autoFocus" in picker)
    check("chips stay on one scrolling line", "overflow-x-auto" in picker and "sm:flex-wrap" in picker)
    check("results scroll on their own",
          "overflow-y-auto overscroll-contain" in picker and "min-h-0" in picker)
    check("top safe area padded", "env(safe-area-inset-top)" in picker)
    check("body scroll locked and restored",
          "document.body.style.overflow = 'hidden'" in picker
          and "document.body.style.overflow = prev" in picker)
    check("create button: footer on desktop, in the list on phones",
          "hidden sm:block" in picker and "sm:hidden px-4" in picker)

    total = len(checked)
    print(f"\n{total - len(failures)}/{total} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
