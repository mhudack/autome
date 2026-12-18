#!/usr/bin/env python3
"""The support screens keep the rules HUD-68 was built to (frontend side).

Static checks over the source, like the other frontend tests here:

  * message text renders as text — no dangerouslySetInnerHTML, markdown or
    auto-linking anywhere in the support screens (security checklist S10);
  * the one analytics event carries the kind and the entry point and
    nothing else (S16);
  * the four kinds and three statuses have one label each, in one place;
  * the screenshot is off until the person turns it on, and the composer
    lists what is sent from the object it sends;
  * the operator inbox hides itself on a refusal, and reads a granted record
    only when asked (each read is logged in the person's thread);
  * "Report a problem with this" is on each kind of record the issue names,
    carrying a table and an id and nothing else;
  * no email address in the copy, and dates in en-US.

`python frontend/test_support_ui.py`.
"""

import pathlib
import re
import sys

SRC = pathlib.Path(__file__).resolve().parent / "src"
ROOT = SRC.parent.parent

SUPPORT_FILES = [
    SRC / "lib" / "support.ts",
    SRC / "hooks" / "useSupport.ts",
    SRC / "components" / "support" / "FeedbackProvider.tsx",
    SRC / "components" / "support" / "FeedbackComposer.tsx",
    SRC / "components" / "support" / "SupportKit.tsx",
    SRC / "pages" / "Support.tsx",
    SRC / "pages" / "SupportInbox.tsx",
]

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def read(p):
    return p.read_text()


def test_files_exist():
    for p in SUPPORT_FILES:
        check(f"{p.relative_to(SRC)} exists", p.exists())


def test_text_is_text():
    for p in SUPPORT_FILES:
        src = read(p)
        rel = p.relative_to(SRC)
        check(f"{rel}: no dangerouslySetInnerHTML", "dangerouslySetInnerHTML" not in src)
        check(f"{rel}: no markdown renderer", not re.search(r"ReactMarkdown|safeMarkdown|marked\(|remark|linkify", src))
        check(f"{rel}: no innerHTML", "innerHTML" not in src)


def test_analytics_is_two_enums():
    # The server records support_request_sent when the request is stored
    # (services/support.py), across web, iOS and MCP alike. A second capture
    # from the page would count every request twice.
    for p in SRC.rglob("*.ts*"):
        check(f"{p.relative_to(SRC)}: no client-side support_request_sent",
              "support_request_sent" not in read(p)) if "support_request_sent" in read(p) else None
    svc = ROOT / "backend" / "services" / "support.py"
    if svc.exists():
        m = re.search(r'"support_request_sent",\s*\{([^}]*)\}', read(svc))
        keys = sorted(re.findall(r'"(\w+)":', m.group(1))) if m else None
        check("the server's event carries only kind and entry", keys == ["entry", "kind"], str(keys))


def test_api_contract():
    hooks = read(SRC / "hooks" / "useSupport.ts")
    check("create sends message, entry, metadata and record",
          all(k in hooks for k in ("message: r.message", "entry: r.entry", "metadata: toMetadata(r.context)", "record: r.reference")))
    check("screenshot goes to the attachments route as `file`", "form.set('file', r.screenshot)" in hooks and "/attachments`" in hooks)
    check("draft send carries the confirm header", "'X-HH-Confirm': 'send'" in hooks)
    check("draft send carries the content hash", "content_hash: v.contentHash" in hooks)
    check("operator status and kind go by PATCH", "method: 'PATCH'" in hooks)
    lib = read(SRC / "lib" / "support.ts")
    check("metadata names route_template", "route_template: ctx.route" in lib)
    routes = read(SRC / "AppRoutes.tsx")
    for path in ("/support", "/support/:id", "/support/drafts/:id", "/operator/support", "/operator/support/:id"):
        check(f"route {path}", f'path="{path}"' in routes)
    for tmpl in ("support_reply.txt", "support_request_operator.txt"):
        t = ROOT / "backend" / "services" / "mail" / "templates" / tmpl
        if t.exists():
            m = re.search(r"\$\{site_url\}(/[a-z/]+)/\$\{request_id\}", read(t))
            check(f"{tmpl} links to a route the app has", m and f'path="{m.group(1)}/:id"' in routes, m and m.group(1))


def test_labels_live_in_one_place():
    lib = read(SRC / "lib" / "support.ts")
    for label in ["Something's wrong", "A question", "An idea", "'Other'", "'Open'", "'Waiting on you'", "'Resolved'"]:
        check(f"lib/support.ts defines {label}", label in lib)
    for p in SUPPORT_FILES:
        if p.name == "support.ts":
            continue
        src = read(p)
        check(f"{p.relative_to(SRC)}: kind labels come from KIND_LABEL",
              "Something's wrong" not in src and "Waiting on you'" not in src)
    m = re.search(r"STATUSES = \[([^\]]*)\]", lib)
    check("statuses match the migration's CHECK", m and re.findall(r"'(\w+)'", m.group(1)) == ["open", "waiting", "resolved"])
    mig = ROOT / "backend" / "migrations" / "m182_support.py"
    if mig.exists():
        check("migration has the same statuses", "('open', 'waiting', 'resolved')" in read(mig))
        check("migration has the same kinds", "('problem', 'question', 'idea', 'other')" in read(mig))


