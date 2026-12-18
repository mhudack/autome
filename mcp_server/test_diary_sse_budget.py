#!/usr/bin/env python3
"""Tests guarding MCP diary/wiki responses against oversized SSE payloads (HUD-481).

Verifies:
  1. Range `get_diary(days=30)` omits inline images by default (returns text JSON only).
  2. Single-date `get_diary(date=...)` includes inline images by default, respects
     `include_images=False`, and range calls respect `include_images=True`.
  3. `_collect_wiki_images` shrinks oversized images and enforces the total base64
     budget + count cap so a single page with many photos stays far below 16 MB.
  4. `backend.routers.mcp._format_sse` drops trailing image blocks (and truncates
     giant text as a last resort) so no SSE event can ever exceed `_SSE_MAX_BYTES`.
"""

from __future__ import annotations

import io
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import dna_server as D  # noqa: E402
from backend.mcp_tools.tools.journal import DiaryArgs, get_diary  # noqa: E402
from backend.routers import mcp as mcp_router  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool, detail="") -> None:
    print(f"  {'ok  ' if ok else 'FAIL'} {name}" + (f" ({detail})" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def _make_png(width: int, height: int) -> bytes:
    from PIL import Image

    # Noisy photographic pixels so PNG is large (~1+ MB) and JPEG shrinks it dramatically.
    img = Image.frombytes("RGB", (width, height), os.urandom(width * height * 3))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_diary_image_defaults_and_overrides() -> None:
    calls: list[tuple[str, dict]] = []

    class FakeDs:
        def get_diary_summary(self, **kw):
            calls.append(("summary", kw))
            return "summary"

        def get_diary_entries(self, **kw):
            calls.append(("entries", kw))
            return "entries"

    import backend.mcp_tools.tools.journal as J

    saved_ds = J.ds
    J.ds = lambda: FakeDs()
    try:
        get_diary(DiaryArgs(days=30))
        check("get_diary(days=30) defaults include_images=False",
              calls[-1] == ("entries", {"start_date": None, "end_date": None, "days": 30, "include_raw": False, "include_images": False}),
              calls[-1])

        get_diary(DiaryArgs(start_date="2026-10-01", end_date="2026-10-30"))
        check("get_diary(start_date, end_date) defaults include_images=False",
              calls[-1][0] == "entries" and calls[-1][1]["include_images"] is False,
              calls[-1])

        get_diary(DiaryArgs(days=7, include_images=True))
        check("get_diary(days=7, include_images=True) opts in to images",
              calls[-1][0] == "entries" and calls[-1][1]["include_images"] is True,
              calls[-1])

        get_diary(DiaryArgs(date="2026-11-19"))
        check("get_diary(date=...) defaults include_images=True",
              calls[-1] == ("summary", {"target_date": "2026-11-19", "include_raw": False, "include_images": True}),
              calls[-1])

        get_diary(DiaryArgs(date="2026-11-19", include_images=False))
        check("get_diary(date=..., include_images=False) opts out of images",
              calls[-1][0] == "summary" and calls[-1][1]["include_images"] is False,
              calls[-1])
    finally:
        J.ds = saved_ds


def test_collect_wiki_images_budget_and_shrink() -> None:
    saved_dir = D.WIKI_IMAGES_DIR
    saved_owns = D._owns_wiki_image
    saved_budget = D._WIKI_IMAGE_MAX_TOTAL_B64_BYTES
    saved_thresh = D._WIKI_IMAGE_SHRINK_THRESHOLD
    try:
        with tempfile.TemporaryDirectory() as tmp:
            img_dir = Path(tmp).resolve()
            D.WIKI_IMAGES_DIR = img_dir
            D._owns_wiki_image = lambda fname: True

            # Large noisy PNG (~1.9 MB) shrinks dramatically to JPEG when over threshold.
            big_png = _make_png(900, 700)
            D._WIKI_IMAGE_SHRINK_THRESHOLD = 100  # force shrink path
            (img_dir / "big.png").write_bytes(big_png)
            imgs = D._collect_wiki_images("![](/wiki-images/big.png)")
            check("large wiki PNG is shrunk to JPEG when over threshold",
                  len(imgs) == 1 and imgs[0]["mimeType"] == "image/jpeg",
                  [(i["mimeType"], len(i["data"])) for i in imgs])

            # Enforce total base64 budget across multiple images.
            D._WIKI_IMAGE_SHRINK_THRESHOLD = 10 * 1024 * 1024  # keep raw bytes for deterministic sizing
            D._WIKI_IMAGE_MAX_TOTAL_B64_BYTES = 1500
            refs = []
            for idx in range(5):
                fn = f"img{idx}.png"
                (img_dir / fn).write_bytes(b"\x89PNG\r\n\x1a\n" + (b"A" * 500))  # ~680 b64 bytes each
                refs.append(f"![](/wiki-images/{fn})")
            imgs = D._collect_wiki_images("\n".join(refs))
            total_b64 = sum(len(i["data"]) for i in imgs)
            check("total base64 image budget caps embedded images cleanly",
                  len(imgs) == 2 and total_b64 <= 1500,
                  f"count={len(imgs)}, total_b64={total_b64}")
    finally:
        D.WIKI_IMAGES_DIR = saved_dir
        D._owns_wiki_image = saved_owns
        D._WIKI_IMAGE_MAX_TOTAL_B64_BYTES = saved_budget
        D._WIKI_IMAGE_SHRINK_THRESHOLD = saved_thresh


def test_format_sse_sheds_images_and_truncates() -> None:
    saved_max = mcp_router._SSE_MAX_BYTES
    try:
        mcp_router._SSE_MAX_BYTES = 4000
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {
                "content": [
                    {"type": "text", "text": '{"date": "2026-11-19"}'},
                    {"type": "image", "data": "A" * 1800, "mimeType": "image/jpeg"},
                    {"type": "image", "data": "B" * 3000, "mimeType": "image/jpeg"},
                ]
            },
        }
        sse = mcp_router._format_sse(payload)
        check("_format_sse drops trailing images to stay under ceiling",
              len(sse.encode("utf-8")) <= 4000,
              len(sse.encode("utf-8")))
        parsed = json.loads(sse.split("data: ", 1)[1])
        blocks = parsed["result"]["content"]
        check("kept first image, dropped second, and noted omission in text",
              len(blocks) == 2
              and blocks[1]["type"] == "image"
              and "1 inline image(s) omitted" in blocks[0]["text"],
              blocks)

        # Even huge text-only payloads never breach _SSE_MAX_BYTES.
        mcp_router._SSE_MAX_BYTES = 6000
        giant_text = {
            "jsonrpc": "2.0",
            "id": 2,
            "result": {"content": [{"type": "text", "text": "x" * 20000}]},
        }
        sse2 = mcp_router._format_sse(giant_text)
        check("_format_sse truncates giant text payloads below ceiling",
              len(sse2.encode("utf-8")) <= 6000 and "truncated: response exceeded MCP SSE size limit" in sse2,
              len(sse2.encode("utf-8")))
    finally:
        mcp_router._SSE_MAX_BYTES = saved_max


def _run() -> int:
    test_diary_image_defaults_and_overrides()
    test_collect_wiki_images_budget_and_shrink()
    test_format_sse_sheds_images_and_truncates()
    if failures:
        print(f"\n{len(failures)} failed")
        return 1
    print("\nall passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
