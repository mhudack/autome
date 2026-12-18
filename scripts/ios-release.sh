#!/usr/bin/env bash
#
# Build the FullDNA iOS app and upload it to TestFlight from the command
# line — no Xcode GUI. The upload authenticates with an App Store Connect
# API key, so there's no Apple-ID / 2FA prompt.
#
# Signing is MANUAL on Release, using the pre-generated App Store distribution
# profiles ("FullDNA AppStore" + "FullDNA FoodWidget AppStore"). We do NOT
# use `-allowProvisioningUpdates`: its profile-*regeneration* path
# authenticates via the (stale) Xcode GUI Apple-ID account rather than the
# API key and fails — which it tries to do whenever the entitlements change
# (e.g. the App Group). set-manual-signing.rb pins Release targets to the
# distribution profiles so the archive signs without touching the portal.
# If you add an entitlement / capability, regenerate those profiles in the
# Developer portal first (they must grant the new entitlement), then rerun.
#
# One-time setup: App Store Connect → Users and Access → Integrations →
# App Store Connect API → generate a key (role: App Manager). Note the
# Issuer ID + Key ID and download the AuthKey_XXXX.p8 (you only get it
# once). Then export:
#
#   export ASC_KEY_ID=XXXXXXXXXX
#   export ASC_ISSUER_ID=xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
#   export ASC_KEY_PATH=/path/to/AuthKey_XXXXXXXXXX.p8
#   ./scripts/ios-release.sh
#
# Flags:
#   --allow-dirty   allow building from a dirty working tree
#   --upload-only   skip web build + archive; retry export/upload from existing build/App.xcarchive
#   --force         override duplicate-SHA / 24h upload-quota warning
#
# Optional overrides:
#   APPLE_TEAM_ID   required Apple Developer Team ID
#   BUILD_NUMBER    defaults to UTC YYYYMMDDHHMMSS (strictly monotonic across TZs/DST)
#   IOS_SPM_CACHE   shared SPM clone cache dir (defaults to ~/Library/Caches/FullDNA-SPM)
#   IOS_UPLOAD_LOG  local upload ledger (defaults to ~/.local/state/fulldna-ios-uploads.log)

set -euo pipefail

ALLOW_DIRTY=0
UPLOAD_ONLY=0
FORCE=0
while [ $# -gt 0 ]; do
  case "$1" in
    --allow-dirty) ALLOW_DIRTY=1 ;;
    --upload-only) UPLOAD_ONLY=1 ;;
    --force) FORCE=1 ;;
    -h|--help)
      sed -n '2,37p' "$0"
      exit 0
      ;;
    *)
      echo "✗ Unknown flag: $1 (supported: --allow-dirty, --upload-only, --force)" >&2
      exit 2
      ;;
  esac
  shift
done

# ── 1. Fail-fast preflight (<2s before any build work) ─────────────────
[ "$(uname)" = Darwin ] || { echo "✗ ios-release.sh requires macOS (xcodebuild)" >&2; exit 1; }
command -v xcodebuild >/dev/null || { echo "✗ xcodebuild not found (install Xcode command line tools)" >&2; exit 1; }
command -v ruby >/dev/null || { echo "✗ ruby not found" >&2; exit 1; }
ruby -e "require 'xcodeproj'" 2>/dev/null || {
  echo "✗ Ruby gem 'xcodeproj' not installed — run: gem install xcodeproj" >&2
  exit 1
}

: "${ASC_KEY_ID:?set ASC_KEY_ID (App Store Connect API key id)}"
: "${ASC_ISSUER_ID:?set ASC_ISSUER_ID (App Store Connect issuer id)}"
: "${ASC_KEY_PATH:?set ASC_KEY_PATH (path to your AuthKey_*.p8)}"

