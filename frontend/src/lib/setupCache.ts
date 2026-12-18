/**
 * The setup wizard's per-browser cache (`hh.setup-steps`, HUD-143): what
 * may be written and read back. No imports, so frontend/test_setup_glp1.py
 * can compile this file alone and run it under node.
 *
 * A private step (one whose presence says something about the person's
 * health) is never written, and dropped on read if an older copy has one:
 * no question left in localStorage, and no cached row that can only say yes.
 * Notes, live status lines, panels, in-progress states, and handlers are this
 * moment's, not the next visit's, so they aren't kept either.
 */

export interface CacheableStep {
  key: string
  state?: 'done' | 'in_progress' | 'todo'
  private?: boolean
  status?: string
  note?: string
  busy?: boolean
  panel?: unknown
  dismiss?: { label: string; onClick?: () => void }
  action?: { label: string; to: string; onClick?: () => void }
}

/** The dashboard's "Connect your AI" step: MCP connector is the required step
 *  (Claude, Claude Code, ChatGPT, or Codex), while in-app Claude sign-in is
 *  optional so ChatGPT/Codex users aren't blocked. */
export function aiSetupStep(signedIn: boolean, granted: boolean, answered = false) {
  return {
    // `answered`: an account that already got its first AI answer in the app
    // before MCP tracking stays done (nobody set up is sent back).
    state: granted || answered ? 'done' as const : 'todo' as const,
    subitems: [
      { label: 'Connect your AI app (MCP)', done: granted },
      { label: 'In-app Claude (optional)', done: signedIn, optional: true },
    ],
  }
}

/** The JSON to keep for these steps. */
export function serializeSetupSteps<T extends CacheableStep>(steps: T[]): string {
  return JSON.stringify(steps
    .filter(s => !s.private)
    .map(({ status: _s, note: _n, busy: _b, dismiss: _d, panel: _p, ...st }) => ({
      ...st,
      ...(st.state === 'in_progress' ? { state: 'todo' as const } : {}),
      action: st.action && { label: st.action.label, to: st.action.to },
    })))
}

/** Steps read back from the cache; null when there are none or it's unreadable. */
export function parseSetupSteps<T extends CacheableStep>(raw: string | null): T[] | null {
  if (!raw) return null
  try {
    const v = JSON.parse(raw)
    return Array.isArray(v) ? (v as T[]).filter(s => !!s && typeof s === 'object' && !s.private) : null
  } catch {
    return null
  }
}
