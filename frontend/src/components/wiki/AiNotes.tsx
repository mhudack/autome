import { lazy, Suspense, useState } from 'react'
import { useDeleteAiNote, useEditAiNote, useSetAiNotes, type AiNoteItem, type WikiPage } from '../../hooks/useWiki'
import { CLAUDE_SLUG, type AgentTreatment, type DiaryAgent, type DiaryEntry } from '../../lib/agentDiary'
import { AgentEntryRow } from './AgentDiary'
import { markError, markSaving, markSettled } from '../../lib/wikiDrafts'
import { formatDay } from '../../lib/datetime'

const WikiDocEditor = lazy(() =>
  import('./WikiDocEditor').then((m) => ({ default: m.WikiDocEditor }))
)

/**
 * A page's AI notes: what Claude has written on this page as memory, over
 * MCP (append_wiki_ai_note / set_wiki_ai_notes). A second section of the
 * same page — same title, same links — set apart so it's never read as
 * the user's own writing: its own label, a hairline down its left edge, and the
 * date it last changed.
 *
 * Editable in place like the page, so a wrong memory is corrected where it
 * sits. Clearing it removes the section. Nothing shows on a page without
 * AI notes.
 */
export function AiNotesSection({ page }: { page: WikiPage }) {
  const set = useSetAiNotes(page.title)
  const notes = page.ai_notes
  if (!notes) return null
  const updated = notes.updated_at ? formatDay(notes.updated_at, { month: 'short', day: 'numeric', year: 'numeric' }) : null
  return (
    <section className="mt-8 border-l-2 border-neutral-200 dark:border-neutral-800 pl-4">
      <div className="flex items-baseline justify-between gap-3 mb-2">
        <span className="text-[11px] uppercase tracking-[0.14em] font-semibold text-neutral-500 dark:text-neutral-400">
          AI notes
        </span>
        <span className="text-[11px] text-neutral-400 tabular-nums">
          Claude{updated ? ` · ${updated}` : ''}
        </span>
      </div>
      <Suspense fallback={null}>
        <WikiDocEditor key={`${page.title}:ai`} initial={notes.content} embeds={false}
          onSave={content => {
            markSaving()
            set.mutate(content, { onSuccess: () => markSettled(), onError: () => markError() })
          }} />
      </Suspense>
    </section>
  )
}

// ─── The operator's view: one row per note (HUD-260) ──────────────

const CLAUDE_AGENT: DiaryAgent = { slug: CLAUDE_SLUG, display_name: 'Claude' }
// 44px tall on a phone, where a thumb has to land on it; compact from `sm`.
const ACTION_CLS = 'inline-flex items-center min-h-[44px] sm:min-h-[28px] px-2 -ml-2 mr-2 rounded-lg text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white whitespace-nowrap'
const CONFIRM_CLS = 'inline-flex items-center min-h-[44px] sm:min-h-[28px] px-3 mr-2 rounded-full border border-red-500 text-[10px] uppercase tracking-[0.14em] text-red-600 dark:text-red-400 whitespace-nowrap disabled:opacity-50'
const SAVE_CLS = 'inline-flex items-center min-h-[44px] sm:min-h-[28px] px-3 mr-2 rounded-full border border-neutral-900 dark:border-white text-[10px] uppercase tracking-[0.14em] text-neutral-900 dark:text-white whitespace-nowrap disabled:opacity-50'

/** Page notes as diary-shaped entries, so they interleave like agent lines. */
export function aiNoteEntries(items: readonly AiNoteItem[] | null | undefined): DiaryEntry[] {
  return (items ?? []).map(n => ({
    id: n.id,
    agent_slug: CLAUDE_SLUG,
    created_at: n.created_at,
    content: n.content ?? '',
    ai_note: true,
  }))
}

/** One of Claude's notes, set apart like an agent's diary line but with the
 *  one difference: the user can edit and delete it. */
export function ClaudeNoteRow({ entry, title, treatment, timed }: {
  entry: DiaryEntry
  title: string
  treatment: AgentTreatment
  timed: boolean
}) {
  const edit = useEditAiNote(title)
  const del = useDeleteAiNote(title)
  const [editing, setEditing] = useState(false)
  const [asking, setAsking] = useState(false)
  const [draft, setDraft] = useState(entry.content)
  const [failed, setFailed] = useState(false)

  const settled = () => { markSettled(); setFailed(false) }
  const broke = () => { markError(); setFailed(true) }

  // Saving is explicit (Save, or Cmd/Ctrl+Enter). There is no save on blur:
  // tapping Cancel or pressing Esc blurs the field, and a blur-save would
  // write the very draft being thrown away.
  const save = () => {
    const next = draft.trim()
    if (!next || next === entry.content.trim()) { setEditing(false); return }
    markSaving()
    edit.mutate({ id: entry.id, content: next }, {
      onSuccess: () => { settled(); setEditing(false) },
      onError: broke,
    })
  }
  const cancel = () => { setDraft(entry.content); setEditing(false); setFailed(false) }
  const remove = () => {
    markSaving()
    del.mutate(entry.id, { onSuccess: settled, onError: () => { setAsking(false); broke() } })
  }

  const editor = (
    <textarea
      autoFocus
      value={draft}
      rows={Math.min(8, Math.max(2, draft.split('\n').length))}
      onChange={e => setDraft(e.target.value)}
      onKeyDown={e => {
        if (e.key === 'Escape') cancel()
        else if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); save() }
      }}
      className="block w-full mt-1 px-2 py-1 rounded-lg border border-neutral-300 dark:border-neutral-700 bg-transparent prose-body !max-w-none text-base sm:text-[15px] text-neutral-900 dark:text-neutral-100 focus:outline-none"
    />
  )
  const actions = (
    <div className="flex flex-wrap items-center">
      {editing ? (
        <>
          <button type="button" className={SAVE_CLS} onClick={save} disabled={edit.isPending}>Save</button>
          <button type="button" className={ACTION_CLS} onClick={cancel}>Cancel</button>
        </>
      ) : asking ? (
        <>
          <span className="mr-2 text-[11px] text-neutral-500 dark:text-neutral-400">Delete this note?</span>
          <button type="button" className={CONFIRM_CLS} onClick={remove} disabled={del.isPending}>Delete</button>
          <button type="button" className={ACTION_CLS} onClick={() => setAsking(false)}>Keep</button>
        </>
      ) : (
        <>
          <button type="button" className={ACTION_CLS} onClick={() => { setDraft(entry.content); setFailed(false); setEditing(true) }}>Edit</button>
          <button type="button" className={ACTION_CLS} onClick={() => { setFailed(false); setAsking(true) }}>Delete</button>
        </>
      )}
      {failed && <span className="text-[11px] text-red-600 dark:text-red-400">Not saved</span>}
    </div>
  )
  return (
    <AgentEntryRow
      entry={entry}
      agent={CLAUDE_AGENT}
      treatment={treatment}
      timed={timed}
      body={editing ? editor : undefined}
      actions={actions}
    />
  )
}

/** Non-daily pages: AI notes in a section below the user's, row for row
 *  the way they sit on a daily note, but with no times: those are for daily notes. */
export function AiNotesList({ page, treatment }: { page: WikiPage; treatment: AgentTreatment }) {
  const entries = aiNoteEntries(page.ai_note_items)
  if (entries.length === 0) return null
  return (
    <section className="mt-8">
      {entries.map(e => (
        <ClaudeNoteRow key={`ai-${e.id}`} entry={e} title={page.title} treatment={treatment} timed={false} />
      ))}
    </section>
  )
}
