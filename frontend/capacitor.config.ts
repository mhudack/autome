import type { CapacitorConfig } from '@capacitor/cli'

const config: CapacitorConfig = {
  appId: 'com.example.autome',
  appName: 'Autome',
  webDir: 'dist',
  ios: {
    // Let the webview extend under the status bar / home indicator; the
    // CSS safe-area insets (env(safe-area-inset-*)) handle spacing so the
    // header background fills the notch. 'always' would double-inset.
    contentInset: 'never',
    // Sets WKWebView.isInspectable, which iOS 16.4+ otherwise leaves OFF
    // for Release builds — so without this a TestFlight build is invisible
    // to Safari's Web Inspector and JS errors can only be guessed at.
    // Attach with: iPhone Settings → Safari → Advanced → Web Inspector on,
    // plug into the Mac, then Safari → Develop → <device> → Autome.
    webContentsDebuggingEnabled: true,
  },
}

export default config