def test_composer():
    src = read(SRC / "components" / "support" / "FeedbackComposer.tsx")
    check("screenshot is off by default", "const [wantShot, setWantShot] = useState(false)" in src)
    check("a screenshot is sent only when switched on", "screenshot: wantShot ? shot : null" in src)
    check("the screenshot is previewed before sending", "<img" in src and "shotUrl" in src)
    check("the attached fields are listed from the context that is sent",
          "contextRows(ctx" in src and "context: ctx" in src)
    check("the message limit is enforced", "MESSAGE_MAX" in src and "over" in src)
    check("a reference goes as table + id only",
          "{ table: reference.table, id: reference.id }" in src)
    check("a reference the server refuses is listed as not attached", "'Not attached'" in src)
    check("the textarea is 16px on a phone", "text-base sm:text-sm" in src)
    lib = read(SRC / "lib" / "support.ts")
    check("the route is the route shape, not the URL", "route: routeShape(pathname)" in lib)
    for f in ["app_version", "app_commit", "platform", "platform_version", "route"]:
        check(f"context carries {f}", f"{f}:" in lib)


def test_operator_inbox():
    src = read(SRC / "pages" / "SupportInbox.tsx")
    check("inbox sends a refused person home", src.count('<Navigate to="/" replace />') >= 2)
    check("granted record is a mutation, run on a press", "granted.mutate()" in src)
    hooks = read(SRC / "hooks" / "useSupport.ts")
    m = re.search(r"export function useGrantedRecord.*?\n}\n", hooks, re.S)
    check("useGrantedRecord is not a query (no read on load)", m and "useMutation" in m.group(0) and "useQuery(" not in m.group(0) and "useQuery({" not in m.group(0))
    settings = read(SRC / "pages" / "Settings.tsx")
    check("the Settings entry is drawn only for an operator", "if (!isOperator) return null" in settings)


def test_record_reports():
    # Every table the page points at is one the server can resolve.
    recs = ROOT / "backend" / "services" / "support_records.py"
    allowed = set(re.findall(r'^    "(\w+)": Spec\(', read(recs), re.M)) if recs.exists() else None
    want = {
        "pages/BloodTests.tsx": ['table="blood_test_reports"'],
        "components/labs/LabsDrawer.tsx": ['table="blood_test_reports"', 'table="blood_test_results"'],
        "pages/VariantDetail.tsx": ['table="variants"'],
        "components/food/NutritionLabelModal.tsx": ['table="food_log"'],
        "pages/WorkoutDetail.tsx": ["table={WORKOUT_TABLE[w.source]!}", "strong: 'strong_workouts'", "manual: 'manual_workouts'"],
        "components/genome/CpicDiplotypes.tsx": ['table="pharmcat_diplotypes"'],
        "components/dna/InsightRow.tsx": ['table="dna_insights"'],
    }
    for rel, needles in want.items():
        src = read(SRC / rel)
        check(f"{rel} imports ReportProblem", "ReportProblem" in src)
        for n in needles:
            check(f"{rel} reports {n}", n in src)
        if allowed is not None:
            for t in re.findall(r'table="(\w+)"', src) + re.findall(r"(?:strong|manual): '(\w+)'", src):
                check(f"{rel}: {t} is referenceable on the server", t in allowed)
    kit = read(SRC / "components" / "support" / "SupportKit.tsx")
    check("ReportProblem opens the composer from a record",
          "entry: 'record'" in kit and "reference: { table, id, label }" in kit)


def test_copy():
    email = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[a-z]{2,}")
    for p in SUPPORT_FILES:
        src = read(p)
        rel = p.relative_to(SRC)
        check(f"{rel}: no email address", not email.search(src), str(email.findall(src)))
        check(f"{rel}: no en-GB", "en-GB" not in src)
        check(f"{rel}: no gray-* utilities", not re.search(r"\bgray-\d", src))


def test_privacy_copy():
    # Privacy counsel's wording, verbatim (HUD-68 review). Whitespace in JSX
    # is collapsed before comparing.
    flat = lambda t: re.sub(r"\s+", " ", t)
    thread = flat(read(SRC / "pages" / "Support.tsx"))
    check("grant disclosure is counsel's text",
          "A person at Autome will see it, only to answer this request. Access ends after 7 days, "
          "when the request is resolved, or when you revoke it. Each time they open it, it's listed below." in thread)
    check("old grant caption is gone", "For 7 days, or until this request is resolved." not in thread)
    composer = flat(read(SRC / "components" / "support" / "FeedbackComposer.tsx"))
    check("screenshot disclosure", "Support sees everything in the image. Crop out anything you don't want to send." in composer)
    check("who reads it, above Send", "Read by the Autome team." in composer
          and composer.index("Read by the Autome team.") < composer.index('type="submit"'))
    check("one Close in the sent confirmation", composer.count(">Close</button>") <= 1)
    check("the person can close their request", "useCloseRequest" in thread and "Close this request?" in thread)
    check("grant pill wraps at phone width", "GRANT_PILL_CLS" in thread and "whitespace-normal" in thread
          and "shrink-0" not in re.search(r"const GRANT_PILL_CLS =[^\n]*\n[^\n]*\n[^\n]*", read(SRC / "pages" / "Support.tsx")).group(0))
    check("iOS draft page opens the browser", "Browser.open(" in thread and "Send this from the web app." in thread)
    inbox = read(SRC / "pages" / "SupportInbox.tsx")
    check("inbox rows carry a preview, as THEME.md says", "r.preview" in inbox)
    check("person's list carries a preview", "r.preview" in thread)
    for p in (SRC / "pages" / "Support.tsx", SRC / "components" / "support" / "FeedbackComposer.tsx"):
        check(f"{p.name}: no hard-coded rate-limit sentence", "limit of" not in read(p))


def _run():
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(name)
            fn()
    if failures:
        print(f"\n{len(failures)} failed")
        sys.exit(1)
    print("\nall passed")


if __name__ == "__main__":
    _run()
