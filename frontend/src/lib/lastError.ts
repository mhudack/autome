/**
 * Remember the last unhandled error, so it can be read back off the device.
 *
 * Written after a crash report that could not be acted on. "The app crashes
 * when I turn it off" has two completely different causes — a native crash
 * (the process dies; only a crash log names it) and an unhandled JavaScript
 * error (React unmounts, the webview goes blank, and a person reasonably
 * calls that a crash) — and from the outside they look identical.
 *
 * This tells them apart. If something is recorded here, it was JavaScript and
 * this is the stack. If the app died and nothing is here, it was native and
 * the crash log is the only thing that will say where.
 *
 * localStorage rather than Preferences on purpose: an error handler has to
 * finish its work synchronously, because whatever comes next may be the thing
 * that tears the page down.
 */

const KEY = 'last_unhandled_error'

export interface RecordedError {
  at: string
  message: string
  stack?: string
  source?: string
}

export function installErrorRecorder(): void {
  const record = (message: string, stack?: string, source?: string) => {
    try {
      const entry: RecordedError = {
        at: new Date().toISOString(),
        message: String(message).slice(0, 500),
        stack: stack?.slice(0, 2000),
        source,
      }
      localStorage.setItem(KEY, JSON.stringify(entry))
    } catch {
      // Storage full or disabled. Nothing useful left to do from in here.
    }
  }

  window.addEventListener('error', (e) => {
    record(e.message || 'error', e.error?.stack,
           e.filename ? `${e.filename}:${e.lineno}:${e.colno}` : undefined)
  })

  window.addEventListener('unhandledrejection', (e) => {
    const r: unknown = e.reason
    record(r instanceof Error ? r.message : String(r),
           r instanceof Error ? r.stack : undefined,
           'unhandled promise rejection')
  })
}

export function lastError(): RecordedError | null {
  try {
    const raw = localStorage.getItem(KEY)
    return raw ? (JSON.parse(raw) as RecordedError) : null
  } catch {
    return null
  }
}

export function clearLastError(): void {
  try {
    localStorage.removeItem(KEY)
  } catch {
    // Nothing to do.
  }
}
