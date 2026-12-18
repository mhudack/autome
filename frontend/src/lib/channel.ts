/**
 * Where a visitor came from — for the waitlist funnel.
 *
 * First touch is kept in this browser for 90 days and never overwritten
 * inside that window; last touch is whatever the most recent visit carrying
 * campaign tags said. Both go with the waitlist form. Only campaign tags, an
 * invite code and the referring site's host — never a full referrer URL,
 * which can carry search terms or a path that says more than "came from
 * Google".
 */

const FIRST_KEY = 'hh.first_touch'
const LAST_KEY = 'hh.last_touch'
const FIRST_TTL_MS = 90 * 24 * 60 * 60 * 1000

export interface Channel {
  utm_source?: string
  utm_medium?: string
  utm_campaign?: string
  utm_term?: string
  utm_content?: string
  ref?: string
  invite_code?: string
  landing_referrer_host?: string
}

const UTM: (keyof Channel)[] = ['utm_source', 'utm_medium', 'utm_campaign', 'utm_term', 'utm_content', 'ref']

function clip(v: string | null): string | undefined {
  const s = (v ?? '').trim()
  return s ? s.slice(0, 120) : undefined
}

// An invite link's code, taken out of the address on load (HUD-56).
const VISIT_INVITE_KEY = 'hh.visit_invite'
let visitInviteMemo: string | undefined

/** Take `?invite=` (and the older `?code=`, on the public pages only — app
 *  pages and OAuth returns use `code` for other things) out of the address
 *  bar before anything else reads it, and keep it for this tab. The link
 *  people share is unchanged; the code just doesn't stay in the URL, where
 *  every later request, the history and analytics would carry it. Sign-in
 *  then sends it in a POST body (AuthContext.login). Call first thing. */
export function takeInviteFromAddress(): void {
  try {
    const url = new URL(window.location.href)
    const publicPage = url.pathname === '/' || url.pathname === '/waitlist'
    const keys = publicPage ? ['invite', 'code'] : ['invite']
    const found = keys.map(k => url.searchParams.get(k)).find(v => v && v.trim())
    if (!keys.some(k => url.searchParams.has(k))) return
    for (const k of keys) url.searchParams.delete(k)
    const code = clip(found ?? null)
    if (code) {
      visitInviteMemo = code
      try { sessionStorage.setItem(VISIT_INVITE_KEY, code) } catch { /* memo still has it */ }
    }
    history.replaceState(history.state, '', `${url.pathname}${url.search}${url.hash}`)
  } catch { /* leave the address as it was */ }
}

/** The code this tab's invite link carried, if any. */
export function visitInviteCode(): string | undefined {
  if (visitInviteMemo) return visitInviteMemo
  try { return sessionStorage.getItem(VISIT_INVITE_KEY) || undefined } catch { return undefined }
}

/** This visit's channel, from the URL and the referrer's host. */
function thisVisit(): Channel {
  const q = new URLSearchParams(window.location.search)
  const c: Channel = {}
  for (const p of UTM) {
    const v = clip(q.get(p))
    if (v) c[p] = v
  }
  const invite = visitInviteCode()
  if (invite) c.invite_code = invite
  if (document.referrer) {
    try {
      const host = new URL(document.referrer).host
      if (host && host !== window.location.host) c.landing_referrer_host = host
    } catch { /* not a URL */ }
  }
  return c
}

function read(key: string): (Channel & { at?: number }) | null {
  try {
    const raw = localStorage.getItem(key)
    return raw ? JSON.parse(raw) : null
  } catch {
    return null
  }
}

function strip(c: (Channel & { at?: number }) | null): Channel {
  if (!c) return {}
  const { at: _at, ...rest } = c
  return rest
}

/** Record this visit: first touch if there's none (or it's over 90 days
 *  old), last touch whenever the visit carries campaign tags or an invite.
 *  Safe to call on every landing and waitlist load. */
export function captureFirstTouch(): void {
  try {
    const visit = thisVisit()
    const first = read(FIRST_KEY)
    if (!first || !first.at || Date.now() - first.at > FIRST_TTL_MS) {
      localStorage.setItem(FIRST_KEY, JSON.stringify({ ...visit, at: Date.now() }))
    }
    if (Object.keys(visit).some(k => k !== 'landing_referrer_host')) {
      localStorage.setItem(LAST_KEY, JSON.stringify({ ...visit, at: Date.now() }))
    }
  } catch { /* storage unavailable: the form sends what this visit has */ }
}

/** First touch, or this visit's own channel if nothing was kept. */
export function readChannel(): Channel {
  const first = read(FIRST_KEY)
  return first ? strip(first) : thisVisit()
}

/** Last touch, or this visit's own channel if nothing was kept. */
export function readLastChannel(): Channel {
  const last = read(LAST_KEY)
  return last ? strip(last) : thisVisit()
}

/** The invite code to carry into sign-in: this visit's link first, then the
 *  most recent link that carried one, then first touch. The server only
 *  spends it for someone who isn't already allowed in. */
export function pendingInviteCode(): string | undefined {
  return thisVisit().invite_code || read(LAST_KEY)?.invite_code || read(FIRST_KEY)?.invite_code || undefined
}

/** Once someone is signed in, a stored invite has done its job (or wasn't
 *  needed); carrying it into every later sign-in would only ever produce an
 *  "invitation isn't valid" for a code that was already used. Attribution
 *  went with the waitlist form and the grant, so nothing is lost. */
export function forgetInviteCode(): void {
  visitInviteMemo = undefined
  try { sessionStorage.removeItem(VISIT_INVITE_KEY) } catch { /* ignore */ }
  for (const key of [FIRST_KEY, LAST_KEY]) {
    const c = read(key)
    if (c?.invite_code) {
      delete c.invite_code
      try { localStorage.setItem(key, JSON.stringify(c)) } catch { /* ignore */ }
    }
  }
}

// Joining the waitlist goes through Google first (HUD-54), so the page can't
// tell from its own address whether someone chose to join or was turned away
// at sign-in. The button that started it leaves a note for this tab.
const ENTRY_KEY = 'hh.waitlist_entry'

export function markWaitlistEntry(entry: 'landing' | 'waitlist'): void {
  try { sessionStorage.setItem(ENTRY_KEY, entry) } catch { /* ignore */ }
}

/** The note, without using it up (the app's sign-in sends it to the server,
 *  because its waitlist page opens in the system browser). */
export function peekWaitlistEntry(): 'landing' | 'waitlist' | null {
  try {
    const v = sessionStorage.getItem(ENTRY_KEY)
    return v === 'landing' || v === 'waitlist' ? v : null
  } catch { return null }
}

/** The note, read once. */
export function takeWaitlistEntry(): 'landing' | 'waitlist' | null {
  try {
    const v = sessionStorage.getItem(ENTRY_KEY)
    sessionStorage.removeItem(ENTRY_KEY)
    return v === 'landing' || v === 'waitlist' ? v : null
  } catch { return null }
}
