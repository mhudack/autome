"""Open an uploaded image without letting its header choose how much memory we spend (HUD-492).

A file's size says nothing about what it decodes to. A 4 MB PNG can declare
13,000 x 13,000 pixels (169 megapixels); opening it took 2.4 seconds and about 700 MB, and
one signed-in account can send many at once. Pillow's own limit only warns
at that size.

`open_bounded` reads the header, refuses on the declared size, and only then
lets a pixel be decoded. It also names the decoders that may run: left to
sniff the bytes, Pillow will hand a file to any of its plugins, EPS (which
shells out to Ghostscript) among them.

Used by every route that resizes a photo before handing it to the model:
food estimates, progress photos and supplement label scans.
`services/support_images.py` and `services/progress_photo_reader.py` carry
their own copies of the same check, with their own outputs.
"""

from __future__ import annotations

import io
import warnings
from typing import Iterable, Optional

# 52 megapixels, chosen on purpose: a phone's full-resolution mode is 48
# (8064 x 6048, iPhone) or 50 (8160 x 6120, several Androids), and those
# worked before there was a limit; refusing them would be a regression for
# an ordinary photo (QA review, HUD-492). What decoding one costs is bounded
# separately (HUD-497). services/support_images.py keeps 40 for screenshots.
MAX_PIXELS = 52_000_000
MAX_SIDE = 16_384
# What a phone or a browser uploads. MPO is what some cameras call a JPEG.
FORMATS = ("JPEG", "MPO", "PNG", "WEBP", "GIF")


class ImageRefused(ValueError):
    """The image won't be decoded. The message is ours and safe to show."""


def allowed_formats(formats: Optional[Iterable[str]] = None) -> list[str]:
    """The decoders that may run: `formats`, or the defaults plus HEIF when
    its plugin is installed."""
    if formats is not None:
        return list(formats)
    out = list(FORMATS)
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
        out.append("HEIF")
    except Exception:  # noqa: BLE001 - HEIC support is optional
        pass
    return out


def open_bounded(data: bytes, formats: Optional[Iterable[str]] = None):
    """A loaded PIL image, or ImageRefused. The declared size is checked
    from the header before any pixel is decoded."""
    from PIL import Image
    with warnings.catch_warnings():
        # Pillow warns, then raises, past its own pixel limit; both are refusals.
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        try:
            # Only decoders this Pillow has: a name it doesn't know is a
            # KeyError at open, for every file that reaches it. "MPO" is one
            # in Pillow 12, where the JPEG decoder returns MPO images itself.
            Image.init()
            names = [f for f in allowed_formats(formats) if f in Image.OPEN]
            img = Image.open(io.BytesIO(data), formats=names)
            w, h = img.size
            if w <= 0 or h <= 0 or w > MAX_SIDE or h > MAX_SIDE or w * h > MAX_PIXELS:
                raise ImageRefused("too many pixels")
            img.load()
        except ImageRefused:
            raise
        except (Image.DecompressionBombError, Image.DecompressionBombWarning):
            raise ImageRefused("too many pixels") from None
        except Exception:  # noqa: BLE001 - any decode failure is "unreadable"
            raise ImageRefused("unreadable image") from None
    return img
