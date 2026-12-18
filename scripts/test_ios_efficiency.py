#!/usr/bin/env python3
"""Unit & regression tests for HUD-538 iOS/TestFlight build pipeline,
Xcode project hygiene, and additive /api/food/summary goals field.

Run directly:
    .venv/bin/python scripts/test_ios_efficiency.py
"""
from __future__ import annotations

import contextlib
import datetime
import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

failures: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def _write_exe(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)


# ─── 1. Shell & Ruby script syntax + structure ───────────────────────


def test_script_syntax_and_guards():
    for sh in ("scripts/ios-release.sh", "scripts/ios-build-check.sh", "scripts/gen-ios-icons.sh"):
        p = subprocess.run(["bash", "-n", str(REPO_ROOT / sh)], capture_output=True, text=True)
        check(f"{sh} bash -n syntax ok", p.returncode == 0, p.stderr)

    # The .rb helpers only run on a Mac (xcodeproj gem). The dev box that runs
    # ship.sh's gate has no ruby: under ./scripts/test.sh that skips just the
    # syntax check, with a line saying so; run alone, a missing ruby fails.
    if shutil.which("ruby") is None and os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("  needs ruby for the .rb syntax check; run on a Mac")
    else:
        for rb in ("scripts/set-manual-signing.rb", "scripts/sync-ios-sources.rb", "scripts/add-widget-target.rb"):
            p = subprocess.run(["ruby", "-c", str(REPO_ROOT / rb)], capture_output=True, text=True)
            check(f"{rb} ruby -c syntax ok", p.returncode == 0, p.stderr)

    signing_rb = (REPO_ROOT / "scripts/set-manual-signing.rb").read_text(encoding="utf-8")
    check("set-manual-signing.rb pins Release only", "next unless c.name == 'Release'" in signing_rb)
    check("set-manual-signing.rb saves only when dirty", "if dirty" in signing_rb and "proj.save" in signing_rb)

    sync_rb = (REPO_ROOT / "scripts/sync-ios-sources.rb").read_text(encoding="utf-8")
    check("sync-ios-sources.rb saves only when dirty", "proj.save if dirty" in sync_rb)

    add_widget_rb = (REPO_ROOT / "scripts/add-widget-target.rb").read_text(encoding="utf-8")
    check("add-widget-target.rb uses group.com.example.autome",
          "group.com.example.autome" in add_widget_rb and "group.com.example.automea" not in add_widget_rb)

    gen_icons = (REPO_ROOT / "scripts/gen-ios-icons.sh").read_text(encoding="utf-8")
    check("gen-ios-icons.sh uses per-target temp files for parallel safety",
          'svg_tmp="$TMP/$tag.svg"' in gen_icons and 'png_tmp="$TMP/$tag.png"' in gen_icons)
    check("gen-ios-icons.sh runs renders in parallel and waits",
          'wait "$pid_icon" "$pid_light" "$pid_dark"' in gen_icons)


# ─── 2. scripts/ios-release.sh fail-fast & flags ─────────────────────


