#!/usr/bin/env python3
"""The demo's screens can't be mistaken for anyone's data, ask no AI, keep
nothing, and send only what they should (HUD-30).

  D-10  No chat box, ask field, first-question button or connect-Claude
        flow anywhere in the demo; the answers render through
        safeUrlTransform.
  D-11  The banner is in the frame, on every screen, with no way to dismiss
        it. The demo writes no storage and imports nothing that syncs a
        widget, HealthKit, push, the setup checklist or wiki drafts.
  D-12  Only demo_opened, demo_screen_viewed and demo_signup_clicked, each
        with demo: true; no identify(); /demo routes reduce to their shape
        (run under node).
  D-16  Every way out is a plain anchor to /waitlist or /login with nothing
        attached.
  D-17  "Explore a demo" is hidden on native.

`python frontend/test_demo_ui.py`.
"""

import json
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "frontend", "src")
DEMO = os.path.join(SRC, "demo")
ESBUILD = os.path.join(ROOT, "frontend", "node_modules", ".bin", "esbuild")
failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


def read(*parts):
    with open(os.path.join(*parts)) as fh:
        return fh.read()


def strip_comments(text):
    """Code only: block comments, JSX comments and // line comments removed
    (a // after a colon is a URL and stays)."""
    text = re.sub(r"/\*[\s\S]*?\*/", "", text)
    return re.sub(r"(^|[^:])//[^\n]*", r"\1", text)


def demo_files():
    """The demo's code, comments removed. demoFetch.ts names the paths it
    refuses, so it is scanned by test_demo_fetch.py instead."""
    out = {}
    for dirpath, _, files in os.walk(DEMO):
        for f in files:
            if f.endswith((".ts", ".tsx")) and f != "demoFetch.ts":
                p = os.path.join(dirpath, f)
                out[os.path.relpath(p, SRC)] = strip_comments(read(p))
    return out


def test_no_live_ai_or_input():
    files = demo_files()
    check("the demo has screens to scan", len(files) >= 9, sorted(files))
    banned = [r"<textarea", r"<input", r"<form", r"contentEditable", r"FloatingChat", r"useClaude",
              r"chat/", r"/api/chat", r"first-question", r"onboarding", r"ConnectClaude", r"claude_account",
              r"assistant/ask", r"useMutation", r"api\.post", r"method: 'POST'"]
    for name, text in files.items():
        for pat in banned:
            check(f"{name} has no {pat}", not re.search(pat, text))
    answers = files[os.path.join("demo", "pages", "DemoAnswers.tsx")]
    check("answers render through safeUrlTransform",
          "<ReactMarkdown urlTransform={safeUrlTransform}>" in answers)
    check("answers never render raw HTML", "dangerouslySetInnerHTML" not in "".join(files.values())
          and "rehype-raw" not in answers)


def test_banner_and_storage():
    layout = read(DEMO, "DemoLayout.tsx")
    check("banner text", "export const BANNER_TEXT = 'Sample data for a made-up person.'" in layout)
    i = layout.find("{BANNER_TEXT}")
    check("the banner renders unconditionally in the frame",
          i > 0 and "data-demo-banner" in layout and "{name && <span" in layout)
    before = layout[max(0, i - 600):i]
    check("the banner has no dismiss control or condition",
          "onClick" not in before.split("data-demo-banner")[-1] and "&& (" not in before.split("data-demo-banner")[-1])
    root = read(DEMO, "DemoRoot.tsx")
    check("every screen renders inside the layout", root.count("<DemoLayout") == 1 and "<Routes>" in root)
    files = demo_files()
    for name, text in files.items():
        for pat in ("localStorage", "sessionStorage", "indexedDB", "document.cookie", "SetupChecklist",
                    "widgetBridge", "syncWidgetSession", "healthSync", "healthkit", "lib/push", "registerPush",
                    "wikiDrafts", "AuthContext", "useAuth", "signOut", "nativeFetch", "Preferences"):
            check(f"{name} doesn't touch {pat}", pat not in text)
    check("the demo keeps the theme preference read-only (no toggle)", "toggleTheme" not in "".join(files.values()))
    check("on a phone the banner names the persona",
          "`${BANNER_TEXT.slice(0, -1)}: ${firstName}.`" in layout and 'className="font-semibold sm:hidden"' in layout)
    check("Get started is the solid header pill pointing to /login at every width",
          '<SignUpLink placement="header" target="/login" className={INK_PILL}>' in layout
          and 'Get started' in layout and 'target="/waitlist"' not in layout)


