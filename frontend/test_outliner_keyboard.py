#!/usr/bin/env python3
"""The outliner keeps the phone keyboard up across Enter (HUD-113).

On iOS, pressing Enter in a wiki outline created the new line but left it
without the keyboard. iOS only raises the keyboard for a programmatic focus()
inside a user gesture, or when focus moves between fields while it is already
up. The outliner focused the new line after the server replied, outside the
keypress, so the keyboard went away and the person had to tap the new line.

The fix (lib/keyboardBridge.ts) moves focus to a hidden holder inside the
keypress and hands it to the new line when the line mounts. None of this can
be exercised without a phone, so this reads the source for the parts that
make it work:

* holdKeyboard() runs before the first await, so it's still in the gesture.
* Enter and Backspace-on-empty both go through the hand-off.
* the row's blur handler ignores the hand-off blur. Its closure still holds
  the text from before the split, and saving it would put the whole line
  back on the old row.
* the new row takes the held text before it focuses (focus ends the hold),
  and only a live hold yields any, so stale text can't land in another row.
* leaving the page mid-create releases the hold.
* the holder is 16px, so iOS doesn't zoom the page into it.
"""

import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
OUTLINER = os.path.join(HERE, "src", "components", "wiki", "Outliner.tsx")
BRIDGE = os.path.join(HERE, "src", "lib", "keyboardBridge.ts")

failures = []


def check(ok, msg):
    if not ok:
        failures.append(msg)


def body_of(src, start_pattern):
    """Text from start_pattern up to the next top-level `\n  const ` or `\n  }\n`."""
    m = re.search(start_pattern, src)
    if not m:
        return None
    rest = src[m.end():]
    end = re.search(r"\n  (const |// )", rest)
    return rest[: end.start()] if end else rest


def _run():
    outliner = open(OUTLINER).read()
    bridge = open(BRIDGE).read()

    held = body_of(outliner, r"const withKeyboardHeld = async")
    check(held is not None, "withKeyboardHeld not found in Outliner.tsx")
    if held:
        hold_at = held.find("holdKeyboard(")
        await_at = held.find("await ")
        check(hold_at != -1, "withKeyboardHeld doesn't call holdKeyboard()")
        check(hold_at != -1 and (await_at == -1 or hold_at < await_at),
              "holdKeyboard() must run before the first await (inside the keypress)")
        check("handoffRef.current = current.id" in held[: max(hold_at, 0)],
              "handoffRef must be set before holdKeyboard() blurs the row")

    enter = body_of(outliner, r"const onEnter = ")
    check(enter is not None and "withKeyboardHeld(" in enter,
          "onEnter doesn't go through withKeyboardHeld")
    delete = body_of(outliner, r"const onDelete = async")
    check(delete is not None and "withKeyboardHeld(" in delete,
          "onDelete doesn't go through withKeyboardHeld")

    blur = re.search(r"onBlur=\{\(\) => \{(.*?)\n                \}\}", outliner, re.S)
    check(blur is not None, "textarea onBlur not found")
    if blur:
        b = blur.group(1)
        guard = b.find("handoffRef.current === node.id")
        save = b.find("patch.mutate")
        check(guard != -1, "onBlur doesn't skip the hand-off blur")
        check(guard != -1 and save != -1 and guard < save,
              "onBlur must check the hand-off before saving its stale draft")
        check(guard != -1 and guard < b.find("onBlur(node.id)"),
              "onBlur must check the hand-off before clearing focusId")

    take = outliner.find("const held = takeHeldText()")
    check(take != -1, "new row doesn't pick up text typed into the holder")
    check(take != -1 and outliner.find("el.focus()", take) != -1
          and outliner.rfind("el.focus()", 0, take) < outliner.rfind("useEffect(() => {", 0, take),
          "takeHeldText() must run before the new row's focus()")
    check(re.search(r"function takeHeldText\(\)[^{]*\{\s*if \(!holding\(\)", bridge) is not None,
          "takeHeldText() must return nothing without a live hold")
    check(re.search(r"useEffect\(\(\) => \(\) => \{\s*if \(holdRef\.current\) releaseKeyboard", outliner) is not None,
          "Outliner must release a live hold when it unmounts")
    check("setTimeout(() => releaseKeyboard(token), HOLD_MS)" in bridge,
          "an unclaimed hold must expire")
    hk = re.search(r"export function holdKeyboard.*?\n}", bridge, re.S)
    check(hk is not None and "setTimeout" not in hk.group(0),
          "the hold must not expire while the create is still running")
    check(held is not None and "expireHold(token)" in held.split("finally")[-1],
          "withKeyboardHeld must start the expiry once the work settles")
    check(re.search(r"fontSize:\s*'16px'", bridge) is not None,
          "keyboard holder must be 16px or iOS zooms the page")
    check("preventScroll: true" in bridge,
          "holder focus must not scroll the page")

    if failures:
        for f in failures:
            print("FAIL:", f)
        sys.exit(1)
    print("ok: outliner hands the keyboard to the new line")


if __name__ == "__main__":
    _run()
