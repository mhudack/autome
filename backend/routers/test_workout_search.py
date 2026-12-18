#!/usr/bin/env python3
"""Searching the workout log.

`q` on /api/workouts/list searches the three things you would actually
remember about a session: what it was called, what kind of thing it was, and
which lifts were in it. The third is the reason this is a server-side filter
rather than a filter over the page you can already see — "the day I squatted"
is not answerable from a list of workout names, and it is how you look for one.

Two things here are load-bearing and neither is visible from the outside:

  * the search text is BOUND, never interpolated. The manual branch of this
    query is assembled with f-strings for its date expressions, which is
    exactly the neighbourhood where a %s gets written as a value by mistake.
  * the exercise match is an EXISTS subquery, not a condition on the LEFT JOIN
    the query already has. Filtering that join would drop every other exercise
    from the session's own counts, so you would find the squat day and be told
    it contained one exercise.
"""

import ast
import os
import re
import sys

ROUTER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "workouts.py")

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def func_source():
    with open(ROUTER) as fh:
        src = fh.read()
    tree = ast.parse(src)
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, ast.FunctionDef) and n.name == "get_workouts")
    lines = src.split("\n")
    return "\n".join(lines[fn.lineno - 1:fn.end_lineno])


def test_the_parameter_exists_and_is_bounded():
    body = func_source()
    check("q is a query parameter", "q: Optional[str] = Query(" in body)
    check("and is length-capped", re.search(r"q: Optional\[str\] = Query\(None, max_length=\d+\)", body)
          is not None, "an unbounded search string is an unbounded LIKE")
    check("blank input is not a search",
          'like = f"%{q.strip()}%" if q and q.strip() else None' in body,
          "an empty q must not become LIKE '%%' and quietly filter nothing")


def test_the_search_text_is_never_interpolated():
    """The manual branch builds SQL with f-strings for its date expressions.
    One f-string too many and the search box is an injection."""
    body = func_source()
    for m in re.finditer(r'f"""(.*?)"""|f"([^"]*)"', body, re.S):
        text = m.group(1) or m.group(2) or ""
        check("no f-string SQL interpolates the search text",
              "{like}" not in text and "{q}" not in text,
              text[:70].replace("\n", " "))
    check("the value is passed as a parameter",
          "manual_params.extend([like, like, like])" in body
          and "oura_params.extend([like, like])" in body)


def test_every_branch_of_the_union_is_searched():
    """The list is a union of two sources. A filter applied to one of them
    silently returns a page where half the rows ignored the search."""
    body = func_source()
    # Five places take the filter: oura sessions, the collapsed walking day,
    # manual/healthkit, planned workouts (HUD-355), and Peloton workouts (HUD-572).
    check("all five query branches filter on it",
          body.count("if like:") == 5, f"{body.count('if like:')} of 5")
    check("oura matches its label or its activity",
          "COALESCE(label, activity) ILIKE ? OR activity ILIKE ?" in body)
    check("manual matches the session name",
          "mw.name ILIKE %s" in body)
    check("and its activity", "mw.activity_type ILIKE %s" in body)
    check("peloton matches title and instructor",
          "title ILIKE %s OR COALESCE(instructor_name, '') ILIKE %s" in body)
    check("no branch uses a case-sensitive LIKE",
          not re.search(r"(?<!I)LIKE (\?|%s)", body),
          "'Bench' would not match 'bench'")


def test_the_exercise_match_does_not_disturb_the_counts():
    body = func_source()
    check("exercises are matched with EXISTS",
          "EXISTS (SELECT 1 FROM manual_sets ms2" in body)
    check("on its own alias, not the joined one",
          "ms2.workout_id = mw.id" in body,
          "reusing ms would filter the LEFT JOIN the counts are computed from")
    check("and the subquery is owner-scoped",
          "ms2.user_id = mw.user_id" in body,
          "every query in this file is scoped; a subquery is not an exception")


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
