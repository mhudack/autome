// Local safety net for wiki block edits so flaky connections / app kills
// never lose typed text. Each unsaved block edit is kept synchronously in
// memory and mirrored to localStorage (persistent in the iOS WKWebView too)
// via a short coalesced write (plus immediate flush on hide/unload), cleared
// once the server confirms it, and re-sent when the connection returns. Also
// tracks a coarse save status for the editor header.

export type SaveStatus = 'saved' | 'saving' | 'offline' | 'error'

interface Draft {
  content: string
  title: string
  ts: number
}

const KEY = 'wiki_drafts_v1'
const STORAGE_FLUSH_MS = 150

function read(): Record<string, Draft> {
  try {
    return JSON.parse(localStorage.getItem(KEY) || '{}')
  } catch {
    return {}
  }
}
function writeNow(d: Record<string, Draft>) {
  try {
    localStorage.setItem(KEY, JSON.stringify(d))
  } catch {
    /* storage full / unavailable — in-memory copy still protects this session */
  }
}

let drafts = read()
let writeTimer: ReturnType<typeof setTimeout> | undefined
let storageDirty = false

export function flushDraftStorage() {
  if (writeTimer !== undefined) {
    clearTimeout(writeTimer)
    writeTimer = undefined
  }
  if (!storageDirty) return
  storageDirty = false
  writeNow(drafts)
}

function scheduleWrite() {
  storageDirty = true
  if (writeTimer !== undefined) clearTimeout(writeTimer)
  writeTimer = setTimeout(() => {
    writeTimer = undefined
    if (!storageDirty) return
    storageDirty = false
    writeNow(drafts)
  }, STORAGE_FLUSH_MS)
}

if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  window.addEventListener('pagehide', flushDraftStorage)
  window.addEventListener('beforeunload', flushDraftStorage)
}
if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'hidden') flushDraftStorage()
  })
}

// ─── status ───────────────────────────────────────────────────────
let status: SaveStatus = 'saved'
let inFlight = 0
let lastError = false
const listeners = new Set<(s: SaveStatus) => void>()

function recompute() {
  let next: SaveStatus
  const pending = Object.keys(drafts).length > 0
  if (!pending && inFlight === 0) next = 'saved'
  else if (typeof navigator !== 'undefined' && navigator.onLine === false) next = 'offline'
  else if (lastError && inFlight === 0) next = 'error'
  else next = 'saving'
  if (next !== status) {
    status = next
    listeners.forEach((l) => l(status))
  }
}

export function subscribeStatus(l: (s: SaveStatus) => void): () => void {
  listeners.add(l)
  l(status)
  return () => {
    listeners.delete(l)
  }
}

// ─── draft persistence ────────────────────────────────────────────
export function persistDraft(blockId: number, content: string, title: string) {
  const existing = drafts[blockId]
  if (existing && existing.content === content && existing.title === title) return
  drafts[blockId] = { content, title, ts: Date.now() }
  scheduleWrite()
  recompute()
}

export function peekDraft(blockId: number): Draft | undefined {
  return drafts[blockId]
}

export function allDrafts(): Array<{ id: number } & Draft> {
  return Object.entries(drafts).map(([id, d]) => ({ id: Number(id), ...d }))
}

/** Clear the persisted draft once saved — but only if it still matches what
 * was saved (the user may have typed more since the save fired). */
export function confirmSaved(blockId: number, savedContent: string) {
  const d = drafts[blockId]
  if (d && d.content === savedContent) {
    delete drafts[blockId]
    storageDirty = true
    if (Object.keys(drafts).length === 0) flushDraftStorage()
    else scheduleWrite()
  }
  recompute()
}

// ─── in-flight save accounting (drives the status label) ──────────
export function markSaving() {
  inFlight += 1
  lastError = false
  recompute()
}
export function markSettled() {
  inFlight = Math.max(0, inFlight - 1)
  recompute()
}
export function markError() {
  inFlight = Math.max(0, inFlight - 1)
  lastError = true
  recompute()
}
