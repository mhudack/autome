#!/usr/bin/env python3
"""Gratitude journal, the frontend (HUD-320).

The pure rules live in `src/lib/gratitude.ts` and `src/lib/unrecordedPaths.ts`;
this compiles them with esbuild and runs the real functions under node. Then
static checks over the screens for what a function can't carry: no analytics,
nothing drawn while off, the fixed heading, single textarea capped at 2000.

`python frontend/test_gratitude.py`.
"""

import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent
SRC = ROOT / "src"
ESBUILD = ROOT / "node_modules" / ".bin" / "esbuild"

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def read(rel):
    return (SRC / rel).read_text()


def strip_comments(src):
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"(^|[^:])//[^\n]*", r"\1", src)


def run(cases):
    lib = read("lib/gratitude.ts")
    paths = read("lib/unrecordedPaths.ts")
    with tempfile.TemporaryDirectory() as tmp:
        mod = os.path.join(tmp, "mod.ts")
        with open(mod, "w") as fh:
            fh.write(lib + "\n" + paths + "\nconst out: any = {}\n")
            for name, expr in cases.items():
                fh.write(f"try {{ out[{json.dumps(name)}] = {expr} }} catch (e: any) {{ out[{json.dumps(name)}] = 'THREW ' + e.message }}\n")
            fh.write("console.log(JSON.stringify(out))\n")
        built = os.path.join(tmp, "mod.js")
        r = subprocess.run([str(ESBUILD), mod, "--bundle", "--platform=node", "--format=cjs",
                            f"--outfile={built}", "--log-level=error"], capture_output=True, text=True)
        if r.returncode != 0:
            raise AssertionError(f"esbuild failed: {r.stderr[-600:]}")
        res = subprocess.run(["node", built], capture_output=True, text=True)
        if res.returncode != 0:
            raise AssertionError(f"node failed: {res.stderr[-600:]}")
        return json.loads(res.stdout)


def test_pure_functions():
    print("\ntest_pure_functions")
    got = run({
        "on": "isGratitudeEnabled({'gratitude.enabled': true})",
        "off_default": "isGratitudeEnabled({})",
        "off_truthy": "isGratitudeEnabled({'gratitude.enabled': 'true'})",
        "off_null": "isGratitudeEnabled(null)",
        "time_default": "gratitudeTime({})",
        "time_set": "gratitudeTime({'gratitude.time': '07:30'})",
        "time_bad": "gratitudeTime({'gratitude.time': '25:99'})",
        "entry_single": "toEntryText(['Grateful for a quiet morning'])",
        "entry_multiline": "toEntryText(['line one\\nline two'])",
        "entry_legacy": "toEntryText(['a', ' ', ' c '])",
        "entry_null": "toEntryText(null)",
        "entry_long_arr": "toEntryText(['a','b','c','d'])",
        "save_empty": "canSaveGratitude('   \\n  ')",
        "save_text": "canSaveGratitude('  quiet morning  ')",
        "shown_single": "shownItems(['  a quiet walk  '])",
        "shown_multiline": "shownItems(['  first\\nsecond  '])",
        "shown_legacy": "shownItems(['a', ' ', ' c '])",
        "shown_mixed": "shownItems(['ok', 42, 'two'])",
        "shown_null": "shownItems(null)",
        "payload_trimmed": "payloadItems('  a quiet walk\\nwith coffee  ')",
        "payload_capped": "Array.from(payloadItems('b'.repeat(2500))[0]).length",
        "payload_emoji_boundary": "(() => { const s = payloadItems('a'.repeat(1999) + '\\u{1F600}' + 'z')[0]; return { len: Array.from(s).length, endsEmoji: s.endsWith('\\u{1F600}'), hasLoneSurrogate: /[\\ud800-\\udfff]/.test(s.replace(/\\u{1F600}/gu, '')) }; })()",
        "path": "isUnrecordedPath('/gratitude')",
        "url": "isUnrecordedPath('https://example.com/gratitude?x=1')",
    })
    check("enabled only for true", got["on"] is True and not got["off_default"]
          and not got["off_truthy"] and not got["off_null"])
    check("time default 21:00, valid kept, invalid falls back",
          got["time_default"] == "21:00" and got["time_set"] == "07:30" and got["time_bad"] == "21:00")
    check("toEntryText handles single, multiline, legacy multi-item, null, and caps to 3",
          got["entry_single"] == "Grateful for a quiet morning"
          and got["entry_multiline"] == "line one\nline two"
          and got["entry_legacy"] == "a\nc"
          and got["entry_null"] == ""
          and got["entry_long_arr"] == "a\nb\nc")
    check("Save needs non-blank text", got["save_empty"] is False and got["save_text"] is True)
    check("shownItems omits blanks & non-strings for single, multiline, and legacy entries",
          got["shown_single"] == ["a quiet walk"]
          and got["shown_multiline"] == ["first\nsecond"]
          and got["shown_legacy"] == ["a", "c"]
          and got["shown_mixed"] == ["ok", "two"]
          and got["shown_null"] == [])
    check("payload is a single trimmed string capped at 2000 code points without splitting emoji surrogates",
          got["payload_trimmed"] == ["a quiet walk\nwith coffee"]
          and got["payload_capped"] == 2000
          and got["payload_emoji_boundary"] == {"len": 2000, "endsEmoji": True, "hasLoneSurrogate": False},
          got["payload_emoji_boundary"])
    check("/gratitude is an unrecorded path", got["path"] is True and got["url"] is True)