# xcodebuild requires an absolute path to an existing key file — resolve it
# now (relative to the current dir) and fail fast rather than after the
# multi-minute archive. Don't move the key while this is running.
ASC_KEY_PATH="$(cd "$(dirname "$ASC_KEY_PATH")" 2>/dev/null && pwd)/$(basename "$ASC_KEY_PATH")"
[ -f "$ASC_KEY_PATH" ] || { echo "✗ ASC_KEY_PATH not found: $ASC_KEY_PATH" >&2; exit 1; }

REPO="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO/frontend"

APPLE_TEAM_ID="${APPLE_TEAM_ID:?Set APPLE_TEAM_ID to your Apple Developer Team ID}"
BUILD_NUMBER="${BUILD_NUMBER:-$(date -u +%Y%m%d%H%M%S)}"
PROJ="ios/App/App.xcodeproj"
ARCHIVE="build/App.xcarchive"
EXPORT_DIR="build/export"
SPM_CACHE="${IOS_SPM_CACHE:-$HOME/Library/Caches/FullDNA-SPM}"
UPLOAD_LOG="${IOS_UPLOAD_LOG:-$HOME/.local/state/fulldna-ios-uploads.log}"
HEAD_SHA="$(git -C "$REPO" rev-parse --short=12 HEAD 2>/dev/null || echo unknown)"

if [ "$ALLOW_DIRTY" -eq 0 ] && [ "$UPLOAD_ONLY" -eq 0 ]; then
  if [ -n "$(git -C "$REPO" status --porcelain)" ]; then
    echo "✗ Working tree is dirty; commit first (or pass --allow-dirty) so TestFlight builds match a known commit" >&2
    exit 1
  fi
fi

if [ "$UPLOAD_ONLY" -eq 1 ]; then
  [ -d "$ARCHIVE" ] || { echo "✗ --upload-only requested but archive not found: $REPO/frontend/$ARCHIVE" >&2; exit 1; }
else
  [ -d "$REPO/frontend/node_modules/@capacitor/core" ] || {
    echo "✗ frontend/node_modules/@capacitor/core missing — run 'npm ci' in frontend/ first" >&2
    exit 1
  }
fi

# Verify Apple Distribution signing certificate & non-expired provisioning profiles upfront.
if [ "${IOS_SKIP_SIGNING_PREFLIGHT:-0}" != "1" ]; then
  if ! security find-identity -v -p codesigning 2>/dev/null | grep -q "Apple Distribution"; then
    echo "✗ No 'Apple Distribution' signing identity found in Keychain" >&2
    exit 1
  fi

  python3 - "$HOME" "FullDNA AppStore" "FullDNA FoodWidget AppStore" <<'PY'
import datetime, glob, os, plistlib, subprocess, sys

home = sys.argv[1]
required = sys.argv[2:]
dirs = [
    os.path.join(home, "Library/MobileDevice/Provisioning Profiles"),
    os.path.join(home, "Library/Developer/Xcode/UserData/Provisioning Profiles"),
]
now = datetime.datetime.now(datetime.timezone.utc)
found = {}
for d in dirs:
    for path in glob.glob(os.path.join(d, "*.mobileprovision")):
        p = subprocess.run(["security", "cms", "-D", "-i", path], capture_output=True)
        if p.returncode != 0:
            continue
        try:
            pl = plistlib.loads(p.stdout)
        except Exception:
            continue
        name = pl.get("Name")
        exp = pl.get("ExpirationDate")
        if not name or not isinstance(exp, datetime.datetime):
            continue
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=datetime.timezone.utc)
        if name not in found or exp > found[name]:
            found[name] = exp

missing = [n for n in required if n not in found]
if missing:
    print(f"✗ Missing provisioning profile(s): {', '.join(missing)}", file=sys.stderr)
    sys.exit(1)

expired = [f"{n} (expired {found[n].date()})" for n in required if found[n] <= now]
if expired:
    print(f"✗ Expired provisioning profile(s): {', '.join(expired)}", file=sys.stderr)
    sys.exit(1)

