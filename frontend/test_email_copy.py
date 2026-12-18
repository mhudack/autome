#!/usr/bin/env python3
"""Email, as the web app describes it (HUD-55 reviews).

Static checks over the source:

  * the approval banner says how many were emailed, in the PM's words;
  * Settings has the account deletion control, in counsel's copy;
  * the waitlist form says we'll email; /privacy and /terms are public routes linked across footers.

`python frontend/test_email_copy.py`.
"""

import pathlib
import re
import sys

HERE = pathlib.Path(__file__).resolve().parent
SRC = HERE / "src"
ROOT = HERE.parent
failures = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


ESBUILD = HERE / "node_modules" / ".bin" / "esbuild"


def _run_banner(cases):
    """Compile toApproval + approvalSummary alone and run them under node.
    No node_modules is a failure, not a skip (CI installs them)."""
    import json
    import subprocess
    import tempfile
    if not ESBUILD.exists():
        raise AssertionError("needs frontend/node_modules (npm ci)")
    src = (SRC / "pages" / "WaitlistAdmin.tsx").read_text()
    body = src[src.index("type NotEmailedReason"):src.index("function ApprovalBanner")]
    body = re.sub(r"async function decide[\s\S]*?\n}\n", "", body)
    with tempfile.TemporaryDirectory() as tmp:
        mod = pathlib.Path(tmp) / "mod.ts"
        mod.write_text(body + """
const cases = JSON.parse(process.argv[2])
console.log(JSON.stringify(cases.map((c: any) => {
  const a = toApproval(c)
  return { text: approvalSummary(a), copy: a.emailedBefore }
})))
""")
        built = pathlib.Path(tmp) / "mod.js"
        r = subprocess.run([str(ESBUILD), str(mod), "--bundle", "--platform=node", "--format=cjs",
                            f"--outfile={built}"], capture_output=True, text=True)
        if r.returncode != 0:
            raise AssertionError(f"esbuild failed: {r.stderr[-400:]}")
        run = subprocess.run(["node", str(built), json.dumps(cases)], capture_output=True, text=True)
        if run.returncode != 0:
            raise AssertionError(f"node failed: {run.stderr[-400:]}")
        return json.loads(run.stdout)


def test_approval_banner():
    def res(ids, emailed, not_emailed):
        return {"approved": ids, "emails": [f"p{i}@x.test" for i in ids], "emailed": emailed,
                "not_emailed": [{"id": i, "reason": r} for i, r in not_emailed]}
    out = _run_banner([
        res([1, 2, 3], [1, 2, 3], []),
        res([1, 2, 3, 4, 5], [1, 2], [(3, "unverified"), (4, "emailed_before"), (5, "suppressed")]),
        res([1, 2, 3, 4, 5, 6, 7], [1], [(2, "unverified"), (3, "unverified"), (4, "suppressed"),
                                         (5, "suppressed"), (6, "emailed_before"), (7, "emailed_before")]),
        res([1, 2], [1], [(2, "suppressed")]),
    ])
    check("all emailed", out[0]["text"] == "Approved 3. Emailed 3.", out[0]["text"])
    check("one of each reason", out[1]["text"] ==
          "Approved 5. Emailed 2. Not emailed: 1 unverified address, 1 emailed on an earlier approval, "
          "1 bounced or refused.", out[1]["text"])
    check("plurals", out[2]["text"] ==
          "Approved 7. Emailed 1. Not emailed: 2 unverified addresses, 2 emailed on an earlier approval, "
          "2 bounced or refused.", out[2]["text"])
    check("only nonzero reasons", out[3]["text"] == "Approved 2. Emailed 1. Not emailed: 1 bounced or refused.",
          out[3]["text"])
    check("copy holds only the emailed-before addresses",
          out[1]["copy"] == ["p4@x.test"] and out[2]["copy"] == ["p6@x.test", "p7@x.test"]
          and out[0]["copy"] == [] and out[3]["copy"] == [])
    t = (SRC / "pages" / "WaitlistAdmin.tsx").read_text()
    check("button reads Copy {k} not emailed, hidden at zero",
          "`Copy ${k} not emailed`" in t and "{k > 0 && (" in t)
    check("the plain Copy emails label is gone", "'Copy emails'" not in t)
    check("no stale 'no email is sent' copy or comments",
          "No email is sent yet" not in t and "waits on a provider" not in t)


def test_settings_deletion():
    settings = (SRC / "pages" / "Settings.tsx").read_text()
    # HUD-34 replaced the email-us line with the control itself.
    check("Settings has the deletion control",
          'title="Delete your account"' in settings and "/api/account/delete" in settings
          and "contact support" not in settings)
    check("the delete control uses counsel's copy",
          "This deletes your account, your records, your genome and your files within 30 days. "
          "It can't be undone. Download your export first. Withings and Spotify: "
          "disconnect us there too." in settings)


def test_waitlist_form():
    t = (SRC / "pages" / "Waitlist.tsx").read_text()
    i = t.find("We'll email you to confirm, and again when there's a place.")
    check("the line is there", i != -1)
    check("above the submit button", i < t.find('type="submit"'))
    check("waitlist footer links to /privacy and /terms", 'to="/privacy"' in t and 'to="/terms"' in t)
    app = (SRC / "App.tsx").read_text()
    check("App mounts public /privacy, /terms, and legacy :version redirects",
          'path="/privacy"' in app and 'path="/terms"' in app
          and 'path="/privacy/:version"' in app and 'path="/terms/:version"' in app)
    layout = (SRC / "components" / "layout" / "Layout.tsx").read_text()
    demo_layout = (SRC / "demo" / "DemoLayout.tsx").read_text()
    settings = (SRC / "pages" / "Settings.tsx").read_text()
    check("signed-in, demo, and Settings link both /privacy and /terms",
          'to="/privacy"' in layout and 'to="/terms"' in layout
          and 'href="/privacy"' in demo_layout and 'href="/terms"' in demo_layout
          and 'to="/privacy"' in settings and 'to="/terms"' in settings)
    privacy = (SRC / "pages" / "PrivacyPolicy.tsx").read_text()
    terms = (SRC / "pages" / "TermsOfService.tsx").read_text()
    check("Privacy and Terms clear iOS safe area, cite England & Wales, and include non-medical-advice notice",
          "safe-area-inset-bottom" in privacy and "safe-area-inset-bottom" in terms
          and "UK GDPR" in privacy and "laws of England and Wales" in terms
          and "not a doctor" in terms and "consult your physician" in privacy)
    sec1_start = terms.index("1. Not Medical Advice")
    sec1_end = terms.index("</section>", sec1_start)
    sec1 = terms[sec1_start:sec1_end].lower()
    required_tos_phrases = [
        "basically everything in autome is ai-generated and may contain mistakes",
        "may be hallucinated",
        "software bugs",
        "use autome strictly at your own risk",
        "hobby project",
        "as a hobby and a gift",
        "must not be relied on as anything other than a hobby project",
    ]
    missing_tos = [p for p in required_tos_phrases if p not in sec1]
    check("Terms Not Medical Advice section explicitly discloses AI-generated content, hallucinations, bugs, risk, and hobby/gift status",
          not missing_tos, f"missing: {missing_tos}")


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
