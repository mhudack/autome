#!/usr/bin/env python3
"""What the web client says when a lab-report upload fails, and how it shows
a result (HUD-28 final fixes).

  * A code's fallback is word for word the server's text for it, so a
    missing `detail` reads the same as a present one (PM S1).
  * The server's `detail` is shown for any code it sends, known to this build
    or not; only a failure with no code gets the generic copy (PM M3).
  * The workout upload shows its own error, not blood-test copy (PM M1).
  * Onboarding has no special case for an unconnected Claude (PM M4).
  * Converted values display at three significant figures.

uploadFailureText and formatResultValue are TypeScript, so this compiles them
with esbuild and runs the real functions under node.

`python frontend/test_blood_upload_copy.py`.
"""

import json
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOK = os.path.join(ROOT, "frontend", "src", "hooks", "useBloodTests.ts")
ESBUILD = os.path.join(ROOT, "frontend", "node_modules", ".bin", "esbuild")
failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


def read(*parts):
    with open(os.path.join(ROOT, *parts)) as fh:
        return fh.read()


def server_templates() -> dict:
    sys.path.insert(0, ROOT)
    os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
    from backend.routers import upload as up
    return {code: text for code, (_, text) in up.BLOOD_TEST_ERRORS.items()}


def run_ts(calls: list) -> list:
    """Run [fn, args] pairs against the real hook module."""
    with tempfile.TemporaryDirectory() as tmp:
        entry = os.path.join(tmp, "entry.ts")
        with open(entry, "w") as fh:
            fh.write(f"import * as m from {json.dumps(HOOK)}\n")
            fh.write("const calls = JSON.parse(process.argv[2])\n"
                     "console.log(JSON.stringify(calls.map(([f, args]: [string, any[]]) => "
                     "(m as any)[f](...args))))\n")
        built = os.path.join(tmp, "entry.js")
        r = subprocess.run([ESBUILD, entry, "--bundle", "--platform=node", "--format=cjs",
                            f"--outfile={built}", "--log-level=error"], capture_output=True, text=True)
        if r.returncode != 0:
            raise AssertionError(f"esbuild failed: {r.stderr[-400:]}")
        run = subprocess.run(["node", built, json.dumps(calls)], capture_output=True, text=True)
        if run.returncode != 0:
            raise AssertionError(f"node failed: {run.stderr[-400:]}")
        return json.loads(run.stdout)


def test_fallbacks_match_the_server():
    server = server_templates()
    calls = [["uploadFailureText", [{"code": code, "status": 400}]] for code in server]
    client = dict(zip(server, run_ts(calls)))
    for code, text in server.items():
        if text is None or "{" in text:
            continue  # the sandbox's own wording, or filled in per upload
        check(f"fallback {code} is the server's text", client[code] == text, (client[code], text))


def test_detail_wins_for_any_code():
    generic = "This PDF couldn't be read. Upload the original PDF from your lab's portal."
    out = run_ts([
        ["uploadFailureText", [{"code": "a_new_code", "detail": "Server copy.", "status": 422}]],
        ["uploadFailureText", [{"code": "busy", "detail": "Server busy copy.", "status": 429}]],
        ["uploadFailureText", [{"code": "a_new_code", "status": 422}]],
        ["uploadFailureText", [{"status": 503}]],
        ["uploadFailureText", [{"status": 400}]],
        ["uploadFailureText", [None]],
        ["uploadFailureText", [{"message": "Failed to fetch"}]],
        ["uploadFailureText", [{"detail": "codeless detail", "status": 400}]],
    ])
    check("an unknown code's detail is shown", out[0] == "Server copy.", out[0])
    check("a known code's detail is shown", out[1] == "Server busy copy.", out[1])
    check("an unknown code without detail is generic", out[2] == generic, out[2])
    check("a codeless 503 maps to reader_unavailable",
          out[3] == "Reading reports isn't working right now. Try again in a few minutes.", out[3])
    check("a codeless 400 is generic", out[4] == generic, out[4])
    check("no error object is generic", out[5] == generic, out[5])
    check("a network failure is generic", out[6] == generic, out[6])
    check("a detail without a code is not trusted", out[7] == generic, out[7])


