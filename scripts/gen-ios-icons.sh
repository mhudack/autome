#!/usr/bin/env bash
#
# Regenerate the iOS app icon and launch screen from the Autome 4A Biometric
# Contour mark (docs/brand-kit/assets/svg/autome-app-icon-pine.svg).
#
# The mark paths match frontend/src/components/common/AutomeMark.tsx and
# frontend/public/favicon.svg — kept here as literals so the checked-in iOS
# binaries remain reproducible with their own optical weight and framing.
#
# Needs rsvg-convert (`brew install librsvg`). Nothing in the build runs this:
# `cap sync` doesn't touch Assets.xcassets and @capacitor/assets isn't a
# dependency, so the committed PNGs survive a normal release.
#
#   ./scripts/gen-ios-icons.sh

set -euo pipefail

command -v rsvg-convert >/dev/null || {
  echo "✗ rsvg-convert not found — brew install librsvg" >&2; exit 1;
}

REPO="$(cd "$(dirname "$0")/.." && pwd)"
XCASSETS="$REPO/frontend/ios/App/App/Assets.xcassets"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# Direction 4A Biometric Contour, drawn in a 24-unit box centred on (12,12).
PATH_1='M 2.8 12.2 A 9.2 9.2 0 1 1 13.1 21.14'
PATH_2='M 4.1 16.7 C 5.3 15.3, 5.4 13.6, 5.4 12 A 6.6 6.6 0 1 1 16.66 16.66 C 15.2 18.12, 12.3 18.3, 10.5 21.04'
PATH_3='M 6.1 19.04 C 7.7 17.2, 8.1 15, 8.1 12 A 3.9 3.9 0 1 1 14.76 14.76 C 13.3 16.22, 9.9 16.5, 8.1 20.3'

# render <px> <scale> <bg> <fg> <stroke> <out>
#
# <scale> sizes the 24-unit mark into the <px> canvas; the translate keeps
# (12,12) on the canvas centre. Output is full-bleed (no baked corner radius)
# and flattened to opaque RGB — the App Store rejects an icon with an alpha
# channel even when it's fully opaque.
render() {
  local px="$1" scale="$2" bg="$3" fg="$4" stroke="$5" out="$6"
  local tag t svg_tmp png_tmp
  tag="$(basename "$out" .png)"
  svg_tmp="$TMP/$tag.svg"
  png_tmp="$TMP/$tag.png"
  t="$(python3 -c 'import sys; print(float(sys.argv[1])/2 - 12*float(sys.argv[2]))' "$px" "$scale")"
  cat > "$svg_tmp" <<SVG
<svg xmlns="http://www.w3.org/2000/svg" width="$px" height="$px" viewBox="0 0 $px $px">
  <rect x="0" y="0" width="$px" height="$px" fill="$bg"/>
  <g transform="translate($t $t) scale($scale)" fill="none" stroke="$fg"
     stroke-width="$stroke" stroke-linecap="round" stroke-linejoin="round">
    <path d="$PATH_1"/>
    <path d="$PATH_2"/>
    <path d="$PATH_3"/>
  </g>
</svg>
SVG
  rsvg-convert -w "$px" -h "$px" "$svg_tmp" -o "$png_tmp"
  python3 "$REPO/scripts/png_drop_alpha.py" "$png_tmp" "$out"
}

echo "▶ Rendering AppIcon (1024²) + Launch screens (2732² light/dark) in parallel…"
# scale 28 puts the 24-unit mark at ~65% of the width: commanding at 60pt on
# the home screen and clear of the iOS superellipse corner mask.
# Launch screens use scaleAspectFill, so on a phone the square is cropped to
# roughly the middle 46% of its width; scale 18 keeps the mark centred inside.
render 1024 28 '#1C3D32' '#F6F4EF' 1.04 \
  "$XCASSETS/AppIcon.appiconset/AppIcon-512@2x.png" &
pid_icon=$!
render 2732 18 '#F6F4EF' '#171918' 1.1 "$XCASSETS/Splash.imageset/splash-light.png" &
pid_light=$!
render 2732 18 '#0A0B0A' '#F6F4EF' 1.1 "$XCASSETS/Splash.imageset/splash-dark.png" &
pid_dark=$!

wait "$pid_icon" "$pid_light" "$pid_dark"

echo "✅ Done. Reaches the phone on the next ./scripts/ios-release.sh build."
