"""Shareable biological-age card (HUD-41): the pure parts.

No database, no network. A card carries PhenoAge against actual age as a
trend and nothing else: never a lab value, a name, an address or a user id.
`points` is a snapshot made when the person created the card, so a later
lab upload cannot change a card already shared.

Point shape: {"date": "YYYY-MM-DD", "phenoage": 41.0, "chronological_age": 45.0}
(whole years: an estimate, not a measurement; the public JSON and the image
show the date as month and year only).
"""

from __future__ import annotations

import html
import io
import os
import math
import re
import secrets
from typing import Any, Iterable, Optional

TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{22,64}$")
MAX_POINTS = 24
MAX_LIVE_CARDS = 5
SITE = os.getenv("FRONTEND_URL", "https://example.com").rstrip("/")
TITLE = "Estimated biological age vs. actual age"

W, H = 1200, 630


def new_token() -> str:
    return secrets.token_urlsafe(24)       # 32 characters, 192 bits


def valid_token(token: Optional[str]) -> bool:
    return bool(token) and TOKEN_RE.fullmatch(token) is not None


def _whole(v: float) -> float:
    return float(math.floor(v + 0.5))


MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def month_year(date: str) -> str:
    """'2023-03-05' -> 'Mar 2023'."""
    return f"{MONTHS[int(date[5:7]) - 1]} {date[:4]}"


def safe_first_name(name: Optional[str]) -> Optional[str]:
    """The first word of a display name, or None when it isn't plainly a name:
    an address, markup or a path in the name field must not be published as
    "who sent this". Longer than 40 characters is refused too."""
    first = ((name or "").split() or [""])[0]
    if not first or len(first) > 40 or any(c in first for c in "@<>/"):
        return None
    return first


def snapshot_points(rows: Iterable[Any]) -> list[dict]:
    """The newest MAX_POINTS PhenoAge results as card points, oldest first.
    Takes rows with as_of_date, phenoage and chronological_age and copies
    only those three, so nothing else (markers, CRP, flags) can ride along."""
    out = []
    for r in rows:
        try:
            pa, ca = float(r["phenoage"]), float(r["chronological_age"])
        except (TypeError, ValueError, KeyError):
            continue
        d = str(r["as_of_date"] if "as_of_date" in r else r.get("date"))[:10]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d):
            continue
        out.append({"date": d, "phenoage": _whole(pa), "chronological_age": _whole(ca)})
    out.sort(key=lambda p: p["date"])
    return out[-MAX_POINTS:]


def clean_points(points: Any) -> list[dict]:
    """Points as read back from storage, coerced again so a bad row can never
    put anything but three plain fields in a response."""
    if not isinstance(points, list):
        return []
    return snapshot_points([p for p in points if isinstance(p, dict)])


def num(v: float) -> str:
    s = f"{v:.1f}"
    return s[:-2] if s.endswith(".0") else s


def headline_main(points: list[dict]) -> Optional[str]:
    if not points:
        return None
    p = points[-1]
    return f"Estimated biological age (PhenoAge) {num(p['phenoage'])} \u00b7 Age {num(p['chronological_age'])}"


def basis(points: list[dict]) -> Optional[str]:
    """Only with a single result: what the number rests on."""
    return f"Based on a blood panel from {month_year(points[0]['date'])}" if len(points) == 1 else None


def headline(points: list[dict]) -> Optional[str]:
    main = headline_main(points)
    b = basis(points)
    return f"{main} \u00b7 {b}" if main and b else main


def esc(v: str) -> str:
    return html.escape(str(v), quote=True)


def meta_tags(token: str, points: list[dict]) -> str:
    """OpenGraph and Twitter tags. Every value is escaped; the token is
    validated by the caller and escaped again here."""
    desc = headline(points) or ""
    page = f"{SITE}/s/{token}"
    img = f"{SITE}/s/{token}/image.png"
    tags = [
        ("property", "og:type", "website"),
        ("property", "og:site_name", "Autome"),
        ("property", "og:title", TITLE),
        ("property", "og:description", desc),
        ("property", "og:url", page),
        ("property", "og:image", img),
        ("property", "og:image:width", str(W)),
        ("property", "og:image:height", str(H)),
        ("name", "twitter:card", "summary_large_image"),
        ("name", "twitter:title", TITLE),
        ("name", "twitter:description", desc),
        ("name", "twitter:image", img),
    ]
    return "\n".join(f'<meta {k}="{esc(n)}" content="{esc(c)}">' for k, n, c in tags)


