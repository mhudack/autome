/** URL rules for every ReactMarkdown in the app.
 *
 *  Markdown we render isn't all written by the person reading it: assistant
 *  replies quote food names from a crowd-sourced database and text from lab
 *  PDFs, and part of the wiki is written by the AI. An image in markdown is
 *  fetched with no click, and the web CSP allows images from any https host
 *  (the iOS app has no CSP at all), so an image URL is a way to carry data
 *  out. A link is the same with one click, and a `javascript:` link is worse.
 *
 *  So: links keep only the schemes we use, and images load only from our own
 *  /wiki-images/ store. Both are decided by parsing the URL the way the
 *  browser will, not by looking at how the string starts — `/\evil.com/x`
 *  starts with a slash and points at evil.com. */

const LINK_SCHEMES = new Set(['http:', 'https:', 'mailto:', 'ftp:', 'wiki-typed:'])

function base(): string {
  return typeof window !== 'undefined' ? window.location.origin : 'https://example.com'
}

/** For `urlTransform`: the URL unchanged if it's allowed, '' if not. */
export function safeUrlTransform(url: string): string {
  const u = (url ?? '').trim()
  if (!u) return ''
  if (u.startsWith('#')) return u
  const scheme = /^([a-z][a-z0-9+.-]*):/i.exec(u)
  if (scheme) return LINK_SCHEMES.has(scheme[1].toLowerCase() + ':') ? u : ''
  try {
    return new URL(u, base()).origin === new URL(base()).origin ? u : ''
  } catch {
    return ''
  }
}

/** The path of one of the person's own wiki images, or null for anything
 *  else. Only this path is ever fetched by an image in markdown. */
export function ownImagePath(src: string | undefined | null): string | null {
  if (!src) return null
  try {
    const parsed = new URL(src, base())
    if (parsed.origin !== new URL(base()).origin) return null
    return parsed.pathname.startsWith('/wiki-images/') ? parsed.pathname + parsed.search : null
  } catch {
    return null
  }
}

/** The target of a `wiki-typed:` link, or null if its escapes don't decode.
 *  Markdown isn't all typed by the reader, and a throw during render takes
 *  the whole page down, including the line that would need fixing. */
export function wikiTypedTarget(href: string): string | null {
  try {
    return decodeURIComponent(href.slice('wiki-typed:'.length))
  } catch {
    return null
  }
}
