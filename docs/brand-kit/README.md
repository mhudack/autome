# Autome Brand Kit

A single, consistent visual system for **Autome**, unifying:

1. **Identity (Direction 4A):** The 3-contour biometric mark and lowercase **`autome`** wordmark (`Plus Jakarta Sans`), warm **Alabaster / Obsidian / Deep Pine / Sage** palette, and tactile kit & print craft.
2. **Structure ([`../../THEME.md`](../../THEME.md)):** Flat, zero-shadow surfaces with `1px` hairlines, monochrome-first chrome (*"Colour means something or it isn't there"*), coloured-text verdicts instead of loud capsules, desaturated multi-series chart `PALETTE`, and self-hosted offline fonts.
3. **Builder Craft (Omarchy):** Low-glare Flexoki/Everforest-calibrated dark and light themes, an Omarchy-compatible [`colors.toml`](colors.toml), and Unicode half-block terminal marks ([`assets/ascii/logo.txt`](assets/ascii/logo.txt), [`assets/ascii/icon.txt`](assets/ascii/icon.txt)).

Open [`index.html`](index.html) in a browser to inspect every asset, toggle **Alabaster / Obsidian**, test the live 4A `LoadingSpinner`, preview the terminal theme, and click-to-copy any token.

---

## Inventory

| Path | Role |
| :--- | :--- |
| `index.html` | Interactive Brand Book (Alabaster & Obsidian themes, live controls, chart rules, terminal preview, mockups) |
| `tokens.css` · `tokens.json` | Canonical colour, typography, and flat-geometry tokens |
| `colors.toml` | Omarchy-compatible `[autome-dark]` and `[autome-light]` terminal/desktop palette |
| `assets/svg/autome-lockup-horizontal-{dark,light}.svg` | Primary 4A mark + lowercase `autome` horizontal lockups (`380×100`) |
| `assets/svg/autome-mark.svg` · `autome-mark-{dark,light,pine}.svg` | Display 4A marks (`120×120`, harmonized `stroke-width="5"`) |
| `assets/svg/autome-mark-24.svg` | Micro UI mark (`24×24`, `currentColor`, `stroke-width="1.3"`) |
| `assets/svg/autome-favicon.svg` | Presentation-attribute favicon (`#171918` + dark `#F6F4EF` override, verified via `rsvg-convert -h 20`) |
| `assets/svg/autome-spinner.svg` | Monochrome `LoadingSpinner` (`pathLength="100"`, reduced-motion safe) |
| `assets/svg/autome-app-icon-{obsidian,pine}.svg` | Full-bleed `1024×1024` iOS app icon sources (no baked corner radius) |
| `assets/png/autome-app-icon-{obsidian,pine}-1024.png` | App Store–ready 1024² PNGs flattened to opaque RGB via `scripts/png_drop_alpha.py` |
| `assets/png/favicon-{20,32,64}.png` | Rendered favicon verification checkpoints |
| `assets/ascii/{logo,icon}.txt` | Half-block Unicode (`▀▄█`) marks for CLIs, MCP banners, and TUI tools |
| `assets/mockups/*.jpg` | Studio mockups: 4A identity sheet, Home Kit, Mobile App, and Clinical Collateral |
