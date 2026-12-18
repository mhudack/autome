import Capacitor
import Foundation
import WidgetKit

/// Bridges the Capacitor webview and the FoodWidget extension. The webview
/// owns auth (a bearer JWT) and the backend origin; it writes them into the
/// shared App Group container so the widget's TimelineProvider can make its
/// own authenticated API calls. Also exposes a manual timeline reload so the
/// widget updates the instant the user logs food, rather than waiting for
/// WidgetKit's refresh budget.
///
/// Registered by hand in MainViewController (local plugins aren't
/// auto-discovered the way SPM plugins are).
@objc(WidgetBridgePlugin)
public class WidgetBridgePlugin: CAPPlugin, CAPBridgedPlugin {
    public let identifier = "WidgetBridgePlugin"
    public let jsName = "WidgetBridge"
    public let pluginMethods: [CAPPluginMethod] = [
        CAPPluginMethod(name: "setSession", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "clearSession", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "reload", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "getLaunchNonce", returnType: CAPPluginReturnPromise)
    ]

    // Must match the App Group on both the app and widget targets, and the
    // suite/keys read by FoodWidget (see WidgetShared.swift).
    static let appGroup = "group.com.example.autome"
    static let tokenKey = "auth_token"
    static let originKey = "api_origin"

    private var sharedDefaults: UserDefaults? {
        UserDefaults(suiteName: WidgetBridgePlugin.appGroup)
    }

    @objc func setSession(_ call: CAPPluginCall) {
        guard let token = call.getString("token") else {
            call.reject("token is required")
            return
        }
        let origin = call.getString("apiOrigin") ?? (Bundle.main.object(forInfoDictionaryKey: "AutomeAPIOrigin") as? String) ?? "https://example.com"
        let defaults = sharedDefaults
        // The webview calls this on every boot and token refresh. A reload
        // spends WidgetKit's daily refresh budget and wakes the extension for
        // a network fetch, so only reload when the widget's credentials
        // actually changed (HUD-406 M3). Food logging still reloads through
        // reload().
        let changed = defaults?.string(forKey: WidgetBridgePlugin.tokenKey) != token
            || defaults?.string(forKey: WidgetBridgePlugin.originKey) != origin
        defaults?.set(token, forKey: WidgetBridgePlugin.tokenKey)
        defaults?.set(origin, forKey: WidgetBridgePlugin.originKey)
        if changed { reloadTimelines() }
        call.resolve()
    }

    @objc func clearSession(_ call: CAPPluginCall) {
        let defaults = sharedDefaults
        defaults?.removeObject(forKey: WidgetBridgePlugin.tokenKey)
        defaults?.removeObject(forKey: WidgetBridgePlugin.originKey)
        reloadTimelines()
        call.resolve()
    }

    @objc func reload(_ call: CAPPluginCall) {
        reloadTimelines()
        call.resolve()
    }

    /// Returns the nonce stamped at the most recent native process launch
    /// (see AppDelegate). The webview's deep-link handler uses it to tell a
    /// genuine launch from a webview reload that would replay a stale launch
    /// URL (HUD-13).
    @objc func getLaunchNonce(_ call: CAPPluginCall) {
        call.resolve(["nonce": UserDefaults.standard.string(forKey: "fulldna_launch_nonce") ?? ""])
    }

    private func reloadTimelines() {
        if #available(iOS 14.0, *) {
            WidgetCenter.shared.reloadAllTimelines()
        }
    }
}
