#!/usr/bin/env python3
"""Every user-supplied image is read by the tool-less extract call (HUD-69).

A photographed label, menu or note can carry instructions the way a PDF
can. ask_claude_with_image runs the person's Claude with their MCP tools,
and for an operator it reaches the operator's shell-capable session. Image reads
go through claude_extract.extract_with_images instead: no MCP token, no
tools, one turn, never the operator session. Blood tests moved in HUD-28;
food and progress photos here.
"""

import inspect
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.routers import food, progress_photos, supplements  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


def test_food_photos_are_read_tool_less():
    src = inspect.getsource(food.estimate_food)
    check("food: the photo goes to extract_with_images", "extract_with_images(" in src)
    check("food: never the tool-carrying image call", "ask_claude_with_image" not in src)
    check("food: the extract prompt names no reply tool",
          "reply` tool" not in food.ESTIMATE_PROMPT_EXTRACT
          and "reply tool" not in food.ESTIMATE_PROMPT_EXTRACT)
    # HUD-136: the text path is tool-less too, so neither prompt names a reply tool.
    check("food: the text prompt names no reply tool", "reply` tool" not in food.ESTIMATE_PROMPT_TEXT)
    check("food: both prompts carry the same rules",
          food.ESTIMATE_PROMPT_TEXT.startswith(food.ESTIMATE_PROMPT_EXTRACT))
    check("food: the JSON shape survived formatting",
          '"food_name": "concise name of the food"' in food.ESTIMATE_PROMPT_EXTRACT)


def test_progress_photos_are_read_tool_less():
    src = inspect.getsource(progress_photos._estimate_body_fat)
    check("progress: the photo goes to extract_with_images", "extract_with_images(" in src)
    check("progress: never the tool-carrying image call", "ask_claude_with_image" not in src)
    check("progress: no reply-tool hint", "reply tool" not in src and "system_hint" not in src)


def test_no_reply_text_in_the_food_log_line():
    src = inspect.getsource(food.estimate_food)
    check("food: a bad reply is logged by length, not content", "{result_text!r}" not in src)


def test_nothing_else_reads_images_through_the_channel():
    """A new image read should go through extract_with_images too; this fails
    until someone decides otherwise on purpose."""
    pat = re.compile(r"\bask_claude_with_image\(")
    callers = []
    for base in ("backend", "mcp_server", "scripts"):
        for dirpath, _, files in os.walk(os.path.join(ROOT, base)):
            for f in files:
                if not f.endswith(".py") or f.startswith("test_"):
                    continue
                path = os.path.join(dirpath, f)
                src = open(path, encoding="utf-8").read()
                for m in pat.finditer(src):
                    line = src[src.rfind("\n", 0, m.start()) + 1:m.start()]
                    if not line.lstrip().startswith(("def ", "async def ")):
                        callers.append(os.path.relpath(path, ROOT))
    check("no caller of ask_claude_with_image is left", not callers, callers)


def test_image_content_is_built_only_by_the_extract_call():
    """Building image content by hand and sending it to ct.run / run_sync
    would bypass extract mode as surely as ask_claude_with_image did."""
    allowed = {os.path.join("backend", "services", "claude_extract.py"),
               os.path.join("backend", "services", "claude_tenants.py"),
               # MCP tool results carry the person's own pasted wiki images
               # (owner-checked, _owns_wiki_image): their own content, the
               # same trust as their own text. Accepted in the HUD-69 review.
               os.path.join("mcp_server", "dna_server.py")}
    pat = re.compile(r"\bimage_block\(|[\"']type[\"']\s*:\s*[\"']image[\"']")
    hits = []
    for base in ("backend", "mcp_server", "scripts"):
        for dirpath, _, files in os.walk(os.path.join(ROOT, base)):
            for f in files:
                if not f.endswith(".py") or f.startswith("test_"):
                    continue
                rel = os.path.relpath(os.path.join(dirpath, f), ROOT)
                if rel in allowed:
                    continue
                if pat.search(open(os.path.join(dirpath, f), encoding="utf-8").read()):
                    hits.append(rel)
    check("image content is built only in claude_extract / claude_tenants", not hits, hits)


def test_supplement_label_scans_are_read_tool_less():
    src = inspect.getsource(supplements.scan_supplement_label)
    check("supplements: the label photo goes to extract_with_images", "extract_with_images(" in src)
    check("supplements: never the tool-carrying image call", "ask_claude_with_image" not in src)
    check("supplements: reply text is never logged", "{result_text" not in src)


def test_progress_fallback_stores_no_model_text():
    src = inspect.getsource(progress_photos._estimate_body_fat)
    check("progress: a failed parse stores a fixed string", "text[:1000]" not in src
          and "UNREAD_ESTIMATE" in src)


def _run():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            try:
                fn()
            except Exception as e:
                failures.append(name)
                print(f"  FAIL {name}: {type(e).__name__}: {e}")
    print()
    if failures:
        print(f"\033[31m{len(failures)} failed\033[0m: {', '.join(failures)}")
        return 1
    print("\033[32mall passed\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