for n in required:
    days = (found[n] - now).days
    if days < 14:
        print(f"⚠ Provisioning profile '{n}' expires in {days} day(s) ({found[n].date()})", file=sys.stderr)
PY
fi

# Local TestFlight upload ledger: guard Apple's rolling ~24h upload limit.
if [ -f "$UPLOAD_LOG" ]; then
  if ! python3 - "$UPLOAD_LOG" "$HEAD_SHA" "$FORCE" "$UPLOAD_ONLY" <<'PY'
import datetime, sys

log_path, head_sha, force, upload_only = sys.argv[1], sys.argv[2], sys.argv[3] == "1", sys.argv[4] == "1"
now = datetime.datetime.now(datetime.timezone.utc)
cutoff = now - datetime.timedelta(hours=24)
recent = 0
same_sha_recent = None
with open(log_path, encoding="utf-8") as f:
    for line in f:
        parts = line.strip().split()
        if len(parts) < 3:
            continue
        try:
            ts = datetime.datetime.fromisoformat(parts[0].replace("Z", "+00:00"))
        except ValueError:
            continue
        if ts >= cutoff:
            recent += 1
            if parts[1] == head_sha and same_sha_recent is None:
                same_sha_recent = (parts[0], parts[2])

if recent >= 5:
    print(f"⚠ {recent} TestFlight upload(s) logged in the last 24h (Apple enforces a rolling ~24h cap).", file=sys.stderr)
if same_sha_recent and not force and not upload_only:
    print(
        f"✗ Commit {head_sha} was already uploaded at {same_sha_recent[0]} (build {same_sha_recent[1]}). "
        "Pass --force to upload the same commit again.",
        file=sys.stderr,
    )
    sys.exit(1)
PY
  then
    exit 1
  fi
fi

echo "▶ Release preflight OK (commit $HEAD_SHA, build $BUILD_NUMBER, team $APPLE_TEAM_ID)"
mkdir -p build "$SPM_CACHE"

# ── 2. Web build + Capacitor sync/copy + Xcode archive ─────────────────
if [ "$UPLOAD_ONLY" -eq 0 ]; then
  echo "▶ Type-checking frontend…"
  npx tsc --noEmit

  echo "▶ Building native web assets (VITE_NATIVE_BUILD=1)…"
  VITE_NATIVE_BUILD=1 npm run build

  # `cap sync ios` rewrites CapApp-SPM/Package.swift every run (busting Xcode's
  # SPM manifest cache). When installed @capacitor/* plugin set & @capacitor/ios
  # version already match CapApp-SPM/Package.swift, `cap copy ios` is sufficient.
  if python3 - "$REPO/frontend" <<'PY'
import json, os, re, sys

fe = sys.argv[1]
pkg_swift_path = os.path.join(fe, "ios/App/CapApp-SPM/Package.swift")
lock_path = os.path.join(fe, "package-lock.json")
pkg_path = os.path.join(fe, "package.json")
if not (os.path.isfile(pkg_swift_path) and os.path.isfile(lock_path) and os.path.isfile(pkg_path)):
    sys.exit(1)

swift_txt = open(pkg_swift_path, encoding="utf-8").read()
lock = json.load(open(lock_path, encoding="utf-8"))
pkg = json.load(open(pkg_path, encoding="utf-8"))

cap_ios_ver = (lock.get("packages", {}).get("node_modules/@capacitor/ios") or {}).get("version")
m = re.search(r'capacitor-swift-pm\.git",\s*exact:\s*"([^"]+)"', swift_txt)
if not cap_ios_ver or not m or m.group(1) != cap_ios_ver:
    sys.exit(1)

expected_paths = set()
for dep in pkg.get("dependencies", {}):
    if dep.startswith("@capacitor/") and dep not in ("@capacitor/cli", "@capacitor/core", "@capacitor/ios"):
        expected_paths.add(f"../../../node_modules/{dep}")