FILES = [
    "hooks/useGratitude.ts", "lib/gratitude.ts", "pages/Gratitude.tsx",
    "components/gratitude/GratitudeCard.tsx", "components/gratitude/GratitudeDashboardCard.tsx",
    "components/settings/GratitudeSection.tsx",
]


def test_no_analytics():
    print("\ntest_no_analytics")
    for rel in FILES:
        code = strip_comments(read(rel))
        check(f"{rel}: no analytics", "lib/analytics" not in code and "posthog" not in code.lower()
              and not re.search(r"\btrack\s*\(", code) and "<EmptyState" not in code)


def test_screens():
    print("\ntest_screens")
    card = strip_comments(read("components/gratitude/GratitudeCard.tsx"))
    dash_card = strip_comments(read("components/gratitude/GratitudeDashboardCard.tsx"))
    page = strip_comments(read("pages/Gratitude.tsx"))
    check("dashboard card title links to gratitude page",
          "Gratitude Journal" in card and "to={GRATITUDE_PATH}" in card
          and "showTitle = false" in card and "<GratitudeToday showTitle />" in dash_card)
    check("gratitude page does not duplicate the title on GratitudeToday",
          "<GratitudeToday />" in page and "showTitle" not in page)
    check("loading and error states keep titleRow and Retry calls refetch",
          card.count("{titleRow}") >= 3 and "today.refetch()" in card and "today.data === null || !today.data) return null" in card)
    check("fixed subhed", "What are you grateful for today?" in card and "What three things" not in card)
    check("single textarea capped at 2000 with mobile 16px font, IME-safe Cmd/Ctrl+Enter, and key={date} rollover",
          "<textarea" in card and "<input" not in card
          and "maxLength={GRATITUDE_MAX_LEN}" in card
          and "text-base sm:text-sm" in card
          and "e.keyCode !== 229" in card
          and "!e.nativeEvent.isComposing" in card
          and "<GratitudeEditable key={date}" in card
          and "whitespace-pre-wrap" in card
          and "shown.length === 1" in card
          and "<ol " in card
          and "GRATITUDE_MAX_LEN = 2000" in read("lib/gratitude.ts"))
    check("Save disabled until filled", "!canSaveGratitude(text)" in card)
    check("off draws nothing", "enabled !== true) return null" in card)
    hook = strip_comments(read("hooks/useGratitude.ts"))
    check("queries wait for the pref", hook.count("enabled: enabled === true") == 2)
    check("404 is off, anything else throws", "status === 404) return null" in hook and "throw e" in hook)
    layout = strip_comments(read("components/layout/Layout.tsx"))
    check("nav item only when enabled", "useGratitudeEnabled() === true" in layout and "gratitudeOn ? [...glp1Daily, gratitudeItem]" in layout)
    page = strip_comments(read("pages/Gratitude.tsx"))
    check("page redirects home when off", '<Navigate to="/" replace />' in page and "enabled === false" in page)
    wiki = strip_comments(read("pages/Wiki.tsx"))
    check("daily page shows a Gratitude label from the day response",
          "page.gratitude" in wiki and ">Gratitude<" in wiki)
    check("route registered", 'path="/gratitude"' in read("AppRoutes.tsx") and "<Gratitude />" in read("AppRoutes.tsx"))
    check("dashboard mounts the card", "<GratitudeDashboardCard />" in strip_comments(read("pages/Dashboard.tsx")))
    check("settings mounts the section", "<GratitudeSection />" in strip_comments(read("pages/Settings.tsx")))
    check("nav gated on enabled === true", "useGratitudeEnabled() === true" in layout)
    check("Load more pages by before, only on a full page",
          "before=" in hook and "GRATITUDE_PAGE" in hook and "history.hasNextPage" in page and "Load more" in page)
    check("Cancel in edit mode; past rows editable", ">Cancel<" in card and "<GratitudeEditable date={e.date}" in page)
    check("settings section saves the prompt time", "useSetGratitudeTime" in read("components/settings/GratitudeSection.tsx"))
    section = strip_comments(read("components/settings/GratitudeSection.tsx"))
    time_input = section[section.index('type="time"'):section.index("/>", section.index('type="time"'))]
    # HUD-364: saving on change, with the field disabled while it saved, threw
    # focus out after the first digit of "19".
    check("prompt time saves on blur, never per keystroke, and is never disabled",
          "onBlur={commitTime}" in time_input and "disabled" not in time_input
          and "mutate" not in time_input and "value={draft ?? time}" in time_input, time_input)
    commit = section[section.index("function commitTime"):section.index("return (", section.index("function commitTime"))]
    check("the draft isn't dropped when a save starts; it clears once the saved value matches",
          "else setDraft(null)" in commit and "draft === time && !setTime.isPending) setDraft(null)" in section, commit)
    check("a focused draft is saved on unmount, pagehide and going hidden",
          "removeEventListener('pagehide', save)" in section and "'visibilitychange'" in section
          and section.count("save()") >= 2, section)
    # Permission is asked for through lib/push's enableNotifications, from the
    # toggle only (test_web_push.py); no screen calls the browser API itself.
    check("screens don't request permission directly",
          "requestPermission" not in "".join(strip_comments(read(f)) for f in FILES))


def main():
    if not ESBUILD.exists():
        print("  NOT RUN  needs frontend/node_modules (npm ci)")
        return 1
    test_pure_functions()
    test_no_analytics()
    test_screens()
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
