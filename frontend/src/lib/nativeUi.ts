import { IS_NATIVE } from './config'

/** Native-only viewport tweaks. Disables the pinch / double-tap / focus
 * zoom that WKWebView applies (especially when focusing inputs with
 * font-size < 16px), and enables `viewport-fit=cover` so the CSS
 * safe-area insets resolve to real values. Left untouched on the web so
 * pinch-zoom accessibility is preserved there. */
export function configureNativeViewport(): void {
  if (!IS_NATIVE) return
  const meta = document.querySelector('meta[name="viewport"]')
  if (meta) {
    meta.setAttribute(
      'content',
      'width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no, viewport-fit=cover',
    )
  }
}
