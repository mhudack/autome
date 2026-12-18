"""HUD-562: a bare YouTube or Google Docs/Sheets/Slides link in the wiki shows
the video or document. Runs lib/embeds.ts in node through the esbuild vite
ships, plus markdown-it (what tiptap-markdown parses with) to check that a
stored bare URL comes back as a link whose text is the URL, which is what
the editor's embed node matches on."""
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

FRONTEND = Path(__file__).resolve().parent
ROOT = FRONTEND.parent


def run_js(body: str):
    esbuild = FRONTEND / "node_modules/.bin/esbuild"
    assert esbuild.exists(), "esbuild missing: run npm ci in frontend"
    with tempfile.TemporaryDirectory() as d:
        mod = Path(d) / "m.mjs"
        # stdin resolves from cwd, so markdown-it comes from frontend/node_modules.
        entry = (f"export * from {json.dumps(str(FRONTEND / 'src/lib/embeds.ts'))}\n"
                 "export { default as MarkdownIt } from 'markdown-it'\n")
        subprocess.run([str(esbuild), "--bundle", "--format=esm", "--platform=node", "--loader=ts",
                        "--log-level=error", f"--outfile={mod}"], input=entry, text=True,
                       check=True, cwd=FRONTEND)
        runner = Path(d) / "run.mjs"
        runner.write_text(f"import * as m from {json.dumps(str(mod))};\n{body}")
        out = subprocess.run(["node", str(runner)], check=True, capture_output=True, text=True).stdout
    return json.loads(out)


def embed_urls(urls):
    return run_js(f"console.log(JSON.stringify({json.dumps(urls)}.map(u => m.parseEmbed(u)?.embedUrl ?? null)))")


DOC = "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-"


def test_youtube_forms():
    r = embed_urls([
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "https://youtu.be/dQw4w9WgXcQ?t=1m30s",
        "https://m.youtube.com/watch?v=dQw4w9WgXcQ&t=42",
        "https://www.youtube.com/shorts/dQw4w9WgXcQ",
        "https://youtube.com/live/dQw4w9WgXcQ",
        "https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ",
    ])
    nc = "https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ"
    assert r == [nc, nc + "?start=90", nc + "?start=42", nc, nc, nc], r


def test_google_forms():
    r = embed_urls([
        f"https://docs.google.com/document/d/{DOC}/edit",
        f"https://docs.google.com/document/u/1/d/{DOC}/edit?tab=t.0#heading=h.abc123",
        f"https://docs.google.com/spreadsheets/d/{DOC}/edit#gid=42",
        f"https://docs.google.com/presentation/d/{DOC}/edit?start=true&loop=true#slide=id.p3",
    ])
    assert r[0] == f"https://docs.google.com/document/d/{DOC}/preview", r
    assert r[1] == f"https://docs.google.com/document/d/{DOC}/preview?tab=t.0#heading=h.abc123", r
    assert r[2] == f"https://docs.google.com/spreadsheets/d/{DOC}/preview#gid=42", r
    assert r[3] == f"https://docs.google.com/presentation/d/{DOC}/embed#slide=id.p3", r


def test_everything_else_stays_a_link():
    r = embed_urls([
        "http://www.youtube.com/watch?v=dQw4w9WgXcQ",            # not https
        "https://www.youtube.com/watch?v=short",                  # bad id
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ\"><x",       # id doesn't match
        "https://youtube.com.evil.com/watch?v=dQw4w9WgXcQ",
        "https://evil.com/youtu.be/dQw4w9WgXcQ",
        "https://user:pw@www.youtube.com/watch?v=dQw4w9WgXcQ",
        "https://www.youtube.com:8443/watch?v=dQw4w9WgXcQ",
        "https://vimeo.com/123456789",
        f"https://docs.google.com/forms/d/{DOC}/viewform",
        f"https://docs.google.com/document/d/{DOC}/export?format=pdf",
        "https://docs.google.com/document/d/short/edit",
        f"https://drive.google.com/file/d/{DOC}/view",
        "javascript:alert(1)",
        "",
    ])
    assert r == [None] * len(r), r


def test_tab_and_hash_are_sanitized():
    r = embed_urls([
        f"https://docs.google.com/document/d/{DOC}/edit?tab=a%22onload%3D#heading=h.x\"><script>",
    ])
    assert r == [f"https://docs.google.com/document/d/{DOC}/preview"], r


def test_every_embed_lands_on_a_framed_host():
    """The CSP's frame-src and the hosts the parser builds on must agree,
    or an embed ships blank (or the CSP lets in more than it needs)."""
    caddy = (ROOT / "Caddyfile").read_text()
    csp = next(line for line in caddy.splitlines() if "?Content-Security-Policy" in line)
    m = re.search(r"frame-src ([^;\"]+)", csp)
    assert m, "Caddyfile CSP has no frame-src"
    allowed = set(m.group(1).split())
    # 'self' is the imaging report's inline PDF preview: naming frame-src
    # replaces default-src for frames, so dropping it breaks that preview.
    assert allowed == {"'self'", "https://www.youtube-nocookie.com", "https://docs.google.com"}, allowed
    src = (FRONTEND / "src/lib/embeds.ts").read_text()
    built = set(re.findall(r"embedUrl:[^`]*`(https://[^/`]+)", src)) | set(re.findall(r"`(https://[^/`$]+)/embed/", src))
    assert built and built <= allowed - {"'self'"}, built


