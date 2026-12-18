#!/bin/bash
# Compile the iOS app at the current HEAD and print the proof line
# scripts/ship.sh requires in the body of any PR that touches frontend/ios/
# (HUD-357). Runs on a Mac only (xcodebuild); commit and push first, because
# the line names the exact head SHA and a dirty tree proves nothing.
#
#   iOS-build: <40-hex head sha> BUILD SUCCEEDED
set -euo pipefail
cd "$(dirname "$0")/.."

[ "$(uname)" = Darwin ] || { echo "ios-build-check: needs a Mac (xcodebuild); hand this PR to a Mac session" >&2; exit 1; }
[ -z "$(git status --porcelain)" ] || { echo "ios-build-check: tree is dirty; commit first" >&2; exit 1; }
[ -d frontend/node_modules/@capacitor/core ] || {
  echo "ios-build-check: frontend/node_modules/@capacitor/core missing — run 'npm ci' in frontend/ first" >&2
  exit 1
}

sha=$(git rev-parse HEAD)
SPM_CACHE="${IOS_SPM_CACHE:-$HOME/Library/Caches/FullDNA-SPM}"
mkdir -p "$SPM_CACHE"

# Fresh worktrees/clones don't have gitignored Capacitor copy artifacts
# (public/, capacitor.config.json, config.xml) that App's Resources phase
# references. Create minimal temporary stubs ONLY if absent and remove them
# on exit so this compile-only proof never requires a 20s Vite build.
APP_DIR="frontend/ios/App/App"
CREATED_STUBS=()
cleanup_stubs() {
  for p in "${CREATED_STUBS[@]+"${CREATED_STUBS[@]}"}"; do
    rm -rf "$p"
  done
}
trap cleanup_stubs EXIT

if [ ! -e "$APP_DIR/public" ]; then
  mkdir -p "$APP_DIR/public"
  CREATED_STUBS+=("$APP_DIR/public")
fi
if [ ! -e "$APP_DIR/capacitor.config.json" ]; then
  printf '{}\n' > "$APP_DIR/capacitor.config.json"
  CREATED_STUBS+=("$APP_DIR/capacitor.config.json")
fi
if [ ! -e "$APP_DIR/config.xml" ]; then
  printf '<?xml version="1.0" encoding="utf-8"?><widget></widget>\n' > "$APP_DIR/config.xml"
  CREATED_STUBS+=("$APP_DIR/config.xml")
fi

# Skip dSYM generation on this throwaway compile check (DEBUG_INFORMATION_FORMAT=dwarf).
# Real TestFlight archives in scripts/ios-release.sh keep dwarf-with-dsym.
xcodebuild \
  -project frontend/ios/App/App.xcodeproj \
  -scheme App \
  -configuration Release \
  -destination 'generic/platform=iOS' \
  -clonedSourcePackagesDirPath "$SPM_CACHE" \
  -onlyUsePackageVersionsFromResolvedFile \
  DEBUG_INFORMATION_FORMAT=dwarf \
  CODE_SIGNING_ALLOWED=NO \
  build >&2

echo "iOS-build: $sha BUILD SUCCEEDED"
