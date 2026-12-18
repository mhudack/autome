#!/usr/bin/env python3
"""HUD-532 / HUD-539: Unified Findings statistical cards & Dashboard CorrelationsCard checks.

Verifies:
  1. Full-width chart layout in UnifiedFindingCard (no max-w-lg / sm:max-w-[360px] caps,
     1:1 pixel responsive ScatterVisual via useMeasuredWidth + labAxis, full-width
     honest-zero GroupBarVisual, Recharts-free bundle isolation).
  2. Readable proportional font-body headlines, multi-paragraph .prose-body
     explanations (15px), subtle secondary metadata (technical_label, range_label,
     merged_products, freshness_label), and top-4 Dashboard CorrelationsCard layout.
  3. Mobile Contract ergonomics (>= 44px mobile touch targets, no-scrollbar rails)
     and security guards (zero dangerouslySetInnerHTML, isSafeInternalLink).
  4. Runtime behavior of pure TS helpers in src/lib/correlations.ts via esbuild + node.

Plain Python, no pytest: `python frontend/test_correlations_page.py`.
"""

import json
import pathlib
import re
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent
SRC = ROOT / "src"
ESBUILD = ROOT / "node_modules" / ".bin" / "esbuild"
failures: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


def read(rel: str) -> str:
    return (SRC / rel).read_text(encoding="utf-8")


def strip_comments(src: str) -> str:
    src = re.sub(r"/\*[\s\S]*?\*/", "", src)
    return re.sub(r"(^|[^:])//[^\n]*", r"\1", src)


def test_source_structure() -> None:
    print("\ntest_source_structure")
    life_page = read("pages/LifeInsights.tsx")
    unified = read("components/insights/UnifiedFindingCard.tsx")
    card = read("components/dashboard/CorrelationsCard.tsx")
    hook = read("hooks/useCorrelations.ts")
    lib = read("lib/correlations.ts")
    life_code = strip_comments(life_page)
    unified_code = strip_comments(unified)
    card_code = strip_comments(card)

    # 1. Charts aligned to the embedded .prose-body (68ch @ 15px font-body) column & Recharts isolation
    check(
        "CORRELATION_PROSE_COLUMN_CLS matches .prose-body measure (68ch at 15px font-body normal-nums)",
        re.search(
            r"export const CORRELATION_PROSE_COLUMN_CLS\s*=\s*['\"]w-full max-w-\[68ch\] font-body text-\[15px\] normal-nums['\"]",
            card_code,
        )
        is not None,
    )
    check(
        "UnifiedFindingCard aligns folded & standalone charts to the shared embedded prose text column (no max-w-lg cap)",
        "max-w-lg" not in unified
        and 'className={`${CORRELATION_PROSE_COLUMN_CLS} space-y-3`}' in unified
        and 'className={`${CORRELATION_PROSE_COLUMN_CLS} space-y-3.5`}' in unified
        and 'className="w-full pt-0.5"' in unified,
    )
    check(
        "CorrelationsCard.tsx aligns expanded charts to the shared embedded prose text column",
        'className={`${CORRELATION_PROSE_COLUMN_CLS} space-y-3`}' in card,
    )
    check(
        "GroupBarVisual and ScatterVisual explicitly keep font-mono tabular-nums inside the font-body column",
        card_code.count("} font-mono tabular-nums`") >= 2,
    )
    check(
        "ScatterVisual removes cramped sm:max-w-[360px] cap and uses useMeasuredWidth + labAxis",
        "max-w-[360px]" not in card
        and "useMeasuredWidth" in card
        and "labAxis" in card
        and 'data-chart="scatter"' in card,
    )
    check(
        "GroupBarVisual uses full-width bars with honest zero scale and no truncated w-32 labels",
        'data-chart="groups"' in card
        and "w-32 sm:w-44 truncate" not in card
        and "scaleTicks" in card,
    )
    check(
        "CorrelationsCard, UnifiedFindingCard, and LifeInsights stay Recharts-free (keeps vendor-charts off Dashboard & /insights)",
        "recharts" not in card_code.lower()
        and "recharts" not in unified_code.lower()
        and "recharts" not in life_code.lower()
        and "panelKit" not in card_code
        and "panelKit" not in unified_code
        and "panelKit" not in life_code,
    )

    # 2. Typography & readable multi-paragraph layout
    check(
        "UnifiedFindingCard renders headlines in proportional font-body",
        'className="font-body normal-nums' in unified
        and "{finding.headline}" in unified
        and "{insight.verdict}" in unified,
    )
    check(
        "CorrelationsCard.tsx renders headlines in proportional font-body",
        'className="font-body normal-nums' in card and "{f.headline}" in card,
    )
    check(
        "UnifiedFindingCard renders multi-paragraph .prose-body at 15px",
        "getFindingParagraphs(finding)" in unified
        and "prose-body text-[15px] text-neutral-700 dark:text-neutral-300" in unified,
    )
    check(
        "CorrelationsCard.tsx shows top 4 findings with inline .prose-body summary + range pill + freshness + #findings deep-link",
        "visible.slice(0, 4)" in card
        and "line-clamp-2" in card
        and "f.freshness_label" in card
        and "rangeStatusTextClass" in card
        and "/insights?category=${f.category}#findings" in card,
    )
    check(
        "FindingMetadataStrip supports technical_label, range_label, and merged_products in card and unified feed",
        "FindingMetadataStrip" in card
        and "FindingMetadataStrip" in unified
        and "Includes {merged.join(', ')}" in card
        and "finding.range_label" in card
        and "getTechnicalLabel" in card,
    )
    check(
        "useCorrelations.ts declares all HUD-532 backward-compatible optional fields",
        all(
            field in hook
            for field in (
                "detail?: string | null",
                "technical_label?: string | null",
                "range_status?: CorrelationRangeStatus | null",
                "range_label?: string | null",
                "merged_products?: string[] | null",
                "importance_score?: number",
                "novelty_score?: number",
                "freshness_label?: string | null",
            )
        ),
    )

    # 3. Mobile contract & security
    check(
        "LifeInsights.tsx and UnifiedFindingCard.tsx use >=44px mobile touch targets, togglePillCls, and no-scrollbar rails",
        "min-h-[44px]" in life_page
        and "min-h-[44px]" in unified
        and "togglePillCls" in life_page
        and "overflow-x-auto no-scrollbar" in life_page,
    )
    check(
        "CorrelationsCard.tsx uses >=44px mobile touch targets and single-row horizontal filter rail",
        "min-h-[44px]" in card
        and "flex-nowrap overflow-x-auto no-scrollbar" in card
        and "togglePillCls" in card,
    )
    combined = life_page + unified + card + hook + lib
    check(
        "Zero dangerouslySetInnerHTML across unified Findings & Correlations modules",
        "dangerouslySetInnerHTML" not in combined,
    )
    check(
        "All finding links gated through isSafeInternalLink",
        ".filter((l) => isSafeInternalLink(l.path))" in unified
        and "isSafeInternalLink(ref.path)" in unified
        and ".filter((l) => isSafeInternalLink(l.path))" in card,
    )
    # Guard against accidental UK spelling in UI copy
    check(
        "US English spelling in Findings & Correlations UI copy",
        not re.search(
            r"\b(analysed|colour|haemoglobin|optimise|normalise)\b",
            life_page + unified + card,
            re.I,
        ),
    )