def test_ios_release_preflight_and_flags():
    rel = (REPO_ROOT / "scripts/ios-release.sh").read_text(encoding="utf-8")
    check("ios-release.sh uses UTC monotonic BUILD_NUMBER (YYYYMMDDHHMMSS)",
          "date -u +%Y%m%d%H%M%S" in rel)
    check("ios-release.sh runs tsc --noEmit before Vite build", "npx tsc --noEmit" in rel)
    check("ios-release.sh runs VITE_NATIVE_BUILD=1 npm run build", "VITE_NATIVE_BUILD=1 npm run build" in rel)
    check("ios-release.sh uses cap copy ios fast-path with cap sync fallback",
          "npx cap copy ios" in rel and "npx cap sync ios" in rel)
    check("ios-release.sh passes shared SPM cache + resolved pin flags",
          "-clonedSourcePackagesDirPath" in rel and "-onlyUsePackageVersionsFromResolvedFile" in rel)
    check("ios-release.sh sets manageAppVersionAndBuildNumber=false",
          "<key>manageAppVersionAndBuildNumber</key><false/>" in rel)
    check("ios-release.sh keeps uploadSymbols=true",
          "<key>uploadSymbols</key><true/>" in rel)
    check("ios-release.sh does NOT disable dSYM generation",
          "DEBUG_INFORMATION_FORMAT=dwarf" not in rel)

    # Behavioral: non-Darwin fails fast in <1s without needing ASC env vars or npm
    with tempfile.TemporaryDirectory() as d:
        fake_bin = Path(d)
        _write_exe(fake_bin / "uname", "#!/bin/sh\necho Linux\n")
        p = subprocess.run(
            ["bash", str(REPO_ROOT / "scripts/ios-release.sh")],
            capture_output=True, text=True,
            env={**os.environ, "PATH": f"{fake_bin}:{os.environ['PATH']}"},
        )
        check("ios-release.sh fails fast on non-macOS",
              p.returncode == 1 and "requires macOS" in p.stderr, p.stderr)

    # Behavioral: duplicate SHA upload blocked unless --force, and --upload-only requires archive
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        fake_bin = tmp / "bin"
        fake_bin.mkdir()
        _write_exe(fake_bin / "uname", "#!/bin/sh\necho Darwin\n")
        _write_exe(fake_bin / "xcodebuild", "#!/bin/sh\nexit 0\n")
        _write_exe(fake_bin / "ruby", "#!/bin/sh\nexit 0\n")
        key_file = tmp / "AuthKey_TEST.p8"
        key_file.write_text("dummy", encoding="utf-8")
        upload_log = tmp / "uploads.log"
        sha = subprocess.check_output(
            ["git", "-C", str(REPO_ROOT), "rev-parse", "--short=12", "HEAD"], text=True
        ).strip()
        now_iso = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        upload_log.write_text(f"{now_iso} {sha} 20261207120000\n", encoding="utf-8")

        base_env = {
            **os.environ,
            "PATH": f"{fake_bin}:{os.environ['PATH']}",
            "APPLE_TEAM_ID": "TEAMID1234",
            "ASC_KEY_ID": "TESTKEY123",
            "ASC_ISSUER_ID": "00000000-0000-0000-0000-000000000000",
            "ASC_KEY_PATH": str(key_file),
            "IOS_SKIP_SIGNING_PREFLIGHT": "1",
            "IOS_UPLOAD_LOG": str(upload_log),
        }

        # Duplicate SHA guard (with --allow-dirty in case worktree has uncommitted edits during test)
        p_dup = subprocess.run(
            ["bash", str(REPO_ROOT / "scripts/ios-release.sh"), "--allow-dirty"],
            capture_output=True, text=True, env=base_env,
        )
        check("ios-release.sh blocks duplicate SHA upload within 24h without --force",
              p_dup.returncode == 1 and "already uploaded" in p_dup.stderr, p_dup.stderr)

        # --upload-only missing archive guard
        p_uo = subprocess.run(
            ["bash", str(REPO_ROOT / "scripts/ios-release.sh"), "--upload-only"],
            capture_output=True, text=True, env=base_env,
        )
        check("ios-release.sh --upload-only fails fast when App.xcarchive is missing",
              p_uo.returncode == 1 and "archive not found" in p_uo.stderr, p_uo.stderr)


# ─── 3. scripts/ios-build-check.sh flags & stub cleanup ──────────────


def test_ios_build_check_flags():
    chk = (REPO_ROOT / "scripts/ios-build-check.sh").read_text(encoding="utf-8")
    check("ios-build-check.sh passes shared SPM cache + resolved pin flags",
          "-clonedSourcePackagesDirPath" in chk and "-onlyUsePackageVersionsFromResolvedFile" in chk)
    check("ios-build-check.sh skips dSYM only on throwaway compile check",
          "DEBUG_INFORMATION_FORMAT=dwarf" in chk and "CODE_SIGNING_ALLOWED=NO" in chk)
    check("ios-build-check.sh creates and traps temporary gitignored Capacitor stubs",
          "CREATED_STUBS=()" in chk and "trap cleanup_stubs EXIT" in chk)
    check("ios-build-check.sh checks frontend/node_modules/@capacitor/core upfront",
          "frontend/node_modules/@capacitor/core" in chk)


# ─── 4. Xcode project & shared scheme hygiene ────────────────────────


def test_xcode_project_and_scheme():
    scheme_path = REPO_ROOT / "frontend/ios/App/App.xcodeproj/xcshareddata/xcschemes/App.xcscheme"
    check("shared App.xcscheme exists", scheme_path.is_file())
    if scheme_path.is_file():
        root = ET.fromstring(scheme_path.read_text(encoding="utf-8"))
        ba = root.find("BuildAction")
        check("App.xcscheme enables parallelizeBuildables + buildImplicitDependencies",
              ba is not None and ba.attrib.get("parallelizeBuildables") == "YES"
              and ba.attrib.get("buildImplicitDependencies") == "YES")
        ids = {ref.attrib.get("BlueprintIdentifier") for ref in root.findall(".//BuildActionEntry/BuildableReference")}
        check("App.xcscheme builds both App and FoodWidget targets",
              "504EC3031FED79650016851F" in ids and "E1AF9566F432DAFD1EF44A2B" in ids, str(ids))
        aa = root.find("ArchiveAction")
        check("App.xcscheme archives Release configuration",
              aa is not None and aa.attrib.get("buildConfiguration") == "Release")

    pbx = (REPO_ROOT / "frontend/ios/App/App.xcodeproj/project.pbxproj").read_text(encoding="utf-8")
    check("project.pbxproj removed stale iPhoneOS18.0.sdk Foundation reference", "iPhoneOS18.0.sdk" not in pbx)
    check("project.pbxproj removed dead COCOAPODS flag", "COCOAPODS" not in pbx)
    check("project.pbxproj removed unused SWIFT_EMIT_LOC_STRINGS", "SWIFT_EMIT_LOC_STRINGS" not in pbx)
    check("project.pbxproj removed unused STRING_CATALOG_GENERATE_SYMBOLS",
          "STRING_CATALOG_GENERATE_SYMBOLS" not in pbx)
    check("project.pbxproj keeps dwarf-with-dsym on Release",
          'DEBUG_INFORMATION_FORMAT = "dwarf-with-dsym";' in pbx)
    check("project.pbxproj uses Automatic signing with no hardcoded Apple Team ID or private profiles",
          'PROVISIONING_PROFILE_SPECIFIER = "FullDNA AppStore";' not in pbx
          and 'PROVISIONING_PROFILE_SPECIFIER = "FullDNA FoodWidget AppStore";' not in pbx
          and 'DEVELOPMENT_TEAM = "";' in pbx
          and pbx.count("CODE_SIGN_STYLE = Automatic;") == 4)

    # Every .swift and .m file on disk in App/ and FoodWidget/ must be in PBXSourcesBuildPhase!
    for folder in ("App", "FoodWidget"):
        src_dir = REPO_ROOT / "frontend/ios/App" / folder
        on_disk = sorted(
            p.name for p in src_dir.iterdir()
            if p.is_file() and p.suffix in (".swift", ".m")
        )
        missing = [name for name in on_disk if f"/* {name} in Sources */" not in pbx]
        check(f"all {folder} Swift/ObjC sources are in project.pbxproj Sources phase",
              not missing, f"missing={missing}")

    check("NativeHttpPlugin.swift & BarcodeScannerPlugin.swift wired into project.pbxproj",
          "/* NativeHttpPlugin.swift in Sources */" in pbx
          and "/* BarcodeScannerPlugin.swift in Sources */" in pbx)


