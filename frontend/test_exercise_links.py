#!/usr/bin/env python3
"""The exercise pages have to be reachable.

`/workouts/exercise/:name` and the page behind it were never deleted. They
became unreachable, which from the outside is the same thing: the only link
into them was on the full workout-detail page, and the workout list had been
changed to open a sheet instead, so nothing on the Workouts page pointed at an
exercise any more. The charts of the big three sat on the front of that page
with their titles as plain text.

A page whose only inbound link is on a page you can't get to is deleted in
every sense that matters to the person using it. So this counts the doors.
"""

import os
import re
import sys

SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "src")
ROUTE = "/workouts/exercise/"

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def read(*parts):
    with open(os.path.join(SRC, *parts)) as fh:
        return fh.read()


def files_linking_to_exercises():
    out = {}
    for root, _dirs, names in os.walk(SRC):
        for n in names:
            if not n.endswith((".tsx", ".ts")):
                continue
            path = os.path.join(root, n)
            with open(path) as fh:
                text = fh.read()
            # The route definition itself is not a door.
            hits = len(re.findall(re.escape(ROUTE), text))
            if "path=\"/workouts/exercise/:name\"" in text:
                hits -= 1
            if hits > 0:
                out[os.path.relpath(path, SRC)] = hits
    return out


def test_the_route_still_exists():
    # Routes live in AppRoutes.tsx since the app was split into lazy chunks;
    # App.tsx holds only the landing page.
    app = read("AppRoutes.tsx")
    check("the route is registered", 'path="/workouts/exercise/:name"' in app)
    check("and renders the page", "<ExerciseDetail />" in app)


def test_the_page_is_linked_from_where_you_would_look():
    doors = files_linking_to_exercises()
    check("the workouts page links to exercises",
          "pages/Workouts.tsx" in doors,
          f"linked from {sorted(doors)}")
    check("the workout detail sheet links to them",
          "components/WorkoutDetailSheet.tsx" in doors,
          "the sheet replaced the page that used to carry the only link")
    check("more than one page does",
          len(doors) >= 3, f"only {sorted(doors)}")


def test_focus_lift_titles_are_the_link():
    """The specific thing that was asked for, and the specific thing that was
    missing: lift cards and drawers whose names did nothing."""
    page = read("pages", "Workouts.tsx")
    drawer = read("components", "workouts", "WorkoutsDrawer.tsx")
    check("the lift chart card title links to the exercise page",
          ROUTE in page and "encodeURIComponent(lift.exercise_name)" in page)
    check("the lift detail drawer links to the exercise page",
          ROUTE in drawer and "encodeURIComponent(lift.exercise_name)" in drawer,
          "a name with a space or a bracket has to survive the URL")


def test_names_are_not_linked_by_hand_elsewhere():
    """Every link goes through encodeURIComponent — 'Bench Press (Barbell)'
    has a space and two brackets in it."""
    for path, _n in files_linking_to_exercises().items():
        text = read(*path.split(os.sep))
        for m in re.finditer(re.escape(ROUTE) + r"\$\{([^}]*)\}", text):
            check(f"{path}: the name is URL-encoded",
                  "encodeURIComponent" in m.group(1), m.group(1))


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