def test_runtime_helpers() -> None:
    print("\ntest_runtime_helpers")
    if not ESBUILD.exists():
        check("esbuild available", False, f"missing {ESBUILD}")
        return

    lib_path = json.dumps(str(SRC / "lib" / "correlations.ts"))
    script = f"""
import {{
  splitParagraphs,
  getFindingParagraphs,
  getTechnicalLabel,
  shouldShowStatusBadge,
  rangeStatusTextClass,
  isSafeInternalLink,
  matchesCorrelationQuery,
  clipTrendLine,
}} from {lib_path};

function assert(cond, msg) {{
  if (!cond) throw new Error(msg);
}}

// splitParagraphs & getFindingParagraphs
assert(JSON.stringify(splitParagraphs("One\\n\\nTwo\\nThree")) === JSON.stringify(["One", "Two", "Three"]), "splitParagraphs");
assert(splitParagraphs("").length === 0 && splitParagraphs(null).length === 0, "empty splitParagraphs");
assert(
  JSON.stringify(getFindingParagraphs({{ detail: "P1\\n\\nP2", summary: "Short" }})) === JSON.stringify(["P1", "P2"]),
  "prefers detail when present",
);
assert(
  JSON.stringify(getFindingParagraphs({{ detail: null, summary: "Fallback summary" }})) === JSON.stringify(["Fallback summary"]),
  "falls back to summary when detail is null",
);
assert(
  JSON.stringify(getFindingParagraphs({{ detail: "   ", summary: "Fallback summary" }})) === JSON.stringify(["Fallback summary"]),
  "falls back to summary when detail is whitespace",
);

// getTechnicalLabel
assert(
  getTechnicalLabel({{ technical_label: "*80+*28/*80+*28 · Poor Metabolizer", headline: "UGT1A1", gene_context: undefined }}) === "*80+*28/*80+*28 · Poor Metabolizer",
  "explicit technical_label",
);
assert(
  getTechnicalLabel({{ technical_label: undefined, headline: "UGT1A1 explains bilirubin", gene_context: {{ gene: "UGT1A1", call: "*28/*28", reconcile_status: "explains_lab" }} }}) === "UGT1A1 *28/*28",
  "backward-compatible gene_context fallback when absent from headline",
);
assert(
  getTechnicalLabel({{ technical_label: undefined, headline: "UGT1A1 (*28/*28) explains bilirubin", gene_context: {{ gene: "UGT1A1", call: "*28/*28", reconcile_status: "explains_lab" }} }}) === null,
  "does not duplicate gene_context call already in headline",
);

// shouldShowStatusBadge deduplication
assert(shouldShowStatusBadge("New", "New · Nov 18") === false, "dedupes New in freshness_label");
assert(shouldShowStatusBadge("Reversed", "Direction reversed") === false, "dedupes Reversed in freshness_label");
assert(shouldShowStatusBadge("New", "Updated Nov 18") === true, "keeps New when freshness_label is a date");
assert(shouldShowStatusBadge(null, "Updated Nov 18") === false, "null badge stays false");

// rangeStatusTextClass
assert(rangeStatusTextClass("in_range", "neutral").includes("green"), "in_range is green");
assert(rangeStatusTextClass("high", "bad").includes("red"), "high + bad tone is red");
assert(rangeStatusTextClass("high", "neutral").includes("neutral"), "high + neutral tone (e.g. benign Gilbert's) stays neutral");

// isSafeInternalLink
assert(isSafeInternalLink("/blood") === true, "internal path allowed");
assert(isSafeInternalLink("//evil.example") === false, "protocol-relative blocked");
assert(isSafeInternalLink("javascript:alert(1)") === false, "javascript URL blocked");
assert(isSafeInternalLink("https://evil.example") === false, "external URL blocked");

// matchesCorrelationQuery covers detail, technical_label, range_label, freshness_label, merged_products
const sample = {{
  headline: "Omega-3 and triglycerides",
  summary: "Short summary",
  detail: "Detailed explanation mentioning glutathione cycle",
  technical_label: "*80+*28/*80+*28 · Poor Metabolizer",
  range_label: "Within normal range (ref < 60 U/L)",
  freshness_label: "Lab May 15",
  merged_products: ["Super EPA Pro", "Super EPA"],
  exposure: "Omega-3",
  outcome: "Triglycerides",
}};
assert(matchesCorrelationQuery(sample, "glutathione") === true, "matches detail");
assert(matchesCorrelationQuery(sample, "poor metabolizer") === true, "matches technical_label");
assert(matchesCorrelationQuery(sample, "super epa pro") === true, "matches merged_products");
assert(matchesCorrelationQuery(sample, "normal range") === true, "matches range_label");
assert(matchesCorrelationQuery(sample, "may 15") === true, "matches freshness_label");
assert(matchesCorrelationQuery(sample, "nonexistent") === false, "rejects unmatched query");

// clipTrendLine preserves exact slope within plot bounds
const seg = clipTrendLine(-2, 120, 0, 100, 0, 100);
assert(seg !== null, "clipTrendLine returns segment");
assert(Math.abs(seg.x1 - 10) < 1e-6 && Math.abs(seg.y1 - 100) < 1e-6, "clipped top edge");
assert(Math.abs(seg.x2 - 60) < 1e-6 && Math.abs(seg.y2 - 0) < 1e-6, "clipped bottom edge");

console.log("ok");
"""
    with tempfile.TemporaryDirectory() as tmp:
        entry = pathlib.Path(tmp) / "entry.ts"
        out = pathlib.Path(tmp) / "entry.cjs"
        entry.write_text(script, encoding="utf-8")
        subprocess.run(
            [
                str(ESBUILD),
                str(entry),
                "--bundle",
                "--format=cjs",
                "--platform=node",
                "--log-level=error",
                f"--outfile={out}",
            ],
            check=True,
            cwd=ROOT,
        )
        res = subprocess.run(["node", str(out)], capture_output=True, text=True)
    check(
        "pure correlations TS helpers pass all runtime assertions",
        res.returncode == 0 and res.stdout.strip() == "ok",
        (res.stderr or res.stdout).strip(),
    )


def _run() -> None:
    test_source_structure()
    test_runtime_helpers()
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        sys.exit(1)
    print("all passed")


if __name__ == "__main__":
    _run()