def test_format_result_value():
    cases = [(4.1234, "4.12"), (145, "145"), (145.4, "145"), (1234.5, "1235"), (0.04567, "0.0457"),
             (5.0, "5"), (0, "0"), (12.25, "12.3"), (None, "—")]
    out = run_ts([["formatResultValue", [v]] for v, _ in cases])
    for (v, want), got in zip(cases, out):
        check(f"format {v!r} -> {want}", got == want, got)


def test_partial_report_count_line():
    out = run_ts([
        ["markerCountLine", [38, 3, 4]],
        ["markerCountLine", [38, None, 4]],
        ["markerCountLine", [38, 0, 4]],
        ["uploadFailureText", [{"code": "too_complex", "status": 422}]],
    ])
    check("partial report line", out[0] == "38 markers · 3 not read · 4 outside the lab's range", out[0])
    check("no dropped_count, no not-read part", out[1] == "38 markers · 4 outside the lab's range", out[1])
    check("zero dropped, no not-read part", out[2] == "38 markers · 4 outside the lab's range", out[2])
    check("too_complex fallback has no page counts",
          out[3] == "This PDF is too long or complex to read. Upload only the pages with your results.", out[3])
    dropped = read("frontend", "src", "components", "common", "DroppedMarkers.tsx")
    check("an empty names list renders nothing", "if (list.length === 0) return null" in dropped)
    hook = read("frontend", "src", "hooks", "useBloodTests.ts")
    check("partial is optional", "partial?: boolean | null" in hook)


def test_abnormal_is_counted_apart():
    """HUD-81: the lab's directionless 'A' may be inside the range, so it is
    not "outside the lab's range"; it is "N abnormal"."""
    out = run_ts([
        ["markerCountLine", [38, 0, 6, 2]],
        ["markerCountLine", [38, 3, 2, 2]],
        ["markerCountLine", [38, None, 4, 0]],
        ["markerCountLine", [38, None, 4, None]],
        ["markerCountLine", [1, None, 1, 1]],
    ])
    check("abnormal apart", out[0] == "38 markers · 4 outside the lab's range · 2 abnormal", out[0])
    check("only abnormal", out[1] == "38 markers · 3 not read · 0 outside the lab's range · 2 abnormal", out[1])
    check("zero abnormal, no part", out[2] == "38 markers · 4 outside the lab's range", out[2])
    check("an older server, as before", out[3] == "38 markers · 4 outside the lab's range", out[3])
    check("one", out[4] == "1 marker · 0 outside the lab's range · 1 abnormal", out[4])
    hook = read("frontend", "src", "hooks", "useBloodTests.ts")
    check("abnormal_count is optional", "abnormal_count?: number | null" in hook)
    # HUD-78 moved the result card out of Upload.tsx and BloodTestFirst into
    # LabResult, which both the Add data hub and /welcome render.
    for path in (("components", "import", "LabResult.tsx"),):
        src = read("frontend", "src", *path)
        check(f"{path[-1]} passes the abnormal count", "abnormal" in src.split("markerCountLine(", 1)[1].split(")", 1)[0]
              or "abnormalCount)" in src, path)


def test_critical_is_counted():
    """HUD-95: "N of them critical" at the end, only when above zero. Critical results
    are already in the flagged count under their direction, so nothing is
    taken off "outside the lab's range" for them."""
    out = run_ts([
        ["markerCountLine", [38, 0, 6, 2, 1]],
        ["markerCountLine", [38, 3, 4, 0, 2]],
        ["markerCountLine", [38, None, 4, 0, 0]],
        ["markerCountLine", [38, None, 4, None, None]],
        ["markerCountLine", [1, None, 1, 1, 1]],
    ])
    check("critical last", out[0] == "38 markers · 4 outside the lab's range · 2 abnormal · 1 of them critical", out[0])
    check("critical without abnormal", out[1] == "38 markers · 3 not read · 4 outside the lab's range · 2 of them critical", out[1])
    check("zero critical, no part", out[2] == "38 markers · 4 outside the lab's range", out[2])
    check("an older server, as before", out[3] == "38 markers · 4 outside the lab's range", out[3])
    check("one critical A", out[4] == "1 marker · 0 outside the lab's range · 1 abnormal · 1 of them critical", out[4])
    hook = read("frontend", "src", "hooks", "useBloodTests.ts")
    check("critical_count is optional", "critical_count?: number | null" in hook)
    check("a result row's critical is optional", "critical?: boolean | null" in hook)
    for path in (("components", "import", "LabResult.tsx"),):
        src = read("frontend", "src", *path)
        call = src.split("markerCountLine(", 2)[-1].split(")", 1)[0]
        check(f"{path[-1]} passes the critical count", "critical" in call.lower(), call)


