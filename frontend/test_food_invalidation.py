#!/usr/bin/env python3
"""Every food query is invalidated when the food log changes.

The bug this exists to stop: `useFood.ts` declared eight react-query keys and
its three mutations invalidated six of them by hand. The two that were added
after the mutations were written — `energy-balance`, the arithmetic at the
foot of the food log, and `calorie-balance` — never joined the list. Logging a
meal updated the totals, the macros and the meter while the sum explaining
where the target came from went on showing the previous answer.

Nothing failed. Nothing logged. The number was just quietly old, which is the
worst way for a number to be wrong.

It is the same failure as the hand-picked test list in scripts/test.sh, so it
gets the same treatment: discover rather than enumerate. This reads the source,
finds every query key declared in it, and fails if one is not named in
`invalidateFoodDay`.

Source-level checking of a TypeScript file from Python is odd but has
precedent here — backend/test_owner_bindings.py reads Python source to prove
every query is scoped to a user. Same idea: the guarantee is about what the
code says, so the code is what gets read.
"""

import os
import re
import sys

HOOK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "src", "hooks", "useFood.ts")

# Keys whose data cannot go stale when a food entry changes, with the reason.
# Anything not listed here has to be invalidated.
EXEMPT = {
    # Goals are what a person set plus Oura's burn. Eating does not move them,
    # and refetching them on every keystroke of a food entry would be noise.
    "food-goals": "targets, not intake — unaffected by logging",
}

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def source():
    with open(HOOK) as f:
        return f.read()


def declared_keys(src):
    """Every `queryKey: ['name', ...]` in the file, by its first element."""
    return {m.group(1) for m in re.finditer(r"queryKey:\s*\[\s*'([^']+)'", src)}


def invalidated_keys(src):
    """The keys named inside invalidateFoodDay's body."""
    start = src.index("export function invalidateFoodDay")
    # Walk braces to find the end of the function rather than guessing a line
    # count, so the test does not break when the body is reformatted.
    depth, i = 0, src.index("{", start)
    for j in range(i, len(src)):
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                body = src[i:j]
                break
    else:
        raise AssertionError("invalidateFoodDay's body never closes")
    return {m.group(1) for m in re.finditer(r"\[\s*'([^']+)'", body)}


def test_the_helper_exists():
    src = source()
    check("invalidateFoodDay is exported", "export function invalidateFoodDay" in src)


def test_every_declared_query_is_invalidated_or_exempt():
    src = source()
    declared = declared_keys(src)
    covered = invalidated_keys(src) | set(EXEMPT)
    check("found the query keys", len(declared) >= 6, f"only {len(declared)}")
    for key in sorted(declared):
        note = f"— exempt: {EXEMPT[key]}" if key in EXEMPT else ""
        check(f"{key} is covered {note}".strip(), key in covered,
              "declared but never invalidated, and not exempt")


def test_energy_balance_specifically():
    """Named on its own because it is the one that was reported."""
    check("energy-balance is invalidated", "energy-balance" in invalidated_keys(source()))


def test_mutations_go_through_the_helper():
    """A mutation that invalidates by hand is how the list drifted the first
    time. All three food mutations must call the helper instead."""
    src = source()
    for hook in ("useAddFoodLog", "useUpdateFoodLog", "useDeleteFoodLog"):
        start = src.index(f"export function {hook}(")
        end = src.index("export function", start + 10)
        body = src[start:end]
        check(f"{hook} calls invalidateFoodDay", "invalidateFoodDay(" in body)
        check(f"{hook} does not invalidate by hand",
              "invalidateQueries(" not in body,
              "invalidates directly; add the key to invalidateFoodDay instead")


def test_exemptions_are_real_keys():
    """An exemption for a key that no longer exists is a hole waiting for a
    future key to reuse the name."""
    declared = declared_keys(source())
    for key in EXEMPT:
        check(f"exempt key {key} still exists", key in declared,
              "exempt but not declared anywhere — stale exemption")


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
