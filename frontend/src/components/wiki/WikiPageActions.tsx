import { useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  useWikiPages,
  useAddWikiAlias,
  useRemoveWikiAlias,
  useMergeWikiPage,
  useRenameWikiPage,
} from '../../hooks/useWiki'

// ─── Aliases panel (non-daily pages) ──────────────────────────────

export function AliasesPanel({ pageTitle, aliases }: { pageTitle: string; aliases: string[] }) {
  const add = useAddWikiAlias()
  const remove = useRemoveWikiAlias()
  const [input, setInput] = useState('')
  const [error, setError] = useState<string | null>(null)

  const submit = async () => {
    const a = input.trim()
    if (!a) return
    setError(null)
    try {
      await add.mutateAsync({ title: pageTitle, alias: a })
      setInput('')
    } catch (e: any) {
      setError(e.message || 'Failed to add alias')
    }
  }

  return (
    <div className="-mt-2 mb-4 flex items-center flex-wrap gap-2">
      <span className="text-[11px] uppercase tracking-wider text-neutral-400 dark:text-neutral-500">
        Aliases
      </span>
      {aliases.map(a => (
        <span
          key={a}
          className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs bg-neutral-100 dark:bg-neutral-700 text-neutral-700 dark:text-neutral-200"
        >
          {a}
          <button
            onClick={() => remove.mutate({ title: pageTitle, alias: a })}
            disabled={remove.isPending}
            title={`Remove alias "${a}"`}
            className="text-neutral-400 hover:text-red-500 leading-none"
          >
            ×
          </button>
        </span>
      ))}
      <input
        value={input}
        onChange={(e) => { setInput(e.target.value); setError(null) }}
        onKeyDown={(e) => { if (e.key === 'Enter' && !e.nativeEvent.isComposing && e.keyCode !== 229) { e.preventDefault(); submit() } }}
        placeholder="Add alias…"
        className="px-2 py-0.5 text-xs border border-neutral-300 dark:border-neutral-700 rounded-full bg-white dark:bg-black text-neutral-900 dark:text-white placeholder-neutral-400 focus:outline-none focus:ring-1 focus:ring-neutral-900 dark:focus:ring-white w-32"
      />
      {input.trim() && (
        <button
          onClick={submit}
          disabled={add.isPending}
          className="text-[11px] uppercase tracking-[0.14em] px-2 py-0.5 rounded-full bg-neutral-900 dark:bg-white text-white dark:text-black hover:opacity-80 disabled:opacity-50"
        >
          {add.isPending ? '…' : 'Add'}
        </button>
      )}
      {error && <span className="text-xs text-red-500">{error}</span>}
    </div>
  )
}

// ─── Rename button (non-daily pages) ──────────────────────────────