def inject_meta(index_html: str, token: str, points: list[dict]) -> str:
    tags = meta_tags(token, points)
    # A page title for link previews that read <title> instead of og:title.
    tags += f"\n<title>{esc(TITLE)}</title>"
    page = re.sub(r"<title>.*?</title>", "", index_html, count=1, flags=re.S | re.I)
    low = page.lower()
    i = low.find("</head>")
    if i < 0:
        return tags + page
    return page[:i] + tags + "\n" + page[i:]


# ─── The image ────────────────────────────────────────────────────────

INK = (250, 250, 250)        # neutral-50
MUTED = (163, 163, 163)      # neutral-400
DIM = (115, 115, 115)        # neutral-500
HAIR = (64, 64, 64)          # neutral-700
BG = (10, 10, 10)            # THEME page, dark


def _font(size: int):
    from PIL import ImageFont
    try:
        return ImageFont.load_default(size=size)
    except Exception:  # Pillow without FreeType: the bitmap font, fixed size
        return ImageFont.load_default()


def render_png(points: list[dict]) -> bytes:
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    pts = clean_points(points)
    d.text((72, 56), TITLE, font=_font(30), fill=MUTED)
    head = headline_main(pts) or ""
    size = 56
    while size > 24 and d.textlength(head, font=_font(size)) > W - 144:
        size -= 2
    d.text((72, 104), head, font=_font(size), fill=INK)
    b = basis(pts)
    if b:
        d.text((72, 176), b, font=_font(28), fill=MUTED)

    x0, y0, x1, y1 = 72, 232, W - 72, H - 96
    d.line([(x0, y1), (x1, y1)], fill=HAIR, width=2)
    if pts:
        vals = [p["phenoage"] for p in pts] + [p["chronological_age"] for p in pts]
        lo, hi = min(vals), max(vals)
        pad = max((hi - lo) * 0.15, 1.0)
        lo, hi = lo - pad, hi + pad
        n = len(pts)

        def xy(i, v):
            x = (x0 + x1) / 2 if n == 1 else x0 + (x1 - x0) * i / (n - 1)
            return (x, y1 - (v - lo) / (hi - lo) * (y1 - y0))

        age = [xy(i, p["chronological_age"]) for i, p in enumerate(pts)]
        bio = [xy(i, p["phenoage"]) for i, p in enumerate(pts)]
        if n >= 2:
            for a, b in zip(age, age[1:]):                       # dashed: actual age
                _dashed(d, a, b, DIM, 3)
            d.line(bio, fill=INK, width=5, joint="curve")
        for pt, col, r in ((age[-1], DIM, 7), (bio[-1], INK, 10)):
            d.ellipse([pt[0] - r, pt[1] - r, pt[0] + r, pt[1] + r], fill=col)
        f = _font(24)
        d.text((x0, y1 + 20), month_year(pts[0]["date"]), font=f, fill=MUTED)
        last = month_year(pts[-1]["date"])
        d.text((x1 - d.textlength(last, font=f), y1 + 20), last, font=f, fill=MUTED)
    f = _font(24)
    d.text((72, H - 52), "Biological age (PhenoAge)", font=f, fill=INK)
    d.text((420, H - 52), "- - Actual age", font=f, fill=MUTED)
    site_label = SITE.replace("https://", "").replace("http://", "")
    d.text((W - 72 - d.textlength(site_label, font=f), H - 52),
           site_label, font=f, fill=DIM)
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def _dashed(d, a, b, fill, width, dash=14, gap=10):
    ax, ay = a
    bx, by = b
    length = ((bx - ax) ** 2 + (by - ay) ** 2) ** 0.5
    if length == 0:
        return
    ux, uy = (bx - ax) / length, (by - ay) / length
    t = 0.0
    while t < length:
        e = min(t + dash, length)
        d.line([(ax + ux * t, ay + uy * t), (ax + ux * e, ay + uy * e)], fill=fill, width=width)
        t += dash + gap
