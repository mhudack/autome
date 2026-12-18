"""Screenshots attached to a support request (HUD-68, security review S13).

Pure: bytes in, bytes out, no database. `clean_screenshot` decides by magic
bytes, never by the filename or the declared Content-Type, then decodes the
image through Pillow and writes a NEW image from its pixels alone. Nothing
of the original file survives: no EXIF (GPS, device, time), no PNG text
chunks, no ICC profile, and nothing appended after the image data, so a
file that is also a valid HTML page or zip (a polyglot) comes out as only a
picture.

* PNG and JPEG are accepted. HEIC is recognized, and accepted only when a
  HEIF decoder (pillow-heif) is installed, which it isn't in this image;
  without one it is refused with `unsupported_type`, and the app converts
  to JPEG before upload (the browser's canvas does it).
* At most 10 MB in, and at most MAX_PIXELS pixels, checked from the header
  before any pixel is decoded (a decompression bomb is a small file that
  claims a huge canvas).
* Output keeps the format: PNG stays PNG (lossless, screenshots are mostly
  flat color), JPEG stays JPEG at quality 90 after applying its EXIF
  orientation, so the stored copy shows the way it did on screen.

`write_private` stores it 0600 with O_EXCL in a 0700 directory.
"""

from __future__ import annotations

import io
import os
import warnings
from dataclasses import dataclass
from pathlib import Path

MAX_BYTES = 10 * 1024 * 1024
MAX_PIXELS = 40_000_000           # 8K x 5K; a phone screenshot is ~3.5M
MAX_SIDE = 16_384

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
JPEG_MAGIC = b"\xff\xd8\xff"
HEIF_BRANDS = {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1"}


class ImageRefused(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code   # too_large | unsupported_type | unreadable | too_many_pixels


@dataclass(frozen=True)
class Clean:
    data: bytes
    content_type: str
    width: int
    height: int


def sniff(data: bytes) -> str:
    """'png' | 'jpeg' | 'heic' | 'unknown', from the first bytes only."""
    if data.startswith(PNG_MAGIC):
        return "png"
    if data.startswith(JPEG_MAGIC):
        return "jpeg"
    if len(data) >= 12 and data[4:8] == b"ftyp" and data[8:12] in HEIF_BRANDS:
        return "heic"
    return "unknown"


def _heif_available() -> bool:
    try:
        import pillow_heif  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


def clean_screenshot(data: bytes) -> Clean:
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise ImageRefused("unreadable")
    if len(data) > MAX_BYTES:
        raise ImageRefused("too_large")
    kind = sniff(bytes(data[:16]))
    if kind == "heic":
        if not _heif_available():
            raise ImageRefused("unsupported_type")
        import pillow_heif
        pillow_heif.register_heif_opener()
    elif kind not in ("png", "jpeg"):
        raise ImageRefused("unsupported_type")

    from PIL import Image, ImageOps
    expected = {"png": {"PNG"}, "jpeg": {"JPEG", "MPO"}, "heic": {"HEIF"}}[kind]
    with warnings.catch_warnings():
        # Pillow warns, then raises, past its own pixel limit; both are refusals.
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        try:
            img = Image.open(io.BytesIO(bytes(data)), formats=sorted(expected))
            w, h = img.size
            if w <= 0 or h <= 0 or w > MAX_SIDE or h > MAX_SIDE or w * h > MAX_PIXELS:
                raise ImageRefused("too_many_pixels")
            if img.format not in expected:
                raise ImageRefused("unsupported_type")
            img.load()
            if kind != "png":
                img = ImageOps.exif_transpose(img)
            if kind == "png":
                mode = "RGBA" if (img.mode in ("RGBA", "LA", "PA") or
                                  (img.mode == "P" and "transparency" in img.info)) else "RGB"
            else:
                mode = "RGB"
            pixels = img.convert(mode)
            # A fresh image from raw pixels: no info dict, no EXIF, no chunks.
            fresh = Image.frombytes(mode, pixels.size, pixels.tobytes())
        except ImageRefused:
            raise
        except (Image.DecompressionBombError, Image.DecompressionBombWarning):
            raise ImageRefused("too_many_pixels") from None
        except Exception:  # noqa: BLE001 — any decode failure is "unreadable"
            raise ImageRefused("unreadable") from None
    out = io.BytesIO()
    if kind == "png":
        fresh.save(out, format="PNG", optimize=True)
        ctype = "image/png"
    else:
        fresh.save(out, format="JPEG", quality=90, optimize=True)
        ctype = "image/jpeg"
    return Clean(out.getvalue(), ctype, fresh.size[0], fresh.size[1])


def write_private(directory: Path, name: str, data: bytes) -> Path:
    """Write a new file 0600 (O_EXCL: never over an existing one) in a
    directory made 0700."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(directory, 0o700)
    path = directory / name
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
    except Exception:
        try:
            path.unlink()
        except OSError:
            pass
        raise
    os.chmod(path, 0o600)
    return path
