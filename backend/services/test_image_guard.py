#!/usr/bin/env python3
"""An uploaded photo's declared size is checked before it is decoded (HUD-492).

Every route that resizes a photo for the model goes through
`image_guard.open_bounded`: food estimates, progress photos and supplement
label scans. A label scan is also re-encoded so its EXIF stays here.
All images are made in the test; none is a real photo.
"""

from __future__ import annotations

import io
import os
import struct
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("JWT_SECRET_KEY", "test")

from PIL import Image  # noqa: E402

from backend.services import image_guard as G  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:300]}"))
    if not cond:
        failures.append(name)


def png_header_only(w: int, h: int, pad: int = 0) -> bytes:
    """A PNG that declares w x h and holds no pixels: what a decoder trusts
    before it allocates. `pad` bytes of text chunk make it as large a file
    as wanted."""
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xffffffff)
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + (chunk(b"tEXt", b"k\x00" + b"x" * pad) if pad else b"")
            + chunk(b"IDAT", zlib.compress(b"")) + chunk(b"IEND", b""))


def photo(size=(2400, 1800), fmt="JPEG", **save) -> bytes:
    buf = io.BytesIO()
    Image.effect_noise(size, 64).convert("RGB").save(buf, format=fmt, **save)
    return buf.getvalue()


def refused(fn, *args):
    """The refusal's words, None when nothing was refused, or the repr of
    anything else raised, so a regression fails its own check by name
    instead of aborting the test."""
    try:
        fn(*args)
    except G.ImageRefused as e:
        return str(e)
    except Exception as e:  # noqa: BLE001
        return repr(e)
    return None


def test_the_declared_size_is_checked_before_decoding():
    check("the limits", (G.MAX_PIXELS, G.MAX_SIDE) == (52_000_000, 16_384))
    for label, (w, h) in (("13,000 x 13,000 (169 megapixels, the HUD-491 probe)", (13000, 13000)),
                          ("just over 52 megapixels", (8000, 6501)),
                          ("one side past the limit", (20000, 10))):
        check(f"a PNG declaring {label} is refused", refused(G.open_bounded, png_header_only(w, h)) == "too many pixels",
              refused(G.open_bounded, png_header_only(w, h)))
    # Refused from the header: a decoder that had tried the pixels of a file
    # with none would have said "unreadable", not "too many pixels".
    check("a header-only PNG of an allowed size is unreadable, not too large",
          refused(G.open_bounded, png_header_only(100, 100)) == "unreadable image")
    img = G.open_bounded(photo((800, 600)))
    check("an ordinary photo opens, loaded", img.size == (800, 600) and img.getpixel((0, 0)) is not None)
    check("exactly 52 megapixels is allowed by the size check",
          refused(G.open_bounded, png_header_only(8000, 6500)) == "unreadable image")
    # Decided on purpose (HUD-492): a phone's full-resolution photo is not refused.
    for label, (w, h) in (("an iPhone's 48 megapixels (8064 x 6048)", (8064, 6048)),
                          ("an Android's 50 megapixels (8160 x 6120)", (8160, 6120)),
                          ("a 16,000 x 3,000 panorama", (16000, 3000))):
        check(f"{label} passes the size check",
              refused(G.open_bounded, png_header_only(w, h)) == "unreadable image",
              refused(G.open_bounded, png_header_only(w, h)))
    check("bytes that aren't an image are refused", refused(G.open_bounded, b"not an image at all") == "unreadable image")
    check("ImageRefused is a ValueError, for callers that catch that", issubclass(G.ImageRefused, ValueError))


def test_only_named_decoders_run():
    check("the defaults are what a phone or browser sends", set(G.FORMATS) == {"JPEG", "MPO", "PNG", "WEBP", "GIF"})
    check("HEIF is added only when its plugin is there",
          set(G.allowed_formats()) - set(G.FORMATS) <= {"HEIF"})
    bmp = io.BytesIO()
    Image.new("RGB", (10, 10)).save(bmp, format="BMP")
    check("a format outside the list is refused though Pillow could read it",
          refused(G.open_bounded, bmp.getvalue()) == "unreadable image")
    # EPS is the one that matters: Pillow hands it to Ghostscript.
    eps = b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 10 10\n%%EndComments\nshowpage\n%%EOF\n"
    check("an EPS file never reaches its decoder", refused(G.open_bounded, eps) == "unreadable image")
    check("a caller can narrow the list",
          refused(G.open_bounded, photo((50, 50), "PNG"), ["JPEG"]) == "unreadable image"
          and G.open_bounded(photo((50, 50), "PNG"), ["PNG"]).size == (50, 50))