export function RenameButton({ currentTitle, aliases }: { currentTitle: string; aliases: string[] }) {
  const rename = useRenameWikiPage()
  const navigate = useNavigate()
  const [open, setOpen] = useState(false)
  const [draft, setDraft] = useState(currentTitle)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => { setDraft(currentTitle) }, [currentTitle])

  const aliasesLower = useMemo(
    () => new Set(aliases.map(a => a.toLowerCase())),
    [aliases],
  )

  const submit = async () => {
    const newTitle = draft.trim()
    if (!newTitle) return
    if (newTitle === currentTitle) {
      setOpen(false)
      return
    }
    // A case-only change keeps no alias — titles match links in any case —
    // so there is nothing to warn about, and promising an alias was a lie.
    const caseOnly = newTitle.toLowerCase() === currentTitle.toLowerCase()
    const collidesWithOwnAlias = aliasesLower.has(newTitle.toLowerCase())
    const confirmMsg = collidesWithOwnAlias
      ? `Rename "${currentTitle}" → "${newTitle}"? "${newTitle}" is currently one of this page's aliases — it'll be promoted to the title, and "${currentTitle}" will take its place in the alias list.`
      : `Rename "${currentTitle}" → "${newTitle}"? "${currentTitle}" will be kept as an alias so existing [[wikilinks]] still resolve.`
    if (!caseOnly && !window.confirm(confirmMsg)) return
    setError(null)
    try {
      await rename.mutateAsync({ title: currentTitle, new_title: newTitle })
      setOpen(false)
      navigate(`/wiki/${encodeURIComponent(newTitle)}`, { replace: true })
    } catch (e: any) {
      setError(e?.message || 'Rename failed')
    }
  }

  return (
    <div className="relative">
      <button
        onClick={() => setOpen(o => !o)}
        className="px-3 py-1.5 text-sm border border-neutral-300 dark:border-neutral-700 rounded hover:bg-neutral-50 dark:hover:bg-neutral-700 text-neutral-700 dark:text-neutral-200"
        title="Rename this page"
      >
        Rename…
      </button>
      {open && (
        <div className="absolute right-0 top-full mt-1 z-20 w-72 p-3 bg-white dark:bg-black border border-neutral-200 dark:border-neutral-800 rounded-xl">
          <div className="text-xs text-neutral-500 dark:text-neutral-400 mb-2">
            Rename "{currentTitle}" to…
          </div>
          <input
            autoFocus
            value={draft}
            onChange={(e) => { setDraft(e.target.value); setError(null) }}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.nativeEvent.isComposing && e.keyCode !== 229) { e.preventDefault(); submit() }
              if (e.key === 'Escape') { setOpen(false); setDraft(currentTitle) }
            }}
            placeholder="New page name"
            className="w-full px-2 py-1 text-sm border border-neutral-300 dark:border-neutral-700 rounded bg-white dark:bg-black text-neutral-900 dark:text-white focus:outline-none focus:ring-1 focus:ring-neutral-900 dark:focus:ring-white"
          />
          {aliasesLower.has(draft.trim().toLowerCase()) && draft.trim().toLowerCase() !== currentTitle.toLowerCase() && (
            <p className="mt-1 text-[11px] text-neutral-500 dark:text-neutral-400">
              That's currently an alias of this page — promoting it to the title will swap it with "{currentTitle}".
            </p>
          )}
          {error && <p className="mt-1 text-xs text-red-500">{error}</p>}
          <div className="mt-2 flex justify-end gap-2">
            <button
              onClick={() => { setOpen(false); setDraft(currentTitle); setError(null) }}
              className="px-2 py-1 text-xs text-neutral-500 hover:text-neutral-700 dark:text-neutral-400"
            >
              Cancel
            </button>
            <button
              onClick={submit}
              disabled={!draft.trim() || draft.trim() === currentTitle || rename.isPending}
              className="px-3 py-1 text-[11px] uppercase tracking-[0.14em] bg-neutral-900 dark:bg-white text-white dark:text-black rounded-full hover:opacity-80 disabled:opacity-50 disabled:cursor-not-allowed"
            >
              {rename.isPending ? 'Renaming…' : 'Rename'}
            </button>
          </div>
        </div>
      )}
    </div>
  )
}

// ─── Merge button (non-daily pages) ───────────────────────────────

