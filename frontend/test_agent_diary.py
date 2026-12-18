"""Agent diaries on the operator's daily note (HUD-240).

Agents' diary entries are laid in among the user's bullets, read-only, and their
text is written by a model that reads things nobody here controls. Four
rules, each run for real in node through the esbuild that vite ships:

* interleave: entries go between TOP-LEVEL bullets by time, the user's order is
  never changed, and a bullet's children stay with it.
* read-only: an entry and an agent page render with nothing to edit, drag
  or save; raw HTML is shown as text and images are dropped.
* link allowlist: an agent's link is followed only to linear.app,
  github.com/example-org, example.com and in-app wiki paths.
* agent links: [[slug/Title]] opens /wiki/agent/slug/Title only when slug is
  a known agent, since a human title may contain '/'.
"""
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

FRONTEND = Path(__file__).resolve().parent
SRC = FRONTEND / "src"
ESBUILD = FRONTEND / "node_modules/.bin/esbuild"


def _bundle_and_run(entry_source: str, script: str) -> object:
    """Bundle `entry_source` (TSX, resolved from frontend/src) and run it in
    node, then evaluate `script` against it; returns the JSON it prints."""
    assert ESBUILD.exists(), "esbuild missing: run npm ci in frontend"
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "bundle.cjs"
        subprocess.run(
            [str(ESBUILD), "--bundle", "--platform=node", "--format=cjs", "--jsx=automatic",
             "--loader=tsx", "--log-level=error", "--sourcefile=entry.tsx",
             "--define:import.meta.env={}", f"--outfile={out}"],
            input=entry_source, text=True, cwd=SRC, check=True,
        )
        runner = (
            "globalThis.window={location:{origin:'https://example.com'}};"
            f"const m=require({json.dumps(str(out))});"
            + script
        )
        res = subprocess.run(["node", "-e", runner], capture_output=True, text=True,
                             env={"PATH": "/usr/bin:/bin:/usr/local/bin", "TZ": "America/New_York"})
        assert res.returncode == 0, res.stderr[-2000:]
    return json.loads(res.stdout.strip().splitlines()[-1])


def _rgb(h):
    return [int(h[i:i + 2], 16) for i in (1, 3, 5)]


