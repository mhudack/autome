#!/usr/bin/env python3
"""Reading steps, sleep, heart rate and the rest from Apple Health (HUD-25).

Static checks over the Swift and TypeScript — the behavior runs on a phone.
The ones that matter:

  * the permission sheet asks to READ exactly the eight types and to write
    nothing (narrowest set, asked at connect, not at launch);
  * an anchor is stored only after the server accepted what it covered —
    the other order loses data the first time an upload fails;
  * an empty read is "No data from Apple Health yet", never "denied":
    HealthKit hides read refusals, so the app cannot know;
  * no health value leaves for analytics from this path.

`python frontend/test_healthkit_vitals.py`.
"""

import pathlib
import re
import sys

HERE = pathlib.Path(__file__).resolve().parent
SWIFT = (HERE / "ios" / "App" / "App" / "HealthKitPlugin.swift").read_text()
PLIST = (HERE / "ios" / "App" / "App" / "Info.plist").read_text()
VITALS = (HERE / "src" / "lib" / "healthVitals.ts").read_text()
AUTH = (HERE / "src" / "contexts" / "AuthContext.tsx").read_text()

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def _between(src, start, end):
    i = src.index(start)
    return src[i:src.index(end, i)]


def test_the_read_set_is_the_eight_types():
    body = _between(SWIFT, "private func vitalsReadTypes()", "@objc func requestVitalsAuthorization")
    ids = set(re.findall(r"\.(\w+)", body.split("for id in ids")[0].split("[HKQuantityTypeIdentifier] = [")[1]))
    want = {"stepCount", "activeEnergyBurned", "restingHeartRate", "heartRate",
            "heartRateVariabilitySDNN", "vo2Max", "bodyMass"}
    check("quantity read types are exactly the seven", ids == want, ids ^ want)
    check("plus sleep analysis", ".sleepAnalysis" in body)


def test_vitals_ask_to_write_nothing():
    body = _between(SWIFT, "@objc func requestVitalsAuthorization", "@objc func readVitals")
    check("toShare is empty", "requestAuthorization(toShare: [], read: read)" in body)
    check("guarded by the exception barrier", "guarded(\"vitals authorization\"" in body)


def test_methods_are_registered():
    for m in ("requestVitalsAuthorization", "readVitals"):
        check(f"{m} is in pluginMethods", f'CAPPluginMethod(name: "{m}"' in SWIFT)


def test_every_vitals_query_is_guarded():
    tail = SWIFT[SWIFT.index("// ─── Vitals (HUD-25)"):]
    executes = tail.count("self.store.execute(")
    guarded = len(re.findall(r"guarded\([^)]*\{\s*self\.store\.execute\(", tail))
    check("every execute in the vitals code is inside guarded()", executes and executes == guarded,
          f"{guarded}/{executes}")


def test_own_writes_left_out_of_totals():
    check("totals exclude this app's own samples", "notPredicateWithSubpredicate: HKQuery.predicateForObjects(from: HKSource.default())" in SWIFT)


def test_incremental_reads_have_no_date_predicate():
    """A deletion has no date; a date predicate on an incremental anchored
    query could hide it. Only the first read (no anchor) is bounded."""
    n = len(re.findall(r"let predicate = anchor == nil\s*\?", SWIFT))
    check("each anchored read bounds only the first connect", n >= 3, n)


def test_anchor_saved_after_upload():
    body = _between(VITALS, "const readAndSend = async", "// Aggregates only: the days before")
    up, save = body.find("await upload("), body.find("saveAnchors(")
    check("upload happens before the anchor is stored", 0 <= up < save, f"{up} {save}")
    check("a trailing re-read never moves the anchor", "!opts.window && r.anchor" in body)


def _code_only(src):
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return "\n".join(line.split("//")[0] for line in src.splitlines())


def test_no_denied_copy():
    check("empty read says 'No data from Apple Health yet.'", "No data from Apple Health yet." in VITALS)
    code = _code_only(VITALS)
    for word in ("denied", "not allowed", "refused"):
        check(f"no '{word}' in healthVitals.ts strings", word not in code.lower())


def test_no_analytics_from_this_path():
    check("healthVitals.ts imports no analytics", "analytics" not in VITALS and "posthog" not in VITALS.lower())


def test_sync_runs_at_launch_and_foreground():
    check("deferred sync at launch", "syncVitals()" in AUTH)
    check("foreground sync registered", "startVitalsForegroundSync()" in AUTH)


def test_usage_description_names_what_is_read():
    m = re.search(r"<key>NSHealthShareUsageDescription</key>\s*<string>([^<]*)</string>", PLIST)
    text = (m.group(1) if m else "").lower()
    for word in ("steps", "heart rate", "sleep", "weight"):
        check(f"NSHealthShareUsageDescription mentions {word}", word in text, text)


def test_vo2_max_test_type_is_read():
    check("Swift reads HKMetadataKeyVO2MaxTestType", "HKMetadataKeyVO2MaxTestType" in SWIFT)
    check("and sends it as vo2_test_type", 'r["vo2_test_type"]' in SWIFT)


def test_dashboard_steps_are_a_whole_day():
    dash = (HERE / "src" / "components" / "dashboard" / "DailyHealthSection.tsx").read_text()
    check("the Steps cell reads yesterday, as Oura's Activity cell does",
          "appleOn(vitals?.data, 'steps', shiftDay(localDay(), -1))" in dash)


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        print(t.__name__)
        try:
            t()
        except Exception as e:  # a crash is a failure, not a skip
            failures.append(f"{t.__name__} raised {type(e).__name__}: {e}")
            print(f"  FAIL raised {e!r}")
    print(f"\n{len(failures)} failure(s)")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    _run()