export function MergeButton({ sourceTitle }: { sourceTitle: string }) {
  const merge = useMergeWikiPage()
  const navigate = useNavigate()
  const [open, setOpen] = useState(false)
  const [target, setTarget] = useState('')
  const { data: pages } = useWikiPages(target.trim() || undefined)

  // Filter out the source itself and any daily-note pages — those can't
  // accept a merge.
  const candidates = useMemo(
    () => (pages ?? []).filter(p => !p.is_daily && p.title !== sourceTitle),
    [pages, sourceTitle],
  )

  const submit = async (chosen: string) => {
    const t = chosen.trim()
    if (!t) return
    if (!window.confirm(
      `Merge "${sourceTitle}" into "${t}"?\n\n` +
      `All blocks/content from "${sourceTitle}" will move to "${t}". ` +
      `"${sourceTitle}" will become an alias of "${t}" so existing links keep working. ` +
      `This cannot be undone.`,
    )) return
    try {
      await merge.mutateAsync({ title: sourceTitle, target_title: t })
      setOpen(false)
      navigate(`/wiki/${encodeURIComponent(t)}`)
    } catch (e: any) {
      window.alert(e.message || 'Merge failed')
    }
  }

  return (
    <div className="relative">
      <button
        onClick={() => setOpen(o => !o)}
        className="px-3 py-1.5 text-sm border border-neutral-300 dark:border-neutral-700 rounded hover:bg-neutral-50 dark:hover:bg-neutral-700 text-neutral-700 dark:text-neutral-200"
        title="Merge this page into another"
      >
        Merge…
      </button>
      {open && (
        <div className="absolute right-0 top-full mt-1 z-20 w-72 p-3 bg-white dark:bg-black border border-neutral-200 dark:border-neutral-800 rounded-xl">
          <div className="text-xs text-neutral-500 dark:text-neutral-400 mb-2">
            Merge "{sourceTitle}" into…
          </div>
          <input
            autoFocus
            value={target}
            onChange={(e) => setTarget(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && target.trim()) {
                if (e.nativeEvent.isComposing || e.keyCode === 229) return
                e.preventDefault()
                submit(target)
              } else if (e.key === 'Escape') {
                setOpen(false)
              }
            }}
            placeholder="Target page name…"
            className="w-full px-2 py-1 text-sm border border-neutral-300 dark:border-neutral-700 rounded bg-white dark:bg-black text-neutral-900 dark:text-white focus:outline-none focus:ring-1 focus:ring-neutral-900 dark:focus:ring-white"
          />
          <div className="mt-2 max-h-48 overflow-y-auto">
            {candidates.length === 0 ? (
              <p className="text-xs text-neutral-400 px-1 py-1">No matching pages.</p>
            ) : (
              <ul className="space-y-0.5">
                {candidates.slice(0, 20).map(p => (
                  <li key={p.id}>
                    <button
                      onClick={() => submit(p.title)}
                      className="w-full text-left px-2 py-1 text-sm rounded hover:bg-neutral-100 dark:hover:bg-neutral-900 text-neutral-700 dark:text-neutral-200"
                    >
                      {p.title}
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>
          <div className="mt-2 flex justify-end gap-2">
            <button
              onClick={() => setOpen(false)}
              className="px-2 py-1 text-xs text-neutral-500 hover:text-neutral-700 dark:text-neutral-400"
            >
              Cancel
            </button>
          </div>
        </div>
      )}
    </div>
  )
}

// Variant of MergeButton used in the page-not-found view — the source
// title isn't a real page, just a linked target, so the backend takes
// the stub-merge path (alias + wiki_links repoint, no block move).
// Same /merge endpoint; the server detects the missing source row.
export function MergeUncreatedButton({ sourceTitle }: { sourceTitle: string }) {
  const merge = useMergeWikiPage()
  const navigate = useNavigate()
  const [open, setOpen] = useState(false)
  const [target, setTarget] = useState('')
  const { data: pages } = useWikiPages(target.trim() || undefined)

  const candidates = useMemo(
    () => (pages ?? []).filter(p => !p.is_daily && p.title.toLowerCase() !== sourceTitle.toLowerCase()),
    [pages, sourceTitle],
  )

  const submit = async (chosen: string) => {
    const t = chosen.trim()
    if (!t) return
    if (!window.confirm(
      `Merge "${sourceTitle}" into "${t}"?\n\n` +
      `"${sourceTitle}" will become an alias of "${t}" so every [[${sourceTitle}]] ` +
      `link resolves there. No content moves — there's nothing on "${sourceTitle}" yet.`,
    )) return
    try {
      await merge.mutateAsync({ title: sourceTitle, target_title: t })
      setOpen(false)
      navigate(`/wiki/${encodeURIComponent(t)}`)
    } catch (e: unknown) {
      window.alert(e instanceof Error ? e.message : 'Merge failed')
    }
  }

  return (
    <div className="relative">
      <button
        onClick={() => setOpen(o => !o)}
        className="px-4 py-1.5 text-sm border border-neutral-300 dark:border-neutral-700 rounded-lg text-neutral-700 dark:text-neutral-200 hover:bg-neutral-50 dark:hover:bg-neutral-700"
        title="Redirect this linked title at an existing page"
      >
        Merge into existing page…
      </button>
      {open && (
        <div className="absolute left-0 top-full mt-1 z-20 w-72 p-3 bg-white dark:bg-black border border-neutral-200 dark:border-neutral-800 rounded-xl">
          <div className="text-xs text-neutral-500 dark:text-neutral-400 mb-2">
            Merge "{sourceTitle}" into…
          </div>
          <input
            autoFocus
            value={target}
            onChange={(e) => setTarget(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && target.trim()) {
                if (e.nativeEvent.isComposing || e.keyCode === 229) return
                e.preventDefault()
                submit(target)
              } else if (e.key === 'Escape') {
                setOpen(false)
              }
            }}
            placeholder="Target page name…"
            className="w-full px-2 py-1 text-sm border border-neutral-300 dark:border-neutral-700 rounded bg-white dark:bg-black text-neutral-900 dark:text-white focus:outline-none focus:ring-1 focus:ring-neutral-900 dark:focus:ring-white"
          />
          <div className="mt-2 max-h-48 overflow-y-auto">
            {candidates.length === 0 ? (
              <p className="text-xs text-neutral-400 px-1 py-1">No matching pages.</p>
            ) : (
              <ul className="space-y-0.5">
                {candidates.slice(0, 20).map(p => (
                  <li key={p.id}>
                    <button
                      onClick={() => submit(p.title)}
                      className="w-full text-left px-2 py-1 text-sm rounded hover:bg-neutral-100 dark:hover:bg-neutral-900 text-neutral-700 dark:text-neutral-200"
                    >
                      {p.title}
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>
          <div className="mt-2 flex justify-end gap-2">
            <button
              onClick={() => setOpen(false)}
              className="px-2 py-1 text-xs text-neutral-500 hover:text-neutral-700 dark:text-neutral-400"
            >
              Cancel
            </button>
          </div>
        </div>
      )}
    </div>
  )
}

