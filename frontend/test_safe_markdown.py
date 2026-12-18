"""Markdown we render isn't all written by the reader: assistant replies quote
crowd-sourced food names and lab PDFs, and part of the wiki is AI-written. A
markdown image is fetched with no click and the CSP allows any https image
host, so an image URL can carry data out; a javascript: link runs code.

Two checks: every ReactMarkdown in frontend/src uses safeUrlTransform, and
the URL rules in lib/safeMarkdown.ts hold against the bypasses we know of
(run in node through the esbuild that vite already ships)."""
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

FRONTEND = Path(__file__).resolve().parent
SRC = FRONTEND / "src"

URL_CASES = [
    ("/\\evil.com/?d=1", ""), ("//evil.com/x", ""), ("\\\\evil.com", ""),
    ("javascript:alert(1)", ""), ("JaVaScRiPt:alert(1)", ""), (" javascript:x", ""),
    ("data:image/png;base64,AA", ""), ("vbscript:x", ""),
    ("https://evil.com/x", "https://evil.com/x"), ("wiki-typed:book%3AX", "wiki-typed:book%3AX"),
    ("/wiki/Foo", "/wiki/Foo"), ("#h", "#h"), ("mailto:a@b.c", "mailto:a@b.c"),
]
IMG_CASES = [
    ("/wiki-images/a.png", "/wiki-images/a.png"),
    ("https://example.com/wiki-images/a.png", "/wiki-images/a.png"),
    ("/\\evil.com/wiki-images/a.png", None), ("//evil.com/wiki-images/x", None),
    ("https://evil.com/wiki-images/a.png", None), ("/wiki-images/../api/x", None), ("/api/me", None),
]

# HUD-466: a bad escape must not throw during render.
TYPED_CASES = [
    ("wiki-typed:book%3AX", "book:X"), ("wiki-typed:%ZZ", None),
    ("wiki-typed:%E0%A4%A", None), ("wiki-typed:", ""),
]


def test_every_markdown_renderer_uses_the_filter():
    offenders = []
    for path in SRC.rglob("*.tsx"):
        text = path.read_text()
        for m in re.finditer(r"<ReactMarkdown\b", text):
            props = text[m.end():m.end() + 400]
            if "urlTransform={safeUrlTransform}" not in props:
                offenders.append(f"{path.relative_to(FRONTEND)}:{text[:m.start()].count(chr(10)) + 1}")
        if "urlTransform={(url) => url}" in text:
            offenders.append(f"{path.relative_to(FRONTEND)}: identity urlTransform")
    assert not offenders, f"markdown rendered without safeUrlTransform: {offenders}"


def test_wiki_image_never_loads_a_remote_src():
    text = (SRC / "components/wiki/WikiImage.tsx").read_text()
    assert "<img" not in text, "WikiImage renders a plain <img>; remote images must show alt text"


def test_url_rules():
    esbuild = FRONTEND / "node_modules/.bin/esbuild"
    assert esbuild.exists(), "esbuild missing: run npm ci in frontend"
    with tempfile.TemporaryDirectory() as d:
        mod = Path(d) / "sm.mjs"
        subprocess.run([str(esbuild), str(SRC / "lib/safeMarkdown.ts"), "--format=esm",
                        "--log-level=error", f"--outfile={mod}"], check=True)
        script = (
            "globalThis.window={location:{origin:'https://example.com'}};"
            f"const m=await import({json.dumps(mod.as_uri())});"
            f"const u={json.dumps(URL_CASES)}, i={json.dumps(IMG_CASES)}, t={json.dumps(TYPED_CASES)};"
            "const bad=[];"
            "for(const [x,e] of u){const g=m.safeUrlTransform(x); if(g!==e) bad.push(['url',x,g,e])}"
            "for(const [x,e] of i){const g=m.ownImagePath(x); if(g!==e) bad.push(['img',x,g,e])}"
            "for(const [x,e] of t){const g=m.wikiTypedTarget(x); if(g!==e) bad.push(['typed',x,g,e])}"
            "console.log(JSON.stringify(bad))"
        )
        out = subprocess.run(["node", "--input-type=module", "-e", script],
                             capture_output=True, text=True, check=True).stdout
    bad = json.loads(out.strip().splitlines()[-1])
    assert not bad, f"URL rule failures: {bad}"


def typed_link_problems(source):
    """What's wrong with each `wiki-typed:` branch of a link renderer."""
    problems = []
    for m in re.finditer(r"startsWith\('wiki-typed:'\)", source):
        end = source.find("startsWith('/wiki/')", m.end())
        branch = source[m.end():end if end != -1 else m.end() + 600]
        if "decodeURIComponent" in branch:
            problems.append("decodes the target itself")
        if not re.search(r"wikiTypedTarget\(\s*href\s*\)(?!\s*!)", branch):
            problems.append("does not use wikiTypedTarget(href), or asserts it non-null")
        if not re.search(r"raw === null", branch) or "<span>{children}</span>" not in branch:
            problems.append("does not show the link text when the target is malformed")
    return problems


def test_no_renderer_decodes_a_typed_link_unguarded():
    good = "if (href?.startsWith('wiki-typed:')) { const raw = wikiTypedTarget(href)\n" \
           "return raw === null ? <span>{children}</span> : <WikiLink raw={raw} /> }\nhref?.startsWith('/wiki/')"
    assert not typed_link_problems(good), typed_link_problems(good)
    for bad in (
        "if (href?.startsWith('wiki-typed:')) { const h = href; return <WikiLink raw={decodeURIComponent(h.slice(11))} /> }",
        good.replace("wikiTypedTarget(href)", "wikiTypedTarget(href)!"),
        good.replace("<span>{children}</span>", "null"),
    ):
        assert typed_link_problems(bad), f"scan misses: {bad}"

    scanned, offenders = 0, []
    for path in SRC.rglob("*.tsx"):
        source = path.read_text()
        if "startsWith('wiki-typed:')" in source:
            scanned += 1
            offenders += [f"{path.relative_to(FRONTEND)}: {p}" for p in typed_link_problems(source)]
    assert scanned >= 2, f"expected the outliner and the wiki page, saw {scanned} file(s)"
    assert not offenders, f"a bad escape would take the page down: {offenders}"


def _run():
    tests = [test_every_markdown_renderer_uses_the_filter, test_wiki_image_never_loads_a_remote_src, test_url_rules,
             test_no_renderer_decodes_a_typed_link_unguarded]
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