def test_food_and_progress_photos_go_through_the_guard():
    from backend.routers import food, progress_photos
    for name, mod in (("food estimate", food), ("progress photo", progress_photos)):
        bomb = png_header_only(13000, 13000, pad=mod.MAX_API_IMAGE_BYTES + 10)
        check(f"the fixture is over the {name} resize threshold", len(bomb) > mod.MAX_API_IMAGE_BYTES)
        check(f"{name}: a photo declaring 169 megapixels is refused before decoding",
              refused(mod._resize_for_api, bomb) == "too many pixels", refused(mod._resize_for_api, bomb))
        out, mt = mod._resize_for_api(photo((3000, 2000), "PNG"))
        check(f"{name}: an ordinary large photo is still resized to a JPEG under the limit",
              mt == "image/jpeg" and len(out) <= mod.MAX_API_IMAGE_BYTES
              and max(Image.open(io.BytesIO(out)).size) <= 2048, (mt, len(out)))
        src = Path(mod.__file__).read_text()
        check(f"{name}: nothing in the router opens an image except through the guard",
              "Image.open(" not in src and "image_guard.open_bounded(" in src)
    src = Path(food.__file__).read_text()
    check("the food route answers a refused photo with its own 4xx, not 'Claude couldn't answer'",
          "except image_guard.ImageRefused" in src and '"image_refused"' in src
          and src.index("except image_guard.ImageRefused") < src.index('logger.error("food estimate: %s for user %s"'))
    src = Path(progress_photos.__file__).read_text()
    check("a refused progress photo is reported in the estimate's analysis, in fixed words for each reason",
          "except image_guard.ImageRefused as e" in src and "this photo is too large to read." in src
          and "this photo couldn't be read. Try a JPEG or PNG." in src and 'f"Analysis skipped: {why}"' in src)


def test_a_label_scan_is_reencoded_without_exif():
    from backend.routers import supplements as R
    exif = Image.Exif()
    exif[0x010F] = "SyntheticCam"            # Make
    exif[0x0132] = "2026:11:27 10:00:00"     # DateTime
    exif[0x0112] = 6                         # Orientation: rotate 90 degrees to display
    gps = exif.get_ifd(0x8825)
    gps[1], gps[2] = "N", (51.0, 30.0, 0.0)  # GPSLatitudeRef, GPSLatitude
    gps[3], gps[4] = "W", (0.0, 7.0, 0.0)
    icc = b"synthetic-icc-profile-" + b"0" * 200
    xmp = b"<x:xmpmeta xmlns:x='adobe:ns:meta/'>SYNTHETICXMP</x:xmpmeta>"
    src = photo((400, 200), "JPEG", exif=exif, comment=b"SYNTHETICCOMMENT taken at home", icc_profile=icc, xmp=xmp)
    check("the fixture also carries a comment, an XMP packet and an ICC profile",
          b"SYNTHETICCOMMENT" in src and b"SYNTHETICXMP" in src and b"synthetic-icc-profile-" in src)
    had = Image.open(io.BytesIO(src)).getexif()
    check("the fixture carries a camera, a time, an orientation and a location",
          had.get(0x010F) == "SyntheticCam" and had.get(0x0112) == 6 and had.get_ifd(0x8825).get(2) is not None,
          dict(had))
    check("the fixture is a small photo: it used to be passed through untouched", len(src) < 1_000_000, len(src))

    out, mt = R._resize_label_image(src, "image/jpeg")
    got = Image.open(io.BytesIO(out))
    check("what goes to the model is a JPEG", mt == "image/jpeg" and got.format == "JPEG")
    check("with no EXIF at all: no camera, time or location", len(got.getexif()) == 0 and b"SyntheticCam" not in out
          and not got.getexif().get_ifd(0x8825), dict(got.getexif()))
    check("its orientation was applied before the tag was dropped", got.size == (200, 400), got.size)

    def segments(jpeg: bytes) -> set[int]:
        """The marker of every segment before the scan data."""
        out, i = set(), 2
        while i + 4 <= len(jpeg) and jpeg[i] == 0xFF:
            marker = jpeg[i + 1]
            if marker == 0xDA:
                break
            out.add(marker)
            i += 2 + int.from_bytes(jpeg[i + 2:i + 4], "big")
        return out
    check("the fixture has a comment (FE), EXIF/XMP (E1) and ICC (E2) segment",
          {0xFE, 0xE1, 0xE2} <= segments(src), sorted(hex(m) for m in segments(src)))
    check("no comment, XMP or ICC segment either: nothing but the picture",
          not ({0xFE, 0xE1, 0xE2, 0xED} & segments(out)) and b"SYNTHETICCOMMENT" not in out
          and b"SYNTHETICXMP" not in out and b"synthetic-icc-profile-" not in out,
          sorted(hex(m) for m in segments(out)))
    gif = io.BytesIO()
    Image.effect_noise((60, 40), 64).convert("P").save(gif, format="GIF", comment=b"SYNTHETICGIFCOMMENT")
    check("a GIF's comment doesn't survive",
          b"SYNTHETICGIFCOMMENT" in gif.getvalue()
          and b"SYNTHETICGIFCOMMENT" not in R._resize_label_image(gif.getvalue(), "image/gif")[0])

    from backend.services import progress_photo_reader as PR
    with_comment = photo((300, 200), "JPEG", comment=b"SYNTHETICREADERCOMMENT")
    check("the progress photo reader's copy for the model carries no comment either",
          b"SYNTHETICREADERCOMMENT" in with_comment
          and b"SYNTHETICREADERCOMMENT" not in PR.prepare_for_model(with_comment))
    check("and it is not the bytes that came in", out != src)

    big, mt = R._resize_label_image(photo((4000, 3000), "PNG"), "image/png")
    check("a large photo comes out within 1600 px", max(Image.open(io.BytesIO(big)).size) == 1600 and mt == "image/jpeg")
    rgba = io.BytesIO()
    Image.new("RGBA", (60, 40), (10, 20, 30, 128)).save(rgba, format="PNG")
    check("transparency is flattened to RGB", Image.open(io.BytesIO(R._resize_label_image(rgba.getvalue(), "image/png")[0])).mode == "RGB")

    def says(fn, *a):
        try:
            fn(*a)
        except ValueError as e:
            return str(e)
        return None
    check("a label photo declaring 169 megapixels is refused, at any file size",
          says(R._resize_label_image, png_header_only(13000, 13000), "image/png") == "too many pixels")
    check("a type outside the sniffed four is refused", says(R._resize_label_image, src, "image/bmp") == "unsupported image type")
    check("a PNG sent as a JPEG is refused: only the sniffed type's decoder runs",
          says(R._resize_label_image, photo((50, 50), "PNG"), "image/jpeg") == "unreadable image")