def test_flag_labels():
    # A lab's "Abnormal" or "Critical" with no direction is stored as A since
    # HUD-28; it showed as "Low".
    got = run_ts([["flagLabel", ["H"]], ["flagLabel", ["L"]], ["flagLabel", ["A"]]])
    check("flag labels: H, L and A", got == ["High", "Low", "Abnormal"], got)
    result = read("frontend", "src", "components", "import", "LabResult.tsx")
    check("the lab result lists every flagged row, A included", "r.flag != null" in result)


def test_printed_limits_and_unread_count():
    got = run_ts([["formatResultValue", [0.3, "<"]], ["formatResultValue", [90, ">="]],
                  ["formatResultValue", [4.1234, None]],
                  ["reportProvenanceLabels", [{"parser": "rules", "unread_count": 3}]],
                  ["reportProvenanceLabels", [{"parser": "ai", "unread_count": 0}]]])
    check("a printed limit keeps its comparator", got[0] == "<0.3" and got[1] == "≥90", got[:2])
    check("a plain value is unchanged", got[2] == "4.12", got[2])
    check("a stored unread count shows on the report", got[3] == ["3 not read"], got[3])
    check("none read-short, no label", got[4] == ["Read by AI"], got[4])


def test_date_of_birth_hint():
    first = read("frontend", "src", "components", "import", "LabResult.tsx")
    check("dob hint copy", "Biological age also needs your date of birth. Add it in{' '}" in first)
    check("dob hint links to where date of birth is edited", 'to="/health-history"' in first)
    check("dob hint reads the upload response", "result.phenoage_missing" in first)
    check("date of birth is not listed as a missing marker", "date_of_birth: '" not in first)


def test_copy_in_the_pages():
    workout = read("frontend", "src", "components", "import", "StrongImport.tsx")
    check("workout errors show their own copy",
          "strongFailureText(upload.error)" in workout and "uploadFailureText" not in workout)
    lab = read("frontend", "src", "components", "import", "LabImport.tsx")
    first = read("frontend", "src", "components", "import", "LabResult.tsx")
    check("onboarding has no 'next step' special case", "next step" not in first and "next step" not in lab)
    check("lab hint",
          "A PDF of your blood test results, from your lab or hospital portal." in lab)
    check("the lab result names PhenoAge inputs by canonical id",
          all(re.search(rf"\b{k}: '", first) for k in
              ("c_reactive_protein", "lymphocyte_percent", "alkaline_phosphatase", "white_blood_cell_count")))
    onboarding = read("frontend", "src", "components", "onboarding", "BloodTestFirst.tsx")
    check("first run uses the hub's lab import", "<LabImport" in onboarding)
    check("Ask-your-AI on the lab result is only the hint beside Next (HUD-294 §4)",
          first.count("Ask your AI") == first.count('hint="Ask your AI about this report."')
          and "Ask your AI" not in lab and "onAskAi" not in onboarding)
    blood = read("frontend", "src", "pages", "BloodTests.tsx")
    brief = read("frontend", "src", "lib", "labsBrief.ts")
    check("an unresolved series doesn't repeat its unit",
          "!trend.unresolved" in brief and "unitDisplay" in blood)
    check("BiomarkerTrend carries unresolved",
          "unresolved?: string | null" in read("frontend", "src", "hooks", "useBloodTests.ts"))


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        try:
            t()
        except Exception as e:
            check(t.__name__, False, f"{type(e).__name__}: {e}")
    print(f"\n{'FAILED: ' + ', '.join(failures) if failures else 'all passed'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
