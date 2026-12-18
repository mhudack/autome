/** Which links in the wiki become an inline player or document preview
 *  (HUD-562). Borrowed from Auneme's lib/media.ts, minus Vimeo and Loom.
 *
 *  The link is never framed as written. It's parsed, its id checked against
 *  a tight pattern, and a fresh embed URL built on one of two hosts —
 *  www.youtube-nocookie.com and docs.google.com, the only frame-src the CSP
 *  in the Caddyfile allows. Anything that doesn't parse stays a plain link.
 */

export interface EmbedInfo {
  provider: 'youtube' | 'google_slides' | 'google_docs' | 'google_sheets'
  embedUrl: string
  label: string
}

function parseYouTubeStartSeconds(raw: string | null): number | null {
  if (!raw) return null
  const s = raw.trim().toLowerCase()
  if (/^\d+$/.test(s)) {
    const n = Number(s)
    return n > 0 ? n : null
  }
  const m = /^(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s?)?$/.exec(s)
  if (!m) return null
  const secs = Number(m[1] || 0) * 3600 + Number(m[2] || 0) * 60 + Number(m[3] || 0)
  return secs > 0 ? secs : null
}

function buildYouTubeEmbedUrl(id: string, parsed: URL): string {
  const start = parseYouTubeStartSeconds(parsed.searchParams.get('t') ?? parsed.searchParams.get('start'))
  return start
    ? `https://www.youtube-nocookie.com/embed/${id}?start=${start}`
    : `https://www.youtube-nocookie.com/embed/${id}`
}

/** Only the `#slide=` jump carries over; autoplay options don't. */
function buildGoogleSlidesQuery(parsed: URL): string {
  return parsed.hash && /^#slide=id\.[A-Za-z0-9_.-]{1,80}$/.test(parsed.hash) ? parsed.hash : ''
}

