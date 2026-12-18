import Capacitor

/// Custom bridge view controller. Capacitor only auto-registers plugins
/// that ship as Swift packages (listed in capacitor.config.json); a plugin
/// defined locally in the app target must be registered by hand here.
class MainViewController: CAPBridgeViewController {
    override open func capacitorDidLoad() {
        bridge?.registerPluginInstance(HealthKitPlugin())
        bridge?.registerPluginInstance(WidgetBridgePlugin())
        // Registration is also what resumes location capture after a
        // background relaunch — LocationPlugin.load() restarts monitoring
        // from its persisted flag without the webview being involved.
        bridge?.registerPluginInstance(LocationPlugin())
        bridge?.registerPluginInstance(NativeHttpPlugin())
        bridge?.registerPluginInstance(BarcodeScannerPlugin())
    }
}
