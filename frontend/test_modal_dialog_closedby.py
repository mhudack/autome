#!/usr/bin/env python3
"""Guards against the ModalDialog closedby re-close bug and StopSupplementModal UX traps.

Root cause this prevents from recurring:
  ModalDialog used to put `closedby` in the same `useEffect` that ran
  `dialog.showModal()` and cleaned up with `dialog.close()`. Whenever a caller
  flipped `closedby` (e.g. `closedby={stop.isPending ? 'none' : 'any'}` after
  a 422 response, or `FeedbackComposer` flipping from 'any' to 'closerequest'
  on the first keystroke), cleanup called `dialog.close()` — which queues an
  asynchronous `close` event per the HTML spec — then immediately re-ran
  `showModal()` and re-attached the `close` listener. On the next tick the
  stale `close` event fired `onClose()`, dismissing the modal and swallowing
  any error message.
"""

import os
import re
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
MODAL = os.path.join(ROOT, "src", "components", "common", "ModalDialog.tsx")
QUICK = os.path.join(ROOT, "src", "components", "supplements", "SupplementQuickModals.tsx")
HOOK = os.path.join(ROOT, "src", "hooks", "useSupplements.ts")

failures = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def extract_effects(src: str) -> list[tuple[str, str]]:
    """Return (body, deps) pairs for each useEffect(...) in src."""
    out = []
    for m in re.finditer(r"useEffect\(\(\)\s*=>\s*\{", src):
        start = m.end() - 1
        depth = 0
        body_end = -1
        for i in range(start, len(src)):
            if src[i] == "{":
                depth += 1
            elif src[i] == "}":
                depth -= 1
                if depth == 0:
                    body_end = i
                    break
        assert body_end != -1, "unterminated useEffect body"
        tail = src[body_end + 1 : body_end + 80]
        deps_m = re.match(r"\s*,\s*(\[[^\]]*\])\s*\)", tail)
        deps = deps_m.group(1) if deps_m else ""
        out.append((src[start : body_end + 1], deps))
    return out


def test_modal_dialog_lifecycle_independent_of_closedby():
    src = read(MODAL)
    effects = extract_effects(src)
    check("ModalDialog has separate mount and closedby effects", len(effects) >= 2, f"found {len(effects)}")
    show_effects = [(b, d) for b, d in effects if "showModal(" in b or "dialog.close()" in b]
    # Note: the Safari pointer fallback may call dialog.close() on outside click,
    # so distinguish the lifecycle effect (which calls showModal()) from the fallback.
    lifecycle = [(b, d) for b, d in effects if "showModal(" in b]
    check("exactly one showModal lifecycle effect", len(lifecycle) == 1, f"found {len(lifecycle)}")
    if lifecycle:
        body, deps = lifecycle[0]
        check("showModal lifecycle effect runs only on mount/unmount ([])", deps.strip() == "[]", f"deps={deps!r}")
        check("lifecycle effect guards handleClose against stale open close events", "if (dialog.open) return" in body)
    closedby_effects = [(b, d) for b, d in effects if "closedby" in d]
    check("closedby effect does not call showModal", all("showModal(" not in b for b, _ in closedby_effects))
    for b, d in closedby_effects:
        cleanup_m = re.search(r"return\s*\(\)\s*=>\s*\{([\s\S]*)\}", b)
        cleanup = cleanup_m.group(1) if cleanup_m else ""
        check("closedby cleanup never calls dialog.close()", "dialog.close()" not in cleanup, cleanup)


def test_stop_supplement_modal_guards_start_date():
    src = read(QUICK)
    stop_fn = src[src.index("export function StopSupplementModal") : src.index("export function QuickChangeDoseModal")]
    check("StopSupplementModal sets min from supplement.start_date", "min={supplement.start_date ?? undefined}" in stop_fn)
    check("StopSupplementModal checks endDate < supplement.start_date before submit",
          "endDate < supplement.start_date" in stop_fn)
    check("StopSupplementModal clamps defaultEndDate when start_date > today",
          "supplement.start_date > today" in stop_fn)


def test_use_stop_supplement_updates_list_cache():
    src = read(HOOK)
    fn = src[src.index("export function useStopSupplement") : src.index("export function useResumeSupplement")]
    check("useStopSupplement removes stopped item from ['supplements', 'current'] cache",
          "['supplements', 'current']" in fn and "s.id !== id" in fn)
    check("useStopSupplement updates ['supplements', 'all'] cache",
          "['supplements', 'all']" in fn)


if __name__ == "__main__":
    test_modal_dialog_lifecycle_independent_of_closedby()
    test_stop_supplement_modal_guards_start_date()
    test_use_stop_supplement_updates_list_cache()
    if failures:
        print(f"\nFAILED ({len(failures)}): {', '.join(failures)}")
        sys.exit(1)
    print("\nALL PASSED")