def test_bare_link_text():
    r = run_js("""console.log(JSON.stringify([
      m.isBareLinkText('https://youtu.be/dQw4w9WgXcQ', 'https://youtu.be/dQw4w9WgXcQ'),
      m.isBareLinkText('https://www.youtube.com/watch?v=dQw4w9WgXcQ', 'youtube.com/watch?v=dQw4w9WgXcQ'),
      m.isBareLinkText('https://youtu.be/dQw4w9WgXcQ', 'the talk'),
      !!m.standaloneEmbed('  https://youtu.be/dQw4w9WgXcQ  '),
      !!m.standaloneEmbed('<https://youtu.be/dQw4w9WgXcQ>'),
      !!m.standaloneEmbed('see https://youtu.be/dQw4w9WgXcQ for details'),
      !!m.standaloneEmbed('[the talk](https://youtu.be/dQw4w9WgXcQ)'),
    ]))""")
    assert r == [True, True, False, True, True, False, False], r


def test_stored_bare_url_parses_back_as_a_bare_link():
    """The editor stores the bare URL; markdown-it's linkify has to hand it
    back as <a href=u>u</a> for the embed node to pick it up on reload."""
    urls = [
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=42",
        "https://youtu.be/dQw4w9WgXcQ",
        f"https://docs.google.com/document/d/{DOC}/edit?tab=t.0#heading=h.abc123",
        f"https://docs.google.com/spreadsheets/d/{DOC}/edit#gid=42",
    ]
    r = run_js(f"""
      const md = new m.MarkdownIt({{ html: false, linkify: true, breaks: false }})
      const out = {json.dumps(urls)}.map(u => {{
        const toks = md.parseInline('see ' + u + ' here', {{}})[0].children
        const open = toks.find(t => t.type === 'link_open')
        const text = toks[toks.indexOf(open) + 1].content
        const href = open.attrGet('href')
        return [href === u, m.isBareLinkText(href, text), !!m.parseEmbed(href)]
      }})
      console.log(JSON.stringify(out))""")
    assert r == [[True, True, True]] * len(urls), r


def test_stored_form_survives_text_typed_after_it():
    """The editor stores `<url>`. Text typed straight after an embed, or
    markdown in a pasted URL's query, must not change the address on reload."""
    cases = [
        ("https://youtu.be/dQw4w9WgXcQ", "more"),
        ("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=42", " and on"),
        ("https://youtu.be/dQw4w9WgXcQ?a=[[Page]]", ""),
        ("https://youtu.be/dQw4w9WgXcQ?a=![x](https://evil.example/p.png)", ""),
        (f"https://docs.google.com/document/d/{DOC}/edit?tab=t.0#heading=h.abc123", "x"),
    ]
    r = run_js(f"""
      const md = new m.MarkdownIt({{ html: false, linkify: true, breaks: false }})
      const out = {json.dumps(cases)}.map(([u, after]) => {{
        const toks = md.parseInline('<' + m.escapeEmbedUrl(u) + '>' + after, {{}})[0].children
        const open = toks.find(t => t.type === 'link_open')
        const href = open && open.attrGet('href')
        return [!!open, m.parseEmbed(href)?.embedUrl === m.parseEmbed(u)?.embedUrl,
                toks.filter(t => t.type === 'link_open' || t.type === 'image').length]
      }})
      console.log(JSON.stringify(out))""")
    assert r == [[True, True, 1]] * len(cases), r


def test_both_wiki_renderers_embed():
    editor = (FRONTEND / "src/components/wiki/WikiDocEditor.tsx").read_text()
    assert "[...DOC_EDITOR_EXTENSIONS, EmbedNode]" in editor and \
        "embeds ? DOC_EDITOR_EXTENSIONS_WITH_EMBEDS" in editor, "editor doesn't load the embed node"
    assert "state.write(`<${escapeEmbedUrl(node.attrs.src)}>`)" in editor, "embed must serialize as <url>"
    parse = editor[editor.index("parseHTML() {", editor.index("const EmbedNode")):]
    parse = parse[:parse.index("renderHTML")]
    assert "isBareLinkText" in parse and "aloneInLine" in parse, \
        "only a bare link alone on its line may embed; named or mid-sentence links stay links"
    paste = editor[editor.index("handlePaste("):]
    guard = paste[:paste.index("return true")]
    assert "marks().some((m) => m.type.spec.code)) return false" in guard and "content.size === 0" in guard and "addMark(" in guard, \
        "only a URL pasted on an empty paragraph embeds; over words it names them, in code it's text"
    ai = (FRONTEND / "src/components/wiki/AiNotes.tsx").read_text()
    assert "embeds={false}" in ai, "AI notes must not auto-load third-party frames"
    outliner = (FRONTEND / "src/components/wiki/Outliner.tsx").read_text()
    assert "<RenderedBlockContent content={draft} embeds />" in outliner, "outline blocks don't embed"
    rendered = outliner[outliner.index("export const RenderedBlockContent"):]
    assert "embeds = false" in rendered and "standaloneEmbed(content)" in rendered
    cells = (FRONTEND / "src/components/wiki/Collection.tsx").read_text()
    assert "<RenderedBlockContent content={value as string} />" in cells, \
        "collection cells must not embed: a frame swallows the click that edits the cell"


def test_frame_is_sandboxed_without_top_navigation():
    card = (FRONTEND / "src/components/wiki/WikiEmbed.tsx").read_text()
    sandbox = re.search(r'sandbox="([^"]+)"', card)
    assert sandbox, "embed iframe has no sandbox"
    assert "allow-top-navigation" not in sandbox.group(1)


def _run():
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("ok", name)
            except Exception as e:  # noqa: BLE001
                failed += 1
                print("FAIL", name, e)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
