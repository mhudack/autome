/** Native (Capacitor) builds run from a `capacitor://localhost` origin with
 * the native bridge attached to `window.Capacitor`, so relative `/api/...`
 * calls have to be pointed at the deployed backend. Reading the injected bridge
 * directly avoids bundling `@capacitor/core` into the web entry chunk. */
type NativeCap = { isNativePlatform?: () => boolean }
const cap = typeof window !== 'undefined' ? (window as { Capacitor?: NativeCap }).Capacitor : undefined
export const IS_NATIVE = Boolean(cap?.isNativePlatform?.())

export const API_ORIGIN = IS_NATIVE ? ((import.meta.env.VITE_API_ORIGIN as string | undefined) || 'https://example.com') : ''

/** Absolutise a server-relative path for contexts that never pass through
 * `window.fetch` — `<img src>`, `<a href>`, `<video src>`. Those resolve
 * against the page origin, which on native is `capacitor://localhost`
 * (the bundled assets), so a bare `/wiki-images/x.png` 404s in the app
 * while working fine on the web. No-op on the web. */
export function assetUrl(path: string): string {
  if (!IS_NATIVE) return path
  return path.startsWith('/') ? API_ORIGIN + path : path
}