function parseGoogleWorkspaceEmbed(parsed: URL, parts: string[]): EmbedInfo | null {
  const kind = parts[0]
  if (kind !== 'presentation' && kind !== 'document' && kind !== 'spreadsheets') return null

  // Handle optional Google multi-account prefix: /<kind>/u/0/d/...
  let idx = 1
  if (parts[idx] === 'u' && parts[idx + 1] && /^\d+$/.test(parts[idx + 1])) {
    idx += 2
  }
  if (parts[idx] !== 'd') return null

  if (kind === 'presentation') {
    const qs = buildGoogleSlidesQuery(parsed)
    // Published-to-web: /presentation/d/e/<2PACX-...>/(pub|pubembed|embed)
    if (parts[idx + 1] === 'e' && parts[idx + 2] && /^[A-Za-z0-9_-]{20,160}$/.test(parts[idx + 2])) {
      const pubId = parts[idx + 2]
      const action = (parts[idx + 3] || 'pubembed').toLowerCase()
      if (!['pub', 'pubembed', 'embed'].includes(action)) return null
      return {
        provider: 'google_slides',
        embedUrl: `https://docs.google.com/presentation/d/e/${pubId}/pubembed${qs}`,
        label: 'Google Slides',
      }
    }
    const deckId = parts[idx + 1]
    if (deckId && deckId !== 'e' && /^[A-Za-z0-9_-]{15,120}$/.test(deckId)) {
      const action = (parts[idx + 2] || 'embed').toLowerCase()
      if (!['edit', 'present', 'preview', 'embed', 'view', 'copy', 'pub', 'pubembed'].includes(action)) {
        return null
      }
      return {
        provider: 'google_slides',
        embedUrl: `https://docs.google.com/presentation/d/${deckId}/embed${qs}`,
        label: 'Google Slides',
      }
    }
    return null
  }

  if (kind === 'document') {
    const tabParam = parsed.searchParams.get('tab')
    const safeTab = tabParam && /^[A-Za-z0-9._-]{1,40}$/.test(tabParam) ? tabParam : null
    const headingHash =
      parsed.hash && /^#heading=h\.[A-Za-z0-9_.-]{1,80}$/.test(parsed.hash) ? parsed.hash : ''

    // Published-to-web: /document/d/e/<2PACX-...>/pub
    if (parts[idx + 1] === 'e' && parts[idx + 2] && /^[A-Za-z0-9_-]{20,160}$/.test(parts[idx + 2])) {
      const pubId = parts[idx + 2]
      const action = (parts[idx + 3] || 'pub').toLowerCase()
      if (!['pub', 'pubembed', 'embed'].includes(action)) return null
      return {
        provider: 'google_docs',
        embedUrl: `https://docs.google.com/document/d/e/${pubId}/pub?embedded=true${headingHash}`,
        label: 'Google Doc',
      }
    }

    // Standard doc: /document/d/<DOC_ID>/(edit|view|preview|pub|copy|mobilebasic)
    const docId = parts[idx + 1]
    if (docId && docId !== 'e' && /^[A-Za-z0-9_-]{15,120}$/.test(docId)) {
      const action = (parts[idx + 2] || 'preview').toLowerCase()
      if (!['edit', 'view', 'preview', 'pub', 'copy', 'mobilebasic'].includes(action)) return null
      const qs = safeTab ? `?tab=${encodeURIComponent(safeTab)}` : ''
      return {
        provider: 'google_docs',
        embedUrl: `https://docs.google.com/document/d/${docId}/preview${qs}${headingHash}`,
        label: 'Google Doc',
      }
    }
    return null
  }

  // kind === 'spreadsheets'
  const rawGid =
    parsed.searchParams.get('gid') ??
    (/^#gid=(\d{1,20})$/.exec(parsed.hash)?.[1] ?? null)
  const safeGid = rawGid && /^\d{1,20}$/.test(rawGid) ? rawGid : null

  // Published-to-web: /spreadsheets/d/e/<2PACX-...>/(pubhtml|pub)
  if (parts[idx + 1] === 'e' && parts[idx + 2] && /^[A-Za-z0-9_-]{20,160}$/.test(parts[idx + 2])) {
    const pubId = parts[idx + 2]
    const action = (parts[idx + 3] || 'pubhtml').toLowerCase()
    if (!['pubhtml', 'pub', 'embed'].includes(action)) return null
    const sp = new URLSearchParams()
    if (safeGid) sp.set('gid', safeGid)
    if (parsed.searchParams.get('single') === 'true') sp.set('single', 'true')
    sp.set('widget', 'true')
    sp.set('headers', 'false')
    return {
      provider: 'google_sheets',
      embedUrl: `https://docs.google.com/spreadsheets/d/e/${pubId}/pubhtml?${sp.toString()}`,
      label: 'Google Sheet',
    }
  }

  // Standard sheet: /spreadsheets/d/<SHEET_ID>/(edit|view|preview|htmlview|copy|pubhtml)
  const sheetId = parts[idx + 1]
  if (sheetId && sheetId !== 'e' && /^[A-Za-z0-9_-]{15,120}$/.test(sheetId)) {
    const action = (parts[idx + 2] || 'preview').toLowerCase()
    if (!['edit', 'view', 'preview', 'htmlview', 'copy', 'pubhtml', 'pub'].includes(action)) return null
    const gidHash = safeGid ? `#gid=${safeGid}` : ''
    return {
      provider: 'google_sheets',
      embedUrl: `https://docs.google.com/spreadsheets/d/${sheetId}/preview${gidHash}`,
      label: 'Google Sheet',
    }
  }

  return null
}

/** The embed for a YouTube or Google Docs/Sheets/Slides link, or null. */
export function parseEmbed(rawUrl: string | undefined | null): EmbedInfo | null {
  const trimmed = (rawUrl || '').trim()
  if (!trimmed || !/^https:\/\//i.test(trimmed)) return null
  let parsed: URL
  try {
    parsed = new URL(trimmed)
  } catch {
    return null
  }
  if (parsed.username || parsed.password || parsed.port) return null
  const host = parsed.hostname.toLowerCase().replace(/^www\./, '')
  const parts = parsed.pathname.split('/').filter(Boolean)

  // youtu.be/ID, youtube.com/watch?v=ID, /shorts/ID, /embed/ID, /live/ID
  let id = ''
  if (host === 'youtu.be') id = parts[0] ?? ''
  else if (host === 'youtube.com' || host === 'm.youtube.com' || host === 'youtube-nocookie.com') {
    if (parts[0] === 'watch') id = parsed.searchParams.get('v') ?? ''
    else if (['embed', 'shorts', 'live'].includes(parts[0] ?? '') && parts[1]) id = parts[1]
  }
  if (/^[A-Za-z0-9_-]{11}$/.test(id)) {
    return { provider: 'youtube', embedUrl: buildYouTubeEmbedUrl(id, parsed), label: 'YouTube video' }
  }

  if (host === 'docs.google.com') return parseGoogleWorkspaceEmbed(parsed, parts)
  return null
}

/** The embed for text that is nothing but one link (`url` or `<url>`), or
 *  null. A link inside a sentence stays a link: a frame would split it. */
export function standaloneEmbed(text: string | undefined | null): EmbedInfo | null {
  const t = (text || '').trim().replace(/^<(.*)>$/, '$1')
  return /\s/.test(t) ? null : parseEmbed(t)
}

/** True when a link's visible text is the URL itself, not words someone
 *  chose. Only those embed: `[the talk](youtube…)` stays a link. */
export function isBareLinkText(href: string, text: string): boolean {
  const t = (text || '').trim().replace(/\/+$/, '')
  if (!t) return true
  const h = href.trim().replace(/\/+$/, '')
  return t === h || t === h.replace(/^https?:\/\//i, '') || t === h.replace(/^https?:\/\/www\./i, '')
}


/** The URL as the editor stores it inside `<…>`: whitespace, angle brackets
 *  and markdown punctuation escaped, so nothing can end the autolink early or
 *  read back as a wikilink or image. Video and document ids never use them. */
export function escapeEmbedUrl(url: string): string {
  return url.trim().replace(/[\s<>[\]()`\\]/g, (c) => '%' + c.charCodeAt(0).toString(16).toUpperCase().padStart(2, '0'))
}