actual_paths = set(re.findall(r'path:\s*"(\.\./\.\./\.\./node_modules/@capacitor/[^"]+)"', swift_txt))
sys.exit(0 if expected_paths == actual_paths else 1)
PY
  then
    echo "▶ Copying web assets into iOS bundle (cap copy ios — SPM plugins unchanged)…"
    npx cap copy ios
  else
    echo "▶ Syncing Capacitor iOS plugins & web assets (cap sync ios)…"
    npx cap sync ios
  fi

  echo "▶ Verifying Release manual signing & iOS sources…"
  ruby "$REPO/scripts/set-manual-signing.rb"
  ruby "$REPO/scripts/sync-ios-sources.rb"

  echo "▶ Archiving (build $BUILD_NUMBER, team $APPLE_TEAM_ID, log: frontend/build/archive.log)…"
  rm -rf "$ARCHIVE" "$EXPORT_DIR"
  if ! xcodebuild \
    -quiet \
    -project "$PROJ" \
    -scheme App \
    -configuration Release \
    -destination 'generic/platform=iOS' \
    -clonedSourcePackagesDirPath "$SPM_CACHE" \
    -onlyUsePackageVersionsFromResolvedFile \
    -archivePath "$ARCHIVE" \
    CURRENT_PROJECT_VERSION="$BUILD_NUMBER" \
    archive > build/archive.log 2>&1; then
    echo "✗ xcodebuild archive failed (last 40 lines of frontend/build/archive.log):" >&2
    tail -n 40 build/archive.log >&2
    exit 1
  fi
else
  echo "▶ Skipping web build & archive (--upload-only reusing $ARCHIVE)…"
  rm -rf "$EXPORT_DIR"
fi

# ── 3. Export + upload to App Store Connect ────────────────────────────
echo "▶ Exporting + uploading to App Store Connect (log: frontend/build/export.log)…"
cat > build/ExportOptions.plist <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>method</key><string>app-store-connect</string>
  <key>destination</key><string>upload</string>
  <key>teamID</key><string>${APPLE_TEAM_ID}</string>
  <key>signingStyle</key><string>manual</string>
  <key>signingCertificate</key><string>Apple Distribution</string>
  <key>uploadSymbols</key><true/>
  <key>manageAppVersionAndBuildNumber</key><false/>
  <key>provisioningProfiles</key>
  <dict>
    <key>${IOS_BUNDLE_ID:-com.example.autome}</key><string>${IOS_APP_PROFILE:-Autome AppStore}</string>
    <key>${IOS_WIDGET_BUNDLE_ID:-com.example.autome.FoodWidget}</key><string>${IOS_WIDGET_PROFILE:-Autome FoodWidget AppStore}</string>
  </dict>
</dict>
</plist>
PLIST

if ! xcodebuild \
  -quiet \
  -exportArchive \
  -archivePath "$ARCHIVE" \
  -exportPath "$EXPORT_DIR" \
  -exportOptionsPlist build/ExportOptions.plist \
  -authenticationKeyPath "$ASC_KEY_PATH" \
  -authenticationKeyID "$ASC_KEY_ID" \
  -authenticationKeyIssuerID "$ASC_ISSUER_ID" > build/export.log 2>&1; then
  echo "✗ xcodebuild -exportArchive failed (last 40 lines of frontend/build/export.log):" >&2
  tail -n 40 build/export.log >&2
  echo "  Tip: if the archive succeeded, retry upload without rebuilding via: ./scripts/ios-release.sh --upload-only" >&2
  exit 1
fi

mkdir -p "$(dirname "$UPLOAD_LOG")"
printf '%s %s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$HEAD_SHA" "$BUILD_NUMBER" >> "$UPLOAD_LOG"

echo "✅ Build $BUILD_NUMBER (commit $HEAD_SHA) uploaded. It'll appear in App Store Connect →"
echo "   your app → TestFlight after a few minutes of processing."
