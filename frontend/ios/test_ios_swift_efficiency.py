#!/usr/bin/env python3
"""Structural and contract tests for HUD-538 native iOS Swift changes.

Verifies Capacitor plugin registration, NativeHttp SSRF/security invariants,
BarcodeScanner AVFoundation lifecycle, HealthKit ObjCExceptionBarrier and query
optimizations, LocationPlugin batching & synchronous logout wipe, and FoodWidget
actor coalescing / optional Codable decoding / refresh cadence.

Run directly: `python3 frontend/ios/test_ios_swift_efficiency.py`.
"""

import pathlib
import re
import sys

IOS_DIR = pathlib.Path(__file__).resolve().parent
APP_DIR = IOS_DIR / "App" / "App"
WIDGET_DIR = IOS_DIR / "App" / "FoodWidget"

failures: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


def strip_swift_comments_and_strings(src: str) -> str:
    """Remove Swift comments and string literals for balanced-delimiter checks."""
    out: list[str] = []
    i = 0
    n = len(src)
    block_depth = 0
    while i < n:
        ch = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if block_depth > 0:
            if ch == "/" and nxt == "*":
                block_depth += 1
                i += 2
            elif ch == "*" and nxt == "/":
                block_depth -= 1
                i += 2
            else:
                i += 1
            continue
        if ch == "/" and nxt == "/":
            while i < n and src[i] != "\n":
                i += 1
            continue
        if ch == "/" and nxt == "*":
            block_depth = 1
            i += 2
            continue
        if ch == '"':
            # Triple-quoted or single-quoted string; skip raw literal contents,
            # keeping interpolated expressions balanced conservatively.
            if src[i:i + 3] == '"""':
                i += 3
                while i < n and src[i:i + 3] != '"""':
                    if src[i] == "\\" and i + 1 < n:
                        i += 2
                    else:
                        i += 1
                i += 3
            else:
                i += 1
                while i < n and src[i] != '"':
                    if src[i] == "\\" and i + 1 < n:
                        if src[i + 1] == "(":
                            # Skip interpolation body matching parens
                            i += 2
                            pdepth = 1
                            while i < n and pdepth > 0:
                                if src[i] == "(":
                                    pdepth += 1
                                elif src[i] == ")":
                                    pdepth -= 1
                                elif src[i] == '"':
                                    i += 1
                                    while i < n and src[i] != '"':
                                        i += 2 if src[i] == "\\" else 1
                                i += 1
                        else:
                            i += 2
                    else:
                        i += 1
                i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def check_balanced(path: pathlib.Path) -> tuple[bool, str]:
    stripped = strip_swift_comments_and_strings(path.read_text())
    stack: list[str] = []
    pairs = {")": "(", "]": "[", "}": "{"}
    for ch in stripped:
        if ch in "([{":
            stack.append(ch)
        elif ch in ")]}":
            if not stack or stack[-1] != pairs[ch]:
                return False, f"unexpected {ch!r}"
            stack.pop()
    if stack:
        return False, f"unclosed {stack[-1]!r}"
    return True, ""


def extract_function_body(src: str, signature_pattern: str) -> str:
    m = re.search(signature_pattern, src)
    if not m:
        return ""
    brace_start = src.find("{", m.end())
    if brace_start < 0:
        return ""
    depth = 0
    for idx in range(brace_start, len(src)):
        if src[idx] == "{":
            depth += 1
        elif src[idx] == "}":
            depth -= 1
            if depth == 0:
                return src[brace_start:idx + 1]
    return ""