def _contrast(a, b):
    def lum(h):
        r, g, bl = [(c / 255 / 12.92 if c / 255 <= 0.03928 else ((c / 255 + 0.055) / 1.055) ** 2.4) for c in _rgb(h)]
        return 0.2126 * r + 0.7152 * g + 0.0722 * bl
    hi, lo = sorted([lum(a), lum(b)], reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _hue_gap(a, b):
    """Degrees apart on the color wheel (clay 15 vs amber 41 vs pink 332)."""
    import colorsys
    ha, hb = (colorsys.rgb_to_hsv(*[c / 255 for c in _rgb(x)])[0] * 360 for x in (a, b))
    d = abs(ha - hb)
    return min(d, 360 - d)


LIB_ENTRY = "export * from './lib/agentDiary'\n"


def test_interleave_ordering():
    roots = [
        {"id": 1, "created_at": "2026-10-14T08:00:00+01:00", "children": [{"id": 11}]},
        # Moved above a later one by hand: the user's order holds.
        {"id": 3, "created_at": "2026-10-14T12:00:00+01:00", "children": []},
        {"id": 2, "created_at": "2026-10-14T10:00:00+01:00", "children": [{"id": 21}, {"id": 22}]},
        {"id": 4, "created_at": None, "children": []},
        {"id": 5, "created_at": "2026-10-14T18:00:00+01:00", "children": []},
    ]
    entries = [
        {"id": "late", "agent_slug": "daniel", "created_at": "2026-10-14T20:00:00+01:00", "content": "x"},
        {"id": "first", "agent_slug": "daniel", "created_at": "2026-10-14T07:00:00+01:00", "content": "x"},
        # Same instant as block 1, written in UTC: the block goes first.
        {"id": "tie", "agent_slug": "geneticist", "created_at": "2026-10-14T07:00:00Z", "content": "x"},
        {"id": "mid", "agent_slug": "geneticist", "created_at": "2026-10-14T09:30:00+01:00", "content": "x"},
        {"id": "eve", "agent_slug": "daniel", "created_at": "2026-10-14T17:00:00+01:00", "content": "x"},
        {"id": "notime", "agent_slug": "daniel", "created_at": None, "content": "x"},
    ]
    got = _bundle_and_run(LIB_ENTRY, (
        f"const r=m.interleave({json.dumps(roots)},{json.dumps(entries)});"
        "console.log(JSON.stringify(r.map(x=>x.kind==='block'?'b'+x.block.id+':'+x.block.children.length:'a:'+x.entry.id)))"
    ))
    # 07:00 before block 1 (08:00). The 07:00Z tie is 08:00 BST, so block 1
    # goes first. 09:30 lands before block 3 (12:00) even though block 2
    # (10:00) comes later in the user's order. Block 4 has no time and takes
    # nothing. 17:00 before 18:00; 20:00 and the untimed entry at the end.
    want = ["a:first", "b1:1", "a:tie", "a:mid", "b3:0", "b2:2", "b4:0", "a:eve", "b5:0", "a:late", "a:notime"]
    assert got == want, f"interleave order {got} != {want}"

    empty = _bundle_and_run(LIB_ENTRY, (
        f"console.log(JSON.stringify([m.interleave([],{json.dumps(entries[:2])}).length,"
        f"m.interleave({json.dumps(roots)},[]).length]))"
    ))
    assert empty == [2, 5], f"interleave with nothing on one side: {empty}"


def test_outliner_interleaves_top_level_only():
    src = (SRC / "components/wiki/Outliner.tsx").read_text()
    assert "interleave(tree," in src, "Outliner must interleave the top-level tree, not the flat list"
    assert "flatten(tree)" in src and "interleave(flat" not in src, \
        "agent entries must not enter the flat list that keyboard navigation and saving walk"
    # Children render inside their BlockRow, never from the interleaved list.
    assert "node.children.map(c => (" in src


LINK_CASES = [
    ("https://linear.app/example/issue/HUD-240", True),
    ("https://LINEAR.app/x", True),
    ("https://github.com/example-org/FullDNA/pull/172", True),
    ("https://github.com/example-org", True),
    ("https://example.com/wiki/2026-10-14", True),
    ("/wiki/agent/daniel/2026-10-14", True),
    ("/wiki/Foo", True),
    ("https://github.com/", False),
    ("https://linear.app.evil.com/x", False),
    ("https://evil.com/linear.app", False),
    ("https://evil.com/?u=https://linear.app", False),
    ("http://linear.app/x", False),
    ("https://linear.app:8443/x", False),
    ("https://user:pw@github.com/example-org", False),
    ("https://example.com.evil.com/", False),
    ("//evil.com/wiki/x", False),
    ("/\\evil.com/wiki/x", False),
    ("/wiki/../api/me", False),
    ("/api/me", False),
    ("javascript:alert(1)", False),
    ("data:text/html,x", False),
    ("mailto:a@b.c", False),
    ("wiki-typed:gene%3AAPOE", False),
    ("", False),
]


def test_link_allowlist():
    got = _bundle_and_run(LIB_ENTRY, (
        f"const c={json.dumps(LINK_CASES)};"
        "console.log(JSON.stringify(c.filter(([h,w])=>m.isAllowedAgentHref(h)!==w)))"
    ))
    assert got == [], f"allowlist wrong for: {got}"


RENDER_ENTRY = """
import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import { AgentEntryRow } from './components/wiki/AgentDiary'
const nasty = 'Shipped <b>bold</b><script>alert(1)</script> ![x](https://evil.com/p.png) '
  + '[ok](https://linear.app/example/issue/HUD-240) [bad](https://evil.com/steal) '
  + '[[Plan]] https://evil.com/bare'
export function render(treatment) {
  return renderToStaticMarkup(
    <MemoryRouter>
      <AgentEntryRow
        entry={{ id: 1, agent_slug: 'claude', created_at: '2026-10-14T09:41:00-04:00', content: nasty, ai_note: true }}
        agent={{ slug: 'claude', display_name: 'Claude' }}
        treatment={treatment}
        timed
      />
    </MemoryRouter>,
  )
}
"""


def test_read_only_rendering():
    got = _bundle_and_run(RENDER_ENTRY, (
        "console.log(JSON.stringify(['rule','band','glyph'].map(t=>m.render(t))))"
    ))
    for html in got:
        for tag in ("<textarea", "<input", "contenteditable", "draggable=\"true\"", "<img", "<script", "<b>"):
            assert tag not in html, f"AI note content rendered {tag!r}: {html[:400]}"
        assert "&lt;script&gt;" in html and "&lt;b&gt;" in html, "raw HTML must show as escaped text"
        hrefs = [h.split('"')[1] for h in html.split('href=')[1:]]
        assert all("evil.com" not in h for h in hrefs), f"followed a link off the allowlist: {hrefs}"
        assert "https://linear.app/example/issue/HUD-240" in hrefs, hrefs
        assert "/wiki/Plan" in hrefs, hrefs
        assert ">bad<" in html, "a disallowed link keeps its text"
        assert "Claude" in html, "the entry names Claude"
        assert "9:41 AM" in html, "time is en-US in the reader's zone"
        assert "data-agent-entry=\"claude\"" in html
    src = (SRC / "components/wiki/AgentDiary.tsx").read_text()
    for w in ("usePatchBlock", "useCreateBlock", "useDeleteBlock", "useUpsertWikiPage", "<textarea", "onDrag"):
        assert w not in src, f"AgentDiary.tsx uses {w}; rendered row must not pull editor writes"


def test_time_column_desktop_only():
    src = (SRC / "components/wiki/AgentDiary.tsx").read_text()
    assert "hidden sm:block w-16 shrink-0" in src, "the time column must be hidden on a phone and fixed-width on desktop"
    out = (SRC / "components/wiki/Outliner.tsx").read_text()
    # Outside the editing switch, so the row doesn't shift as it opens.
    assert out.index("<BlockTime iso={node.created_at} />") < out.index("{editing ? ("), \
        "BlockTime must render before (outside) the edit/read switch"


def test_times_only_on_daily_notes():
    """HUD-261: times show on daily notes only, and replace the bullet on desktop."""
    out = (SRC / "components/wiki/Outliner.tsx").read_text()
    diary = (SRC / "components/wiki/AgentDiary.tsx").read_text()
    wiki = (SRC / "pages/Wiki.tsx").read_text()
    assert "showTimes && <BlockTime iso={node.created_at} />" in out, "the outliner's time column is gated"
    assert "showTimes = false" in out, "times are off unless asked for"
    assert "showTimes={!!page.is_daily}" in wiki, "only a daily note turns times on"
    assert "<BlockBullet timed={showTimes} />" in out, "Outliner uses the shared bullet"
    bullet = diary[diary.index("export function BlockBullet"):]
    bullet = bullet[: bullet.index("\n}\n")]
    assert "timed ? ' sm:hidden' : ''" in bullet, "the dot hides on desktop beside a time, and stays on a phone"
    assert "rounded-full bg-neutral-400" not in out, "Outliner must not draw its own dot beside BlockBullet"
    # AI note entries follow the same gate, and line up with the user's dotless rows.
    assert "{timed && <BlockTime iso={entry.created_at} />}" in diary, "an AI note's time is gated"
    assert "timed={showTimes}" in out, "the outliner passes its gate to AI notes"
    assert "timed={!!page.is_daily}" in wiki, "a markdown daily note's entries are timed"
    assert "timed ? 'flex sm:hidden' : 'flex'" in diary, "the glyph's ◆ goes beside a time on desktop"
    assert "timed ? 'sm:-ml-1.5 sm:pl-1' : ''" in diary, "the rule moves into the gap beside a time on desktop"


def test_toggle_is_per_device_and_operator_only():
    wiki = (SRC / "pages/Wiki.tsx").read_text()
    assert "readLocal(DIARY_ON_KEY) === '1'" in wiki, "toggle defaults off and reads this device's setting"
    assert "{mikeOnly && (\n              <label" in wiki, "the toggle shows only for the operator, on every page"
    lib = (SRC / "lib/agentDiary.ts").read_text()
    for fn in ("readLocal", "writeLocal"):
        body = lib[lib.index(f"export function {fn}"):]
        body = body[: body.index("\n}\n")]
        assert "try {" in body and "catch" in body, f"{fn} must wrap storage in try/catch"


def test_claude_notes_interleave_and_stay_editable():
    entries = [
        {"id": 1, "agent_slug": "daniel", "created_at": "2026-10-14T09:00:00+01:00", "content": "a"},
        {"id": 7, "agent_slug": "claude", "created_at": "2026-10-14T11:00:00+01:00", "content": "n", "ai_note": True},
    ]
    roots = [{"id": 1, "created_at": "2026-10-14T08:00:00+01:00"}, {"id": 2, "created_at": "2026-10-14T12:00:00+01:00"}]
    got = _bundle_and_run(LIB_ENTRY, (
        f"const r=m.interleave({json.dumps(roots)},{json.dumps(entries)});"
        "console.log(JSON.stringify([r.map(x=>x.kind==='block'?'b'+x.block.id:'e'+x.entry.id),"
        "m.CLAUDE_HUE, m.agentHueIndex('claude',5)>=0]))"))
    assert got[0] == ["b1", "e1", "e7", "b2"], f"Claude's note sits among the bullets by time: {got[0]}"
    palette = (SRC / "components/charts/colors.ts").read_text()
    pal = re.search(r"PALETTE = \[([^\]]*)\]", palette).group(1)
    pal = re.findall(r"#[0-9a-fA-F]{6}", pal)
    assert len(pal) >= 5 and got[1].lower() not in [c.lower() for c in pal], "Claude's color must differ from every agent's"
    text = re.search(r"CLAUDE_TEXT_LIGHT = '(#[0-9a-fA-F]{6})'", (SRC / "lib/agentDiary.ts").read_text()).group(1)
    assert _contrast(text, "#ffffff") >= 4.5, "Claude's label must be readable on white"
    assert _contrast(got[1], "#000000") >= 4.5, "and on black"
    for c in pal:
        assert _hue_gap(got[1], c) >= 20 and _hue_gap(text, c) >= 20, f"clay's hue too close to {c}"
    ai = (SRC / "components/wiki/AiNotes.tsx").read_text()
    assert "useEditAiNote" in ai and "useDeleteAiNote" in ai, "a note is editable and deletable"
    diary = (SRC / "components/wiki/AgentDiary.tsx").read_text()
    assert "actions" in diary
    wiki = (SRC / "pages/Wiki.tsx").read_text()
    assert "{aiView === 'section' && <AiNotesSection page={page} />}" in wiki, "the blob section renders from the one visibility rule"


def test_interleave_edge_cases():
    note = lambda i, t: {"id": i, "agent_slug": "claude", "created_at": t, "content": "n", "ai_note": True}
    roots = [{"id": 1, "created_at": "2026-10-14T09:00:00Z"}, {"id": 2, "created_at": "2026-10-14T12:00:00Z"}]
    entries = [
        note(10, "2026-10-14T09:00:00Z"),   # equal to a bullet: the bullet goes first
        note(11, None),                      # no time: last
        note(12, "2026-10-14T08:00:00Z"),   # before the first bullet
    ]
    got = _bundle_and_run(LIB_ENTRY, (
        f"const r=m.interleave({json.dumps(roots)},{json.dumps(entries)});"
        "console.log(JSON.stringify(r.map(x=>x.kind==='block'?'b'+x.block.id:'e'+x.entry.id)))"))
    assert got == ["e12", "b1", "e10", "b2", "e11"], got
    # Instants, not strings: 09:00-05:00 is after 10:00Z? No, it is 14:00Z.
    es = [{"id": 1, "created_at": "2026-10-14T09:00:00-05:00"}, {"id": 2, "created_at": "2026-10-14T10:00:00Z"}, {"id": 3, "created_at": None}]
    got = _bundle_and_run(LIB_ENTRY, f"console.log(JSON.stringify(m.sortByTime({json.dumps(es)}).map(e=>e.id)))")
    assert got == [2, 1, 3], f"sorted by instant, no time last: {got}"


def test_ai_notes_visibility_rule():
    cases = [
        # (mikeOnly, showAi, items, blob) -> view
        (False, False, [], "x", "section"),
        (False, True, [{"id": 1}], "x", "section"),
        (False, False, [], None, "none"),
        (False, False, [], "  ", "none"),
        (True, False, [{"id": 1}], "x", "none"),
        (True, True, [{"id": 1}], "x", "rows"),
        (True, True, [], "legacy", "section"),
        (True, True, None, "legacy", "section"),
        (True, True, [], "", "none"),
        (True, True, None, None, "none"),
    ]
    for enabled, show, items, blob, want in cases:
        arg = json.dumps({"mikeOnly": enabled, "showAi": show, "items": items, "blob": blob})
        got = _bundle_and_run(LIB_ENTRY, f"console.log(JSON.stringify(m.aiNotesView({arg})))")
        assert got == want, f"{arg}: {got} != {want}"


def test_claude_note_controls():
    ai = (SRC / "components/wiki/AiNotes.tsx").read_text()
    assert "window.confirm" not in ai, "THEME bans browser confirm(): ask inline"
    assert "onBlur" not in ai, "no save on blur: Cancel and Esc would save the stale draft"
    assert "min-h-[44px]" in ai and ">Save<" in ai and ">Cancel<" in ai and ">Keep<" in ai
    wiki = (SRC / "pages/Wiki.tsx").read_text()
    assert "localeCompare" not in wiki[wiki.index("sortByTime(dayEntries)") - 200:wiki.index("sortByTime(dayEntries)") + 200]


def _run():
    tests = [
        test_interleave_ordering, test_outliner_interleaves_top_level_only, test_link_allowlist,
        test_read_only_rendering, test_time_column_desktop_only, test_times_only_on_daily_notes,
        test_toggle_is_per_device_and_operator_only, test_claude_notes_interleave_and_stay_editable,
        test_interleave_edge_cases, test_ai_notes_visibility_rule, test_claude_note_controls,
    ]
    failed = 0
    for fn in tests:
        try:
            fn(); print(f"  ok   {fn.__name__}")
        except Exception as e:
            failed += 1; print(f"  FAIL {fn.__name__}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    _run()
