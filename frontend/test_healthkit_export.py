#!/usr/bin/env python3
"""Writing workouts to Apple Health must not write them twice.

Workouts turned up in Apple Health in triplicate. The export is de-duped by a
`FullDNAWorkoutId` metadata key: before writing anything the app queries Health
for what it has already written, and skips what is already there. Four separate
things in that pass could each put a second copy in Health, and none of them
could be seen from outside the app:

  * **The query's error was discarded.** A failed read and an empty Health are
    the same observation — `samples` is nil either way — so any failure meant
    "nothing is there yet" and rewrote the entire history. One extra copy of
    every workout, per launch, silently.
  * **Only one prior sample was kept per id.** The lookup was
    `[String: HKWorkout]`, so a second copy was invisible to the pass whose job
    is to prevent second copies, and nothing could ever clean one up.
  * **The new sample was saved before the old one was deleted**, and the delete
    is one all-or-nothing batch whose failure only reached a console log. A
    failed delete left both.
  * **Nothing stopped two syncs running at once.** Launch fires one and the
    button in Settings fires another; both read "not there yet" and both write.

Reads the Swift source, the way test_healthkit_barrier.py does.
"""

import os
import re
import sys

PLUGIN = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                      "ios", "App", "App", "HealthKitPlugin.swift")

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def source():
    with open(PLUGIN) as fh:
        return fh.read()


def func(name):
    """One method's body, to the next method at the same indent."""
    src = source()
    start = src.index(f"func {name}(")
    rest = src[start:]
    end = rest.find("\n    @objc func ", 10)
    other = rest.find("\n    private func ", 10)
    if other != -1 and (end == -1 or other < end):
        end = other
    return rest[:end if end != -1 else len(rest)]


def test_a_failed_read_writes_nothing():
    """The one that did the damage. If we cannot see what Health already holds,
    the only safe number of workouts to write is zero."""
    body = func("syncWorkouts")
    check("the query's error is handled, not discarded",
          re.search(r"if let error = error \{", body) is not None,
          "the callback used to take `_` for the error")
    check("and it aborts rather than falling through to a write",
          body.index("if let error = error") < body.index("self.saveNew("),
          "the abort has to come first or the write happens anyway")
    check("a nil sample list also aborts",
          "guard let found = samples as? [HKWorkout] else {" in body,
          "`samples as? [T] ?? []` turns a failed read into an empty Health")
    check("the reason says why nothing was written",
          "duplicated" in body,
          "an error the user cannot act on is a log line, not a message")


def test_every_copy_in_health_is_seen():
    src = source()
    check("the lookup holds every sample per id, not one",
          "existing = [String: [HKWorkout]]()" in src,
          "a dictionary of single samples cannot see a duplicate")
    check("saveNew takes the same shape",
          "existing: [String: [HKWorkout]]" in src)
    body = func("syncWorkouts")
    check("samples accumulate rather than overwrite",
          "existing[id, default: []].append(s)" in body)


def test_extra_copies_are_removed():
    """Seeing duplicates is not enough — the sync has to collapse them, or
    every phone that has them keeps them forever."""
    body = func("saveNew")
    check("copies beyond the right one are collected",
          "let obsolete = priors.filter { $0 !== correct }" in body)
    check("by identity, not equality",
          "!==" in body,
          "duplicates are equal in every field that matters")
    check("and removed even when nothing needs writing",
          "replace(obsolete, with: nil)" in body)
    check("the count is reported",
          '"duplicatesRemoved": duplicatesRemoved' in body,
          "a silent repair is indistinguishable from no repair")


def test_delete_comes_before_save():
    body = func("saveNew")
    delete = body.index("self.store.delete(obsolete)")
    save = body.index("self.store.save(workout)")
    # `write()` is defined above the delete but CALLED from inside its
    # completion, which is the ordering that matters. Two call sites: the
    # no-delete shortcut before it, and the completion after it.
    calls = [m.start() for m in re.finditer(r"(?<!func )write\(\)", body)]
    check("the write happens from inside the delete's completion",
          any(c > delete for c in calls),
          "saving first means a failed delete leaves both copies behind")
    check("and directly only when there is nothing to delete",
          "guard !obsolete.isEmpty else { write(); return }" in body)
    check("a failed delete does not write",
          "done()\n                        return" in body,
          "writing on top of a copy we could not remove is the duplicate")
    check("and says so", "left as it was rather than written twice" in body)
    check("both paths exist", delete > 0 and save > 0)


def test_one_sync_at_a_time():
    src = source()
    body = func("syncWorkouts")
    check("a sync claims the flag before reading",
          "guard beginWorkoutSync() else {" in body)
    check("an overlapping call does nothing rather than writing",
          '"busy": true' in body)
    check("the flag is released when the sync finishes",
          "self.endWorkoutSync()" in src)
    check("and on every early return",
          src.count("endWorkoutSync()") >= 3,
          "a flag left set means the sync never runs again")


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