def run() -> None:
    main_vc = (APP_DIR / "MainViewController.swift").read_text()
    app_delegate = (APP_DIR / "AppDelegate.swift").read_text()
    native_http = (APP_DIR / "NativeHttpPlugin.swift").read_text()
    barcode = (APP_DIR / "BarcodeScannerPlugin.swift").read_text()
    healthkit = (APP_DIR / "HealthKitPlugin.swift").read_text()
    location = (APP_DIR / "LocationPlugin.swift").read_text()
    widget_model = (WIDGET_DIR / "FoodWidgetModel.swift").read_text()
    widget_ui = (WIDGET_DIR / "FoodWidget.swift").read_text()
    tide_widget = (WIDGET_DIR / "TideWidget.swift").read_text()

    # ── 0. Balanced delimiters on every touched Swift file ───────────────
    for path in [
        APP_DIR / "MainViewController.swift",
        APP_DIR / "NativeHttpPlugin.swift",
        APP_DIR / "BarcodeScannerPlugin.swift",
        APP_DIR / "HealthKitPlugin.swift",
        APP_DIR / "LocationPlugin.swift",
        WIDGET_DIR / "FoodWidgetModel.swift",
        WIDGET_DIR / "FoodWidget.swift",
    ]:
        ok, detail = check_balanced(path)
        check(f"{path.name} has balanced Swift delimiters", ok, detail)

    # ── 1. Bridge registration & preserved launch-nonce / ObjC barrier ───
    for plugin in [
        "HealthKitPlugin()",
        "WidgetBridgePlugin()",
        "LocationPlugin()",
        "NativeHttpPlugin()",
        "BarcodeScannerPlugin()",
    ]:
        check(
            f"MainViewController registers {plugin}",
            f"bridge?.registerPluginInstance({plugin})" in main_vc,
        )
    check(
        "AppDelegate preserves fulldna_launch_nonce",
        'forKey: "fulldna_launch_nonce"' in app_delegate,
    )
    check(
        "ObjCExceptionBarrier header and implementation exist",
        (APP_DIR / "ObjCExceptionBarrier.h").exists()
        and (APP_DIR / "ObjCExceptionBarrier.m").exists(),
    )

    # ── 2. NativeHttpPlugin contract & SSRF/security invariants ──────────
    check(
        "NativeHttpPlugin declares CAPBridgedPlugin with jsName NativeHttp",
        "@objc(NativeHttpPlugin)" in native_http
        and "CAPBridgedPlugin" in native_http
        and 'identifier = "NativeHttpPlugin"' in native_http
        and 'jsName = "NativeHttp"' in native_http,
    )
    check(
        "NativeHttpPlugin exposes request and abort methods",
        'CAPPluginMethod(name: "request"' in native_http
        and 'CAPPluginMethod(name: "abort"' in native_http
        and "@objc func request(_ call: CAPPluginCall)" in native_http
        and "@objc func abort(_ call: CAPPluginCall)" in native_http,
    )
    check(
        "NativeHttpPlugin allowlists https://example.com with /api prefix",
        'scheme == "https"' in native_http
        and 'AutomeAPIHost' in native_http
        and 'host == allowedHost' in native_http
        and 'hasPrefix("/api/")' in native_http
        and "url.standardized.path" in native_http
        and "components.user == nil" in native_http
        and "components.password == nil" in native_http
        and '".."' in native_http,
    )
    # Localhost must ONLY appear in executable code inside #if DEBUG ... #else
    debug_block = re.search(r"#if DEBUG([\s\S]*?)#else", native_http)
    non_debug_code = re.sub(
        r"//[^\n]*|/\*[\s\S]*?\*/",
        "",
        re.sub(r"#if DEBUG[\s\S]*?#endif", "", native_http),
    )
    check(
        "NativeHttpPlugin permits localhost ONLY inside #if DEBUG",
        debug_block is not None
        and "localhost" in debug_block.group(1)
        and "localhost" not in non_debug_code
        and "127.0.0.1" not in non_debug_code,
    )
    check(
        "NativeHttpPlugin enforces origin allowlist on HTTP redirects",
        "willPerformHTTPRedirection" in native_http
        and "NativeHttpPlugin.isAllowedURL(nextURL)" in native_http
        and "completionHandler(nil)" in native_http,
    )
    check(
        "NativeHttpPlugin uses ephemeral URLSession without cookies or disk cache",
        "URLSessionConfiguration.ephemeral" in native_http
        and "config.httpShouldSetCookies = false" in native_http
        and "config.httpCookieAcceptPolicy = .never" in native_http
        and "config.httpCookieStorage = nil" in native_http
        and "config.urlCache = nil" in native_http,
    )
    check(
        "NativeHttpPlugin caps response size at 16 MB while streaming",
        "16 * 1024 * 1024" in native_http
        and "expectedContentLength" in native_http
        and '"RESPONSE_TOO_LARGE"' in native_http,
    )
    check(
        "NativeHttpPlugin cancels non-text/binary/SSE responses before buffering with NON_TEXT_RESPONSE",
        "isNonTextMimeType(response.mimeType)" in native_http
        and '"image/"' in native_http
        and '"video/"' in native_http
        and '"audio/"' in native_http
        and '"application/pdf"' in native_http
        and '"application/zip"' in native_http
        and '"application/octet-stream"' in native_http
        and '"application/dicom"' in native_http
        and '"text/event-stream"' in native_http
        and '"NON_TEXT_RESPONSE"' in native_http,
    )
    check(
        "NativeHttpPlugin never logs request headers or Authorization tokens",
        re.search(r"\b(NSLog|CAPLog|print|os_log)\s*\(", native_http) is None,
    )
    check(
        "NativeHttpPlugin rejects CRLF headers and supports clean abort/deinit",
        "containsCRLF" in native_http
        and '"ABORTED"' in native_http
        and "invalidateAndCancel()" in native_http,
    )

    # ── 3. BarcodeScannerPlugin contract & AVFoundation lifecycle ────────
    check(
        "BarcodeScannerPlugin declares CAPBridgedPlugin with jsName BarcodeScanner",
        "@objc(BarcodeScannerPlugin)" in barcode
        and "CAPBridgedPlugin" in barcode
        and 'identifier = "BarcodeScannerPlugin"' in barcode
        and 'jsName = "BarcodeScanner"' in barcode
        and 'CAPPluginMethod(name: "scan"' in barcode,
    )
    check(
        "BarcodeScannerPlugin supports all 6 required barcode symbologies",
        all(sym in barcode for sym in [".ean13", ".ean8", ".upce", ".code128", ".code39", ".qr"])
        and "availableMetadataObjectTypes" in barcode,
    )
    check(
        "BarcodeScannerPlugin checks camera authorization and handles denial/cancel",
        "AVCaptureDevice.authorizationStatus(for: .video)" in barcode
        and "AVCaptureDevice.requestAccess(for: .video)" in barcode
        and '"PERMISSION_DENIED"' in barcode
        and '"cancelled": true' in barcode
        and '"code": code' in barcode
        and '"format": format' in barcode,
    )
    check(
        "BarcodeScannerPlugin provides Close button, Torch toggle, and background teardown",
        "handleCloseTap" in barcode
        and "handleTorchTap" in barcode
        and "device.hasTorch" in barcode
        and "sessionQueue.async" in barcode
        and "captureSession.stopRunning()" in barcode
        and "reticleLayer" in barcode,
    )

    # ── 4. HealthKitPlugin optimizations & ObjCExceptionBarrier ──────────
    check(
        "HealthKitPlugin preserves ObjCExceptionBarrier in guarded()",
        "try ObjCExceptionBarrier.perform(block)" in healthkit,
    )
    check(
        "HealthKitPlugin removed dead legacyCount query from queryStateOfMind",
        "legacyCount" not in healthkit,
    )
    sync_workouts_body = extract_function_body(healthkit, r"@objc func syncWorkouts\(")
    check(
        "HealthKitPlugin.syncWorkouts early-returns on empty workouts and scopes predicate",
        "guard !workouts.isEmpty" in sync_workouts_body
        and "allowedValues: batchIds" in sync_workouts_body
        and "HKSource.default()" in sync_workouts_body
        and 'guarded("reading workouts back"' in sync_workouts_body,
    )
    save_assess_body = extract_function_body(healthkit, r"@objc func saveAssessments\(")
    check(
        "HealthKitPlugin.saveAssessments scopes predicate to batchIds + HKSource.default() and guards execute/save",
        "allowedValues: batchIds" in save_assess_body
        and "HKSource.default()" in save_assess_body
        and 'guarded("reading assessments back"' in save_assess_body
        and 'guarded("saving assessments"' in save_assess_body,
    )
    # No DateFormatter() or ISO8601DateFormatter() outside HealthDateFormatters
    hk_without_formatters = re.sub(
        r"private enum HealthDateFormatters \{[\s\S]*?\n\}", "", healthkit
    )
    check(
        "HealthKitPlugin allocates zero per-sample DateFormatter/ISO8601DateFormatter instances",
        "DateFormatter()" not in hk_without_formatters
        and "ISO8601DateFormatter()" not in hk_without_formatters
        and "private static let lock = NSLock()" in healthkit,
    )
    sources_fn = extract_function_body(healthkit, r"private func sourcesCarryingFoodId\(")
    check(
        "HealthKitPlugin.sourcesCarryingFoodId uses HKSourceQuery + guarded + TaskGroup",
        "HKSourceQuery(" in sources_fn
        and "HKSampleQuery(" not in sources_fn
        and "withThrowingTaskGroup" in sources_fn
        and 'guarded("food id sources"' in sources_fn,
    )
    query_nut_fn = extract_function_body(healthkit, r"@objc func queryNutrition\(")
    check(
        "HealthKitPlugin.queryNutrition parallelizes statistics queries via withThrowingTaskGroup",
        "withThrowingTaskGroup(of: [NutritionDayPoint].self)" in query_nut_fn
        and "for try await points in group" in query_nut_fn,
    )

    # ── 5. LocationPlugin optimizations & synchronous clearSession ───────
    set_session_fn = extract_function_body(location, r"@objc func setSession\(")
    check(
        "LocationPlugin.setSession guards flush behind changed check",
        "let changed =" in set_session_fn
        and "if changed {" in set_session_fn
        and "LocationPlugin.tokenKey" in set_session_fn
        and "LocationPlugin.originKey" in set_session_fn,
    )
    clear_session_fn = extract_function_body(location, r"@objc func clearSession\(")
    check(
        "LocationPlugin.clearSession synchronously wipes queue file on queueIO",
        "self.queueIO.sync { try? FileManager.default.removeItem(at: self.queueURL) }"
        in clear_session_fn,
    )
    check(
        "LocationPlugin caches queueURL and reuses single locked UTC ISO8601DateFormatter",
        "private static let cachedQueueURL: URL =" in location
        and "private var queueURL: URL { LocationPlugin.cachedQueueURL }" in location
        and "private static let isoLock = NSLock()" in location
        and "private static let isoFormatter: ISO8601DateFormatter =" in location
        and location.count("ISO8601DateFormatter()") == 1,
    )
    did_update_fn = extract_function_body(location, r"didUpdateLocations locations: \[CLLocation\]\)")
    did_visit_fn = extract_function_body(location, r"didVisit visit: CLVisit\)")
    check(
        "LocationPlugin batches didUpdateLocations and didVisit into single disk RMW",
        "appendBatch(" in did_update_fn
        and "appendBatch(" in did_visit_fn
        and "func appendFix(" not in location
        and "func appendVisit(" not in location,
    )

    # ── 6. FoodWidgetModel & FoodWidget efficiency + backward compat ─────
    memo_body = extract_function_body(widget_model, r"actor WidgetMemo<")
    check(
        "WidgetMemo coalesces concurrent calls via inFlight Task and supports shouldCache",
        "private var inFlight: Task<Value, Never>?" in memo_body
        and "if let task = inFlight { return await task.value }" in memo_body
        and "if shouldCache(fresh)" in memo_body,
    )
    check(
        "FoodWidgetAPI and RecoveryWidgetAPI never cache .error entries",
        "WidgetMemo<FoodEntry>(shouldCache: { $0.status == .ok })" in widget_model
        and "WidgetMemo<RecoveryEntry>(shouldCache: { $0.status == .ok })" in widget_model,
    )
    check(
        "TideWidget.swift stays compatible with WidgetMemo default shouldCache",
        "WidgetMemo<TideEntry>(ttl: 300)" in tide_widget
        and "shouldCache: @escaping @Sendable (Value) -> Bool = { _ in true }" in widget_model,
    )
    check(
        "FoodSummaryDTO decodes additive goals as strictly optional with 24h App Group cache fallback",
        "let goals: FoodGoalsDTO?" in widget_model
        and "goalsCacheTTL: TimeInterval = 24 * 60 * 60" in widget_model
        and "cachedGoalsKey" in widget_model
        and "SHA256.hash" in widget_model
        and "removeObject(forKey: WidgetConstants.cachedGoalsKey)" in widget_model,
    )
    recovery_provider = extract_function_body(widget_ui, r"struct RecoveryProvider: TimelineProvider")
    food_provider = extract_function_body(widget_ui, r"struct FoodProvider: TimelineProvider")
    check(
        "RecoveryWidget refreshes every 3 hours (180 min) while FoodWidget stays at 30 min",
        "static let refreshMinutes = 30" in widget_model
        and "static let recoveryRefreshMinutes = 180" in widget_model
        and "WidgetConstants.recoveryRefreshMinutes" in recovery_provider
        and "WidgetConstants.refreshMinutes" in food_provider,
    )

    print()
    if failures:
        print(f"FAILED ({len(failures)}): {', '.join(failures)}")
        sys.exit(1)
    print("All iOS Swift efficiency & contract checks passed.")


if __name__ == "__main__":
    run()