# ─── 5. Backend /api/food/summary additive goals field ───────────────


def test_food_summary_additive_goals():
    from backend.auth.dependencies import User
    from backend.routers import food as food_mod
    from backend.routers import food_reports as FR

    seen_uids: list = []

    def run_summary(goal_row, weight_kg):
        seen_uids.clear()

        class FakeConn:
            def execute(self, sql, params=()):
                if "FROM food_log" in sql:
                    return type("C", (), {"fetchall": lambda _s: []})()
                if "FROM food_goals" in sql:
                    seen_uids.append(params[0])
                    return type("C", (), {"fetchone": lambda _s: goal_row})()
                return type("C", (), {"fetchall": lambda _s: [], "fetchone": lambda _s: None})()

        @contextlib.contextmanager
        def fake_ctx():
            yield FakeConn()

        with mock.patch.object(food_mod, "get_db_context", fake_ctx), \
             mock.patch.object(FR, "_import_recorded", return_value={"2026-12-07": {"caffeine": False, "alcohol": False}}), \
             mock.patch.object(FR.NI, "imported_by_day", return_value={}), \
             mock.patch.object(FR, "_latest_weight_kg", return_value=weight_kg), \
             mock.patch.object(FR, "_day_goal", return_value={"adjusted_calorie_goal": 2350, "active_calories": 350, "total_calories": 2650}):
            return FR.get_daily_summary(
                log_date="2026-12-07",
                user=User(email="u@example.com", name="U", picture="", user_id=77),
            )

    # Configured goals + protein capped against body weight (80 kg * 2.2 = 176 g cap on 250 g stored)
    s1 = run_summary(
        {
            "calorie_goal": 2100, "protein_goal": 250, "carbs_goal": 240,
            "fat_goal": 60, "fiber_goal": 35, "activity_adjustment": True,
            "goal_mode": "activity", "calorie_deficit": 0,
        },
        weight_kg=80.0,
    )
    check("food /summary scopes food_goals by user_id", seen_uids == [77], str(seen_uids))
    check("food /summary includes additive goals with exact FoodGoalsDTO keys",
          s1.goals is not None
          and s1.goals["calorie_goal"] == 2100
          and s1.goals["adjusted_calorie_goal"] == 2350
          and s1.goals["protein_goal"] == 176  # capped at 80 * 2.2
          and s1.goals["carbs_goal"] == 240
          and s1.goals["fat_goal"] == 60
          and s1.goals["fiber_goal"] == 35
          and s1.goals["goal_mode"] == "activity"
          and s1.goals["calorie_deficit"] == 0,
          str(s1.goals))

    # Default goals when user has no food_goals row
    s2 = run_summary(None, weight_kg=None)
    check("food /summary falls back to /goals defaults when food_goals row missing",
          s2.goals is not None
          and s2.goals["calorie_goal"] == 2000
          and s2.goals["protein_goal"] == 150
          and s2.goals["carbs_goal"] == 250
          and s2.goals["fat_goal"] == 44
          and s2.goals["fiber_goal"] == 30,
          str(s2.goals))


def _run() -> int:
    for fn in (
        test_script_syntax_and_guards,
        test_ios_release_preflight_and_flags,
        test_ios_build_check_flags,
        test_xcode_project_and_scheme,
        test_food_summary_additive_goals,
    ):
        print(fn.__name__)
        fn()
    print(f"\n{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
