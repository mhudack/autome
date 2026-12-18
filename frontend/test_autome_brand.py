#!/usr/bin/env python3
"""Autome brand kit & Direction 4A redesign guards.

Verifies the canonical 4A biometric contour mark, synchronized loading spinner,
self-hosted Plus Jakarta Sans wordmark font, warm Alabaster/Obsidian neutral
ramp, favicon presentation attributes, and THEME.md contract alignment.

`python frontend/test_autome_brand.py`.
"""

import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent
REPO = ROOT.parent
SRC = ROOT / "src"
failures: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


def _run() -> None:
    css = (SRC / "index.css").read_text()
    tw = (ROOT / "tailwind.config.js").read_text()
    pkg = json.loads((ROOT / "package.json").read_text())
    lock = (ROOT / "package-lock.json").read_text()
    mark = (SRC / "components" / "common" / "AutomeMark.tsx").read_text()
    spinner = (SRC / "components" / "common" / "LoadingSpinner.tsx").read_text()
    favicon = (ROOT / "public" / "favicon.svg").read_text()
    index_html = (ROOT / "index.html").read_text()
    theme_md = (REPO / "THEME.md").read_text()

    # 1. Inline SVG `autome` wordmark (Plus Jakarta Sans outlines, zero webfont payload)
    check("index.css omits plus-jakarta-sans webfont import (wordmark is inline SVG)",
          "@import '@fontsource-variable/plus-jakarta-sans'" not in css
          and '@import "@fontsource-variable/plus-jakarta-sans"' not in css)
    check("index.css loads Latin-only Geist and Geist Mono subsets",
          "geist-mono-latin-wght-normal.woff2" in css
          and "geist-latin-wght-normal.woff2" in css)
    check("tailwind defines font-brand with Plus Jakarta Sans",
          re.search(r"brand:\s*\['Plus Jakarta Sans Variable'", tw) is not None)

    # 2. Warm neutral scale & brand tokens in tailwind.config.js
    for shade, hex_val in [
        ("50", "#F6F4EF"),
        ("100", "#ECE8DF"),
        ("200", "#D8D3C8"),
        ("500", "#686B68"),
        ("800", "#252826"),
        ("900", "#171918"),
        ("950", "#0A0B0A"),
    ]:
        check(f"neutral-{shade} is {hex_val}",
              re.search(rf"\b{shade}:\s*'{hex_val}'", tw) is not None)
    check("Deep Pine brand colour defined", "DEFAULT: '#1C3D32'" in tw)
    for ramp, shade, hex_val in [
        ("green", "400", "#5FA88A"),
        ("green", "500", "#3A916E"),
        ("green", "600", "#2B6B54"),
        ("emerald", "400", "#5FA88A"),
        ("emerald", "600", "#2B6B54"),
        ("amber", "400", "#D9A45B"),
        ("amber", "500", "#C88A2E"),
        ("amber", "600", "#9C6219"),
        ("red", "400", "#DF6E5E"),
        ("red", "500", "#CC5243"),
        ("red", "600", "#B44332"),
    ]:
        block = re.search(rf"\b{ramp}:\s*\{{([\s\S]*?)\}}", tw)
        check(f"{ramp}-{shade} harmonized to {hex_val}",
              block is not None and re.search(rf"\b{shade}:\s*'{hex_val}'", block.group(1)) is not None)

    colors_ts = (SRC / "components" / "charts" / "colors.ts").read_text()
    tokens_css = (REPO / "docs" / "brand-kit" / "tokens.css").read_text()
    tokens_json = (REPO / "docs" / "brand-kit" / "tokens.json").read_text()
    colors_toml = (REPO / "docs" / "brand-kit" / "colors.toml").read_text()
    kit_html = (REPO / "docs" / "brand-kit" / "index.html").read_text()
    check("RANGE_RULE uses harmonized green, no neon #00e676",
          all("#00e676" not in t.lower() for t in (colors_ts, tokens_css, tokens_json, colors_toml, kit_html))
          and "'#2B6B54'" in colors_ts and "'#5FA88A'" in colors_ts
          and '"#2B6B54"' in tokens_json and '"#5FA88A"' in tokens_json
          and 'bright_green = "#5FA88A"' in colors_toml and 'bright_green = "#2B6B54"' in colors_toml)

    # 2b. Menu & TestFlight bottom bar icons use bespoke NavIcons (no blue chrome or drop shadows)
    strip_js_comments = lambda s: re.sub(r"/\*[\s\S]*?\*/|//[^\n]*", "", s)
    shadow_re = re.compile(r"\bshadow(?:-[a-z0-9]+)?\b")
    layout_src = strip_js_comments((SRC / "components" / "layout" / "Layout.tsx").read_text())
    user_menu_src = strip_js_comments((SRC / "components" / "auth" / "UserMenu.tsx").read_text())
    panel_kit_src = strip_js_comments((SRC / "components" / "charts" / "panelKit.tsx").read_text())
    check("NavIcons.tsx exists with NavIcon and TabIcon wired in Layout & UserMenu",
          (SRC / "components" / "layout" / "NavIcons.tsx").exists()
          and "<NavIcon" in layout_src and "<TabIcon" in layout_src
          and "<NavIcon" in user_menu_src and "emoji-mono" not in layout_src)
    check("UserMenu has no blue chrome or drop shadow",
          "bg-blue-" not in user_menu_src and not shadow_re.search(user_menu_src))
    check("PanelTooltip has no drop shadow", not shadow_re.search(panel_kit_src))

    # 2c. iOS widgets use Direction 4A mark, harmonized semantic palette, and Autome name
    food_widget = strip_js_comments((ROOT / "ios" / "App" / "FoodWidget" / "FoodWidget.swift").read_text())
    acc_widget = strip_js_comments((ROOT / "ios" / "App" / "FoodWidget" / "AccessoryWidgets.swift").read_text())
    check("iOS widgets replace infinity SF Symbol and Autome with AutomeMarkView",
          '"infinity"' not in food_widget and '"infinity"' not in acc_widget
          and "struct AutomeMarkShape" in food_widget
          and "AutomeMarkView(" in food_widget and "AutomeMarkView(" in acc_widget)
    check("iOS widgets harmonize Theme.good/ok/bad RGB literals with panelKit",
          "0x3A / 255.0, green: 0x91 / 255.0, blue: 0x6E / 255.0" in food_widget
          and "0xC8 / 255.0, green: 0x8A / 255.0, blue: 0x2E / 255.0" in food_widget
          and "0xCC / 255.0, green: 0x52 / 255.0, blue: 0x43 / 255.0" in food_widget
          and "0.133, green: 0.773" not in food_widget)

    # 3. Canonical 4A Biometric Contour mark & zero leftover lemniscate in UI
    mark_code = re.sub(r"/\*[\s\S]*?\*/|//[^\n]*", "", mark)
    check("AutomeMark defines three 4A contour paths",
          "M 2.8 12.2 A 9.2 9.2" in mark and "M 4.1 16.7" in mark and "M 6.1 19.04" in mark)
    check("AutomeMark imports no chart library (keeps first bundle small)",
          "recharts" not in mark_code and "panelKit" not in mark_code)
    check("AutomeWordmark renders inline SVG wordmark + sr-only autome",
          "AUTOME_WORDMARK_PATH" in mark
          and 'viewBox="0 0 79.49 15.46"' in mark
          and 'className="sr-only">autome<' in mark)

    for rel in [
        "components/layout/Layout.tsx",
        "pages/Login.tsx",
        "demo/DemoLayout.tsx",
        "pages/Waitlist.tsx",
    ]:
        text = (SRC / rel).read_text()
        check(f"{rel} uses AutomeWordmark", "<AutomeWordmark" in text)
        check(f"{rel} has no legacy lemniscate path", "M12 12 C" not in text)

    # 4. Synchronized loading spinner (all three paths move simultaneously)
    spinner_code = re.sub(r"/\*[\s\S]*?\*/|//[^\n]*", "", spinner)
    check("LoadingSpinner uses AUTOME_MARK_PATHS", "AUTOME_MARK_PATHS" in spinner_code)
    check("LoadingSpinner uses pathLength={100} and autome-spinner-dash",
          "pathLength={100}" in spinner_code and 'className="autome-spinner-dash"' in spinner_code)
    check("LoadingSpinner traces with autome-contour-trace", "autome-contour-trace" in spinner_code)
    check("LoadingSpinner has no staggered animationDelay",
          "animationDelay" not in spinner_code and "animation-delay" not in spinner_code)
    reduced_motion = re.search(
        r"@media\s*\(prefers-reduced-motion:\s*reduce\)\s*\{([\s\S]*?\n)\}", css
    )
    rm_block = reduced_motion.group(1) if reduced_motion else ""
    check("index.css defines autome-contour-trace and reduced-motion !important pause",
          "@keyframes autome-contour-trace" in css
          and ".autome-spinner-dash" in rm_block
          and "animation: none !important" in rm_block
          and "stroke-dasharray: none !important" in rm_block)

    # 5. Favicon, iOS icon generator & theme-color meta tags
    favicon_markup = re.sub(r"<!--[\s\S]*?-->", "", favicon)
    ios_script = (REPO / "scripts" / "gen-ios-icons.sh").read_text()
    for p in ("M 2.8 12.2 A 9.2 9.2", "M 4.1 16.7", "M 6.1 19.04"):
        check(f"favicon carries 4A path {p}", p in favicon_markup)
        check(f"gen-ios-icons.sh carries 4A path {p}", p in ios_script)
    check("favicon has no legacy lemniscate", "M12 12 C" not in favicon_markup)
    check("favicon uses presentation attributes, not CSS var()",
          'stroke="#171918"' in favicon_markup and "var(" not in favicon_markup)
    check("index.html theme-color matches Alabaster & Obsidian",
          'content="#F6F4EF"' in index_html and 'content="#0A0B0A"' in index_html)

    # 6. Brand kit directory & THEME.md contract stay in sync
    kit = REPO / "docs" / "brand-kit"
    for rel in [
        "index.html",
        "README.md",
        "tokens.css",
        "tokens.json",
        "colors.toml",
        "assets/svg/autome-favicon.svg",
        "assets/svg/autome-spinner.svg",
        "assets/ascii/logo.txt",
        "assets/ascii/icon.txt",
    ]:
        check(f"docs/brand-kit/{rel} exists", (kit / rel).exists())
    check("THEME.md documents Direction 4A and docs/brand-kit/",
          "Direction 4A" in theme_md and "docs/brand-kit/" in theme_md)

    if failures:
        print(f"\n{len(failures)} failed: {', '.join(failures)}")
        sys.exit(1)
    print("all passed")


if __name__ == "__main__":
    _run()