def test_analytics_keeps_nothing_on_demo_pages():
    """V1: PostHog's persistence is memory on a demo page and its default
    elsewhere; checked in source and under node."""
    an = read(SRC, "lib", "analytics.ts")
    check("posthog.init takes demoPersistence()", "persistence: demoPersistence()," in an)
    check("not disable_persistence", "disable_persistence" not in an)
    if not os.path.exists(ESBUILD):
        check("esbuild present", False)
        return
    with tempfile.TemporaryDirectory() as d:
        mod = os.path.join(d, "a.mjs")
        subprocess.run([ESBUILD, os.path.join(SRC, "lib", "analytics.ts"), "--bundle", "--format=esm",
                        "--platform=neutral", "--external:posthog-js", "--log-level=error",
                        "--main-fields=module,main", "--define:import.meta.env.VITE_POSTHOG_KEY=undefined",
                        f"--outfile={mod}"], check=True)
        h = os.path.join(d, "h.mjs")
        with open(h, "w") as fh:
            fh.write("globalThis.window = { location: { origin: 'https://example.com', pathname: '/' } };\n"
                     f"const M = await import({json.dumps(mod)});\n"
                     "const out = [];\n"
                     "for (const p of ['/demo', '/demo/labs', '/', '/wiki/demo', '/demolition']) {"
                     " window.location.pathname = p; out.push(M.demoPersistence()); }\n"
                     "console.log(JSON.stringify(out));\n")
        r = subprocess.run(["node", h], capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            check("analytics bundles under node", False, r.stderr[-800:])
            return
        got = json.loads(r.stdout.strip().splitlines()[-1])
        check("memory on /demo pages only", got == ["memory", "memory", "localStorage+cookie",
                                                    "localStorage+cookie", "localStorage+cookie"], got)


def test_events():
    files = demo_files()
    allt = "".join(files.values())
    check("no identify() in the demo", "identify(" not in allt and "resetAnalytics" not in allt)
    names = set(re.findall(r"demoTrack\('([a-z_]+)'", allt))
    check("only the three demo events", names <= {"demo_opened", "demo_screen_viewed", "demo_signup_clicked"}, names)
    an = files[os.path.join("demo", "analytics.ts")]
    check("every demo event carries demo: true", "track(event, { ...props, demo: true }, opts)" in an)
    check("the pageview carries demo: true", "trackPageview(pathname, { demo: true })" in an)
    check("no bare track() in demo screens",
          all("track(" not in t.replace("demoTrack(", "").replace("track(event", "")
              for n, t in files.items() if n != os.path.join("demo", "analytics.ts")))


def test_route_shapes_under_node():
    if not os.path.exists(ESBUILD):
        check("esbuild present", False)
        return
    with tempfile.TemporaryDirectory() as d:
        mod = os.path.join(d, "a.mjs")
        subprocess.run([ESBUILD, os.path.join(SRC, "lib", "analytics.ts"), "--bundle", "--format=esm",
                        "--platform=neutral", "--external:posthog-js", "--log-level=error",
                        "--main-fields=module,main", "--define:import.meta.env.VITE_POSTHOG_KEY=undefined",
                        f"--outfile={mod}"], check=True)
        h = os.path.join(d, "h.mjs")
        with open(h, "w") as fh:
            fh.write("globalThis.window = { location: { origin: 'https://example.com' } };\n"
                     f"const M = await import({json.dumps(mod)});\n"
                     "const cases = ['/demo', '/demo/labs', '/demo/labs/xyz', '/demo/secret-thing', "
                     "'/demo/journal', '/wiki/journal', '/wiki/Alice', '/dna/gene/BRCA2'];\n"
                     "console.log(JSON.stringify(cases.map(c => M.routeShape(c))));\n")
        r = subprocess.run(["node", h], capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            check("analytics bundles under node", False, r.stderr[-800:])
            return
        got = json.loads(r.stdout.strip().splitlines()[-1])
        check("route shapes", got == ["/demo", "/demo/labs", "/demo/labs/:id", "/demo/:id", "/demo/journal",
                                      "/wiki/:page", "/wiki/:page", "/dna/gene/:id"], got)


def test_ways_out():
    files = demo_files()
    allt = "".join(files.values())
    hrefs = re.findall(r'href=\{?["\'`]([^"\'`]+)', allt)
    targets = re.findall(r'target="(/[a-z]+)"', allt)
    check("anchors out go to the landing, the waitlist, sign-in or the policies only",
          set(hrefs) <= {"/", "/privacy", "/terms"} and set(targets) <= {"/waitlist", "/login"}, (hrefs, targets))
    check("SignUpLink is a plain anchor with the bare target", "<a href={target}" in files[os.path.join("demo", "DemoLayout.tsx")])
    links = re.findall(r'<(?:Nav)?Link[^>]*\bto=\{?[`"\']([^`"\'}]+)', allt)
    check("in-app links stay inside /demo", links and all(l.startswith("/demo") for l in links), links)
    check("no navigate() out of the demo", "useNavigate" not in allt)
    check("nothing carries state out (no query on a way out)", "?email" not in allt and "/waitlist?" not in allt)


def test_landing_link_is_web_only():
    login = read(SRC, "pages", "Login.tsx")
    i = login.find("Explore a demo")
    block = login[max(0, i - 700):i]
    check("Explore a demo exists", i > 0)
    check("it's inside !IS_NATIVE", "{!IS_NATIVE && (" in block)
    check("it's a plain anchor to /demo", '<a href="/demo"' in block)


def test_demo_matches_product_surfaces():
    overview = read(DEMO, "pages", "DemoOverview.tsx")
    charts = read(DEMO, "pages", "DemoOverviewCharts.tsx")
    combined = overview + "\n" + charts
    layout = read(DEMO, "DemoLayout.tsx")
    training = read(DEMO, "pages", "DemoTraining.tsx")
    labs = read(DEMO, "pages", "DemoLabs.tsx")
    for real_comp in ("<CalorieMeter", "<MacroBars", "<WorkoutTrendBandsView", "<BiometricsPanelView", "<CaltrackPanel"):
        check(f"Demo dashboard renders real {real_comp}", real_comp in combined)
    check("DemoOverview lazy-loads DemoOverviewCharts (keeps Recharts off critical path)",
          "lazy(() => import('./DemoOverviewCharts'))" in overview)
    check("DemoOverviewCharts passes bodyCompositionTo={null}", "bodyCompositionTo={null}" in charts)
    check("Demo dashboard has no invented drinks/HRV module",
          "Sleep, HRV and drinks" not in combined and "alcohol_drinks" not in combined)
    for label in ("'Dashboard'", "'Workouts'", "'Labs'", "'DNA'", "'Wiki'"):
        check(f"DemoLayout nav uses product label {label}", label in layout)
    check("DemoTraining separates The year slab from Last 12 weeks bands",
          '<Card title="The year">' in training and '<Card title="Last 12 weeks">' in training)
    check("DemoLabs has Flagged only toggle gated on flaggedCount > 0",
          "flaggedCount > 0" in labs and "Flagged only" in labs)


def test_demo_workout_trends_under_node():
    if not os.path.exists(ESBUILD):
        check("esbuild present", False)
        return
    with tempfile.TemporaryDirectory() as d:
        mod = os.path.join(d, "wt.mjs")
        subprocess.run([ESBUILD, os.path.join(DEMO, "workoutTrends.ts"), "--bundle", "--format=esm",
                        "--platform=neutral", "--log-level=error", "--main-fields=module,main",
                        f"--outfile={mod}"], check=True)
        h = os.path.join(d, "h.mjs")
        with open(h, "w") as fh:
            fh.write(f"const M = await import({json.dumps(mod)});\n"
                     "const sample = [\n"
                     "  { workout_no: 1, date: '2026-11-20', type: 'Run', title: 'Easy', duration_min: 90, avg_hr: 135, kcal: 600, distance_km: 12, pace_per_km: '5:30', exercises: [], notes: null },\n"
                     "  { workout_no: 2, date: '2026-11-18', type: 'Ride', title: 'Ride', duration_min: 70, avg_hr: 130, kcal: 500, distance_km: 30, pace_per_km: null, exercises: [], notes: null },\n"
                     "  { workout_no: 3, date: '2026-11-19', type: 'Strength', title: 'Lift', duration_min: 50, avg_hr: 115, kcal: 300, distance_km: null, pace_per_km: null, exercises: [{ name: 'Squat', sets: 3, reps: 5, weight_kg: 100 }], notes: null },\n"
                     "  { workout_no: 4, date: '2026-11-10', type: 'Strength', title: 'No sets', duration_min: 30, avg_hr: 110, kcal: 200, distance_km: null, pace_per_km: null, exercises: [], notes: null },\n"
                     "  { workout_no: 5, date: '2026-11-25', type: 'Run', title: 'Future', duration_min: 60, avg_hr: 140, kcal: 400, distance_km: 10, pace_per_km: '5:00', exercises: [], notes: null },\n"
                     "];\n"
                     "const res = M.buildDemoWorkoutTrends(sample, '2026-11-21');\n"
                     "console.log(JSON.stringify(res));\n")
        r = subprocess.run(["node", h], capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            check("workoutTrends bundles and runs under node", False, r.stderr[-600:])
            return
        res = json.loads(r.stdout.strip().splitlines()[-1])
        rows = res["rows"]
        check("12 ISO weeks returned", len(rows) == 12, len(rows))
        cur = rows[-1]
        prev = rows[-2]
        check("current week Monday is 2026-11-16", cur["date"] == "2026-11-16" and cur["current"] is True, cur)
        check("current week aggregates zone2 (160 min >= 150 goal) and ignores future workout",
              cur["z2"] == 160 and cur["z2met"] is True, cur)
        check("current week computes tonnage (1500 kg) and hardSets (3)",
              cur["sessions"] == 1 and cur["tonnage"] == 1500 and cur["hardSets"] == 3 and cur["stub"] is False, cur)
        check("prior week empty-exercise strength session is a stub with null tonnage/hardSets",
              prev["sessions"] == 1 and prev["tonnage"] is None and prev["hardSets"] is None and prev["stub"] is True, prev)
        check("lastStrengthDaysAgo is 2 days (Nov 19 -> Nov 21)", res["lastStrengthDaysAgo"] == 2, res["lastStrengthDaysAgo"])
        check("7-day headline counts 3 workouts and 210 min (excluding Nov 10 and future Nov 25)",
              res["last7Count"] == 3 and res["last7Minutes"] == 210, (res["last7Count"], res["last7Minutes"]))


def _run():
    for t in (test_no_live_ai_or_input, test_banner_and_storage, test_analytics_keeps_nothing_on_demo_pages,
              test_events, test_route_shapes_under_node,
              test_ways_out, test_landing_link_is_web_only, test_demo_matches_product_surfaces,
              test_demo_workout_trends_under_node):
        try:
            t()
        except Exception as e:  # noqa: BLE001
            check(t.__name__, False, f"{type(e).__name__}: {e}")
    print("all passed" if not failures else f"{len(failures)} failed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