def test_a_refused_progress_photo_is_saved_with_a_reason_and_never_sent():
    """Through the route: the photo is the person's and is kept; the model
    is not asked; the stored analysis says why in fixed words."""
    import contextlib
    import tempfile
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.auth.dependencies import require_auth, User
    from backend.routers import progress_photos as PP

    inserted, asked = [], []

    class Conn:
        def execute(self, sql, params=None):
            if "INSERT INTO progress_photos" in sql:
                inserted.append(params)
                row = {"id": 1, "photo_date": params[1], "estimated_bf_pct": params[3], "claude_analysis": params[4],
                       "bf_low": params[5], "bf_high": params[6], "markers": params[7]}

                class R:
                    def fetchone(self_inner):
                        return row
                return R()

            class Empty:
                def fetchone(self_inner):
                    return None

                def fetchall(self_inner):
                    return []
            return Empty()

        def commit(self):
            pass

    @contextlib.contextmanager
    def db():
        yield Conn()

    async def extract(prompt, images, **kw):
        asked.append(len(images))
        return "{}"

    app = FastAPI()
    app.include_router(PP.router)
    app.dependency_overrides[require_auth] = lambda: User(email="p@example.com", name="P", picture="", user_id=77)
    client = TestClient(app, raise_server_exceptions=False)
    path = next(r.path for r in PP.router.routes if getattr(r, "path", "").endswith("/upload"))
    saved = (PP.get_db_context, PP._ensure_photo_dir, PP._estimation_context, PP.extract_with_images)
    with tempfile.TemporaryDirectory() as tmp:
        PP.get_db_context, PP._ensure_photo_dir = db, (lambda email: Path(tmp))
        PP._estimation_context, PP.extract_with_images = (lambda conn, uid: None), extract
        try:
            bomb = png_header_only(13000, 13000, pad=PP.MAX_API_IMAGE_BYTES + 10)
            r = client.post(path, files={"file": ("me.png", bomb, "image/png")}, data={"photo_date": "2026-11-27"})
            check("a progress photo declaring 169 megapixels: the upload still succeeds", r.status_code == 200,
                  (r.status_code, r.text[:200]))
            check("the model was not asked", asked == [], asked)
            p = inserted[-1] if inserted else [None] * 8
            check("the stored analysis says it was too large, in fixed words, with no estimate",
                  p[4] == "Analysis skipped: this photo is too large to read." and p[3] is None and p[5] is None
                  and p[6] is None, p)
            check("and the person's photo is kept", len(list(Path(tmp).iterdir())) == 1)

            junk = b"\x89PNG\r\n\x1a\n" + b"not really a png " * (PP.MAX_API_IMAGE_BYTES // 16)
            r = client.post(path, files={"file": ("me.png", junk, "image/png")}, data={"photo_date": "2026-11-27"})
            p = inserted[-1]
            check("a file that can't be read says that, not 'too large'",
                  r.status_code == 200 and p[4] == "Analysis skipped: this photo couldn't be read. Try a JPEG or PNG."
                  and asked == [], (r.status_code, p[4]))
        finally:
            PP.get_db_context, PP._ensure_photo_dir, PP._estimation_context, PP.extract_with_images = saved


def _run() -> int:
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(name)
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                check(f"{name} raised", False, repr(e))
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
