"""Draw each agent role's Linear avatar (HUD-379).

Linear fetches a role's app icon from
https://example.com/agent-avatars/<role>.png, which Vite copies from
frontend/public/agent-avatars/. Each is 256x256: a two-letter monogram in
Geist Mono 700, set at 46% of the tile so it still reads at 20px, on a flat,
full-bleed square (Linear and the Team page crop it to a circle).

The color is the agent's own hue, the one its diary entries already carry:
`PALETTE` from components/charts/panelKit.tsx, picked by `agentHueIndex` in
lib/agentDiary.ts, so an agent keeps one hue everywhere (THEME.md). Both are
ported here exactly; test_agent_avatars.py holds them to the TypeScript. With
more agents than palette entries, two agents share a hue; the monogram tells
them apart.

Regenerate from the repo root after adding a role:

    .venv/bin/python frontend/scripts/agent_avatars.py
"""
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE.parent / "public" / "agent-avatars"
FONT = HERE.parent / "node_modules/@fontsource/geist-mono/files/geist-mono-latin-700-normal.woff"

# panelKit PALETTE, in order (test_agent_avatars.py compares the two).
PALETTE = ["#7c8cf8", "#4fb3c4", "#d9a441", "#c9789b", "#9b8bc4"]
INK = "#0a0a0a"

# role -> monogram. Monograms are unique across the team.
ROLES = {
    "backend-engineer": "BE",
    "frontend-engineer": "FE",
    "ios-engineer": "IO",
    "platform-engineer": "PE",
    "security-engineer": "SE",
    "qa-engineer": "QA",
    "product-manager": "PM",
    "growth-product-manager": "GP",
    "product-designer": "PD",
    "geneticist": "GE",
    "longevity-physician": "LP",
    "nutritionist": "NU",
    "personal-trainer": "PT",
    "marketer": "MK",
    "growth-marketer": "GM",
    "finance": "FI",
    "intern": "IN",
}

SIZE = 256
SCALE = 4  # draw large, then downsample, for smooth glyph edges
GLYPH = 0.46  # font size as a share of the tile (two capitals span ~55%)


def agent_hue_index(slug: str, palette_size: int) -> int:
    """lib/agentDiary.ts agentHueIndex: h = (h * 31 + charCode) >>> 0.

    charCodeAt is a UTF-16 code unit; slugs are ASCII, where it is ord()."""
    h = 0
    for ch in slug:
        h = (h * 31 + ord(ch)) & 0xFFFFFFFF
    return h % palette_size if palette_size > 0 else 0


def agent_color(slug: str) -> str:
    return PALETTE[agent_hue_index(slug, len(PALETTE))]


def luminance(hex_color: str) -> float:
    r, g, b = (int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5))
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in (r, g, b)]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def text_color(bg: str) -> str:
    """Whichever of ink or white contrasts more with the background."""
    l = luminance(bg)
    return INK if (l + 0.05) / (luminance(INK) + 0.05) > 1.05 / (l + 0.05) else "#ffffff"


def draw(monogram: str, bg: str):
    from PIL import Image, ImageDraw, ImageFont

    big = SIZE * SCALE
    img = Image.new("RGB", (big, big), bg)
    d = ImageDraw.Draw(img)
    font = ImageFont.truetype(str(FONT), int(big * GLYPH))
    d.text((big / 2, big / 2), monogram, font=font, fill=text_color(bg), anchor="mm")
    return img.resize((SIZE, SIZE), Image.LANCZOS)


def main() -> None:
    assert len(set(ROLES.values())) == len(ROLES), "monograms must be unique"
    OUT.mkdir(parents=True, exist_ok=True)
    for role, monogram in ROLES.items():
        draw(monogram, agent_color(role)).save(OUT / f"{role}.png", optimize=True)
    print(f"wrote {len(ROLES)} avatars to {OUT}")


if __name__ == "__main__":
    main()
