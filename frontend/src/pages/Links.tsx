import { useEffect, useMemo, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import {
  useBookmarks,
  useCreateBookmark,
  usePatchBookmark,
  useDeleteBookmark,
  type Bookmark,
} from '../hooks/useBookmarks'
import { LoadingSpinner } from '../components/common/LoadingSpinner'
import { ACTION_PILL_CLS } from '../components/common/controls'

// ─── Bookmarklet ──────────────────────────────────────────────────

const BOOKMARKLET_SOURCE = `(function(){
  var u=encodeURIComponent(location.href);
  var t=encodeURIComponent(document.title||'');
  var s=encodeURIComponent((window.getSelection&&window.getSelection().toString())||'');
  window.open(
    location.origin+'/links/add?url='+u+'&title='+t+'&description='+s,
    'autome-add-link',
    'width=520,height=560'
  );
})();`

const BOOKMARKLET_HREF = 'javascript:' + encodeURIComponent(BOOKMARKLET_SOURCE)

// ─── Helpers ──────────────────────────────────────────────────────

function formatDate(iso: string): string {
  const d = new Date(iso)
  return d.toLocaleDateString('en-US', { day: 'numeric', month: 'short', year: 'numeric' })
}

function hostnameOf(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, '')
  } catch {
    return url
  }
}

function parseTagsInput(s: string): string[] {
  return s
    .split(/[,\s]+/)
    .map(t => t.trim().toLowerCase())
    .filter(Boolean)
}

// ─── Pages ────────────────────────────────────────────────────────

export default function Links() {
  const [params] = useSearchParams()
  // Keep things simple: render the bookmarklet popup form on /links/add via
  // route prop, but if someone hits /links?url=... we treat it the same.
  if (params.get('url')) return <BookmarkletAdd />
  return <BookmarkList />
}

export function BookmarkList() {
  const { data: bookmarks, isLoading } = useBookmarks({})
  const create = useCreateBookmark()
  const patch = usePatchBookmark()
  const del = useDeleteBookmark()

  const [showAdd, setShowAdd] = useState(false)
  const [editingId, setEditingId] = useState<number | null>(null)
  const [showHelp, setShowHelp] = useState(false)

  const onAdd = async (input: { url: string; title: string; description: string; tags: string[] }) => {
    await create.mutateAsync(input)
    setShowAdd(false)
  }
  const onSaveEdit = async (id: number, input: { url: string; title: string; description: string; tags: string[] }) => {
    await patch.mutateAsync({ id, ...input })
    setEditingId(null)
  }

  return (
    <div className="max-w-5xl mx-auto p-4 sm:p-6 space-y-4">
      <header className="flex items-start justify-between gap-3 flex-wrap">
        <div>
          <h1 className="text-2xl font-bold text-neutral-900 dark:text-white">Links</h1>
          <p className="text-sm text-neutral-500 dark:text-neutral-400">Personal bookmarks · {bookmarks?.length ?? 0} saved</p>
        </div>
        <div className="flex items-center gap-2">
          <button
            onClick={() => setShowHelp(s => !s)}
            className="px-3 py-1.5 rounded-full text-[10px] uppercase tracking-[0.12em] border border-neutral-200 dark:border-neutral-800 text-neutral-700 dark:text-neutral-200 hover:border-neutral-900 dark:hover:border-white transition-colors"
          >
            Bookmarklet
          </button>
          <button
            onClick={() => setShowAdd(true)}
            className="px-3 py-1.5 rounded-full text-[10px] uppercase tracking-[0.12em] font-medium bg-neutral-900 dark:bg-white text-white dark:text-black hover:opacity-80 transition-opacity"
          >
            + Add link
          </button>
        </div>
      </header>

      {showHelp && (
        <div className="bg-white dark:bg-black border border-neutral-200 dark:border-neutral-800 rounded-2xl p-4 text-sm">
          <p className="text-neutral-800 dark:text-neutral-100 mb-2">
            Drag this button to your browser's bookmarks bar. Click it on any page to save the URL here.
          </p>
          <a
            href={BOOKMARKLET_HREF}
            onClick={(e) => e.preventDefault()}
            className="inline-block px-3 py-1.5 rounded-full bg-neutral-900 dark:bg-white text-white dark:text-black text-xs uppercase tracking-[0.12em] font-medium select-all"
            draggable
          >
            ★ Save to Autome
          </a>
          <p className="text-xs text-neutral-500 dark:text-neutral-400 mt-3">
            If your browser strips the script on drag, right-click the button → "Bookmark Link…", or copy the source below into a manually-created bookmark.
          </p>
          <details className="mt-2">
            <summary className="cursor-pointer text-xs text-neutral-500 dark:text-neutral-400">Show source</summary>
            <pre className="mt-1 text-[11px] bg-neutral-900 text-neutral-100 p-2 rounded overflow-auto whitespace-pre-wrap break-all">javascript:{BOOKMARKLET_SOURCE}</pre>
          </details>
        </div>
      )}

      {/* Add form (modal-style inline) */}
      {showAdd && (
        <BookmarkForm
          onSave={onAdd}
          onCancel={() => setShowAdd(false)}
          submitting={create.isPending}
        />
      )}

      {/* List */}
      {isLoading ? (
        <div className="flex justify-center py-12"><LoadingSpinner /></div>
      ) : !bookmarks || bookmarks.length === 0 ? (
        <div className="text-center py-12 text-neutral-400 dark:text-neutral-500 text-sm">
          No bookmarks yet — add your first or drag the bookmarklet.
        </div>
      ) : (
        <ul className="space-y-2">
          {bookmarks.map(b =>
            editingId === b.id ? (
              <li key={b.id}>
                <BookmarkForm
                  initial={{
                    url: b.url,
                    title: b.title ?? '',
                    description: b.description ?? '',
                    tags: b.tags,
                  }}
                  onSave={(input) => onSaveEdit(b.id, input)}
                  onCancel={() => setEditingId(null)}
                  submitting={patch.isPending}
                />
              </li>
            ) : (
              <BookmarkRow
                key={b.id}
                bookmark={b}
                onEdit={() => setEditingId(b.id)}
                onDelete={async () => {
                  if (window.confirm('Delete this bookmark?')) await del.mutateAsync(b.id)
                }}
              />
            ),
          )}
        </ul>
      )}
    </div>
  )
}

function BookmarkRow({
  bookmark,
  onEdit,
  onDelete,
}: {
  bookmark: Bookmark
  onEdit: () => void
  onDelete: () => void
}) {
  return (
    <li className="bg-white dark:bg-black border border-neutral-200 dark:border-neutral-800 rounded-lg p-3 sm:p-4">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0 flex-1">
          <a
            href={bookmark.url}
            target="_blank"
            rel="noopener noreferrer"
            className="text-base font-medium text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid break-words"
          >
            {bookmark.title || bookmark.url}
          </a>
          <div className="text-xs text-neutral-400 mt-0.5 break-all">{hostnameOf(bookmark.url)}</div>
          {bookmark.description && (
            <p className="prose-body text-[15px] text-neutral-700 dark:text-neutral-300 mt-2 whitespace-pre-wrap">
              {bookmark.description}
            </p>
          )}
          <div className="flex items-center flex-wrap gap-1.5 mt-2">
            {bookmark.tags.map(t => (
              <span
                key={t}
                className="px-2 py-0.5 rounded-full text-xs border border-neutral-200 dark:border-neutral-800 text-neutral-600 dark:text-neutral-300"
              >
                {t}
              </span>
            ))}
            <span className="text-xs text-neutral-400 ml-auto">{formatDate(bookmark.created_at)}</span>
          </div>
        </div>
        <div className="flex flex-col gap-1 shrink-0">
          <button onClick={onEdit} className="text-xs text-neutral-500 hover:text-neutral-700 dark:text-neutral-400 dark:hover:text-neutral-200">Edit</button>
          <button onClick={onDelete} className="text-xs text-red-500 hover:text-red-700 dark:text-red-400 dark:hover:text-red-300">Delete</button>
        </div>
      </div>
    </li>
  )
}

interface FormInput { url: string; title: string; description: string; tags: string[] }

function BookmarkForm({
  initial,
  onSave,
  onCancel,
  submitting,
}: {
  initial?: FormInput
  onSave: (input: FormInput) => void
  onCancel: () => void
  submitting: boolean
}) {
  const [url, setUrl] = useState(initial?.url ?? '')
  const [title, setTitle] = useState(initial?.title ?? '')
  const [description, setDescription] = useState(initial?.description ?? '')
  const [tagsInput, setTagsInput] = useState((initial?.tags ?? []).join(' '))
  const tags = useMemo(() => parseTagsInput(tagsInput), [tagsInput])

  const submit = (e: React.FormEvent) => {
    e.preventDefault()
    if (!url.trim()) return
    onSave({ url: url.trim(), title: title.trim(), description: description.trim(), tags })
  }

  return (
    <form
      onSubmit={submit}
      className="bg-white dark:bg-black border border-neutral-200 dark:border-neutral-800 rounded-2xl p-4 space-y-3"
    >
      <input
        autoFocus
        type="url"
        required
        placeholder="https://…"
        value={url}
        onChange={(e) => setUrl(e.target.value)}
        className="w-full px-3 py-2 text-sm border border-neutral-200 dark:border-neutral-800 rounded-xl bg-transparent text-neutral-900 dark:text-white focus:border-neutral-900 dark:focus:border-white focus:outline-none"
      />
      <input
        type="text"
        placeholder="Title (optional)"
        value={title}
        onChange={(e) => setTitle(e.target.value)}
        className="w-full px-3 py-2 text-sm border border-neutral-200 dark:border-neutral-800 rounded-xl bg-transparent text-neutral-900 dark:text-white focus:border-neutral-900 dark:focus:border-white focus:outline-none"
      />
      <textarea
        placeholder="Description / notes (optional)"
        value={description}
        onChange={(e) => setDescription(e.target.value)}
        rows={3}
        className="w-full px-3 py-2 text-sm border border-neutral-200 dark:border-neutral-800 rounded-xl bg-transparent text-neutral-900 dark:text-white focus:border-neutral-900 dark:focus:border-white focus:outline-none resize-y"
      />
      <input
        type="text"
        placeholder="Tags — space- or comma-separated"
        value={tagsInput}
        onChange={(e) => setTagsInput(e.target.value)}
        className="w-full px-3 py-2 text-sm border border-neutral-200 dark:border-neutral-800 rounded-xl bg-transparent text-neutral-900 dark:text-white focus:border-neutral-900 dark:focus:border-white focus:outline-none"
      />
      {tags.length > 0 && (
        <div className="flex flex-wrap gap-1">
          {tags.map(t => (
            <span key={t} className="px-2 py-0.5 rounded-full text-xs border border-neutral-200 dark:border-neutral-800 text-neutral-600 dark:text-neutral-300">
              {t}
            </span>
          ))}
        </div>
      )}
      <div className="flex justify-end gap-2">
        <button type="button" onClick={onCancel} className="px-3 py-1.5 text-sm text-neutral-600 dark:text-neutral-300 hover:text-neutral-800 dark:hover:text-neutral-100">
          Cancel
        </button>
        <button
          type="submit"
          disabled={submitting || !url.trim()}
          className={`${ACTION_PILL_CLS} disabled:opacity-50`}
        >
          {submitting ? 'Saving…' : 'Save'}
        </button>
      </div>
    </form>
  )
}

// ─── Bookmarklet popup ────────────────────────────────────────────

export function BookmarkletAdd() {
  const [params] = useSearchParams()
  const create = useCreateBookmark()

  const [url, setUrl] = useState(params.get('url') ?? '')
  const [title, setTitle] = useState(params.get('title') ?? '')
  const [description, setDescription] = useState(params.get('description') ?? '')
  const [tagsInput, setTagsInput] = useState('')
  const tags = useMemo(() => parseTagsInput(tagsInput), [tagsInput])
  const [done, setDone] = useState(false)

  // No auto-save on first paint — give the user a chance to add tags. Just
  // honour cmd/ctrl-enter to submit fast.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') document.forms[0]?.requestSubmit()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!url.trim()) return
    // Save the bookmark as a block on today's wiki daily-note. Tags become
    // [[wikilinks]] so each tag page accumulates the bookmark via backlinks.
    const res = await fetch('/api/wiki/bookmark', {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        url: url.trim(),
        title: title.trim() || null,
        description: description.trim() || null,
        tags,
      }),
    })
    if (!res.ok) {
      // Fall back so we don't lose the entry if the wiki call fails.
      await create.mutateAsync({
        url: url.trim(),
        title: title.trim() || null,
        description: description.trim() || null,
        tags,
      })
    }
    setDone(true)
    setTimeout(() => window.close(), 600)
  }

  return (
    <div className="max-w-xl mx-auto p-4 space-y-3">
      <header className="flex items-center justify-between">
        <h1 className="text-lg font-semibold text-neutral-900 dark:text-white">Save to Autome</h1>
        {done && <span className="text-sm text-green-600 dark:text-green-400">Saved ✓</span>}
      </header>
      <form onSubmit={submit} className="space-y-3">
        <input
          type="url"
          required
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          className="w-full px-3 py-2 text-sm border border-neutral-300 dark:border-neutral-600 rounded-lg bg-white dark:bg-black text-neutral-900 dark:text-white"
        />
        <input
          type="text"
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          placeholder="Title"
          className="w-full px-3 py-2 text-sm border border-neutral-300 dark:border-neutral-600 rounded-lg bg-white dark:bg-black text-neutral-900 dark:text-white"
        />
        <textarea
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          rows={3}
          placeholder="Description / selected text"
          className="w-full px-3 py-2 text-sm border border-neutral-300 dark:border-neutral-600 rounded-lg bg-white dark:bg-black text-neutral-900 dark:text-white resize-y"
        />
        <input
          type="text"
          value={tagsInput}
          onChange={(e) => setTagsInput(e.target.value)}
          autoFocus
          placeholder="Tags — space-separated"
          className="w-full px-3 py-2 text-sm border border-neutral-300 dark:border-neutral-600 rounded-lg bg-white dark:bg-black text-neutral-900 dark:text-white"
        />
        <div className="flex justify-between items-center text-xs text-neutral-400">
          <span>⌘↵ to save</span>
          <button
            type="submit"
            disabled={create.isPending || !url.trim()}
            className={`${ACTION_PILL_CLS} disabled:opacity-50`}
          >
            {create.isPending ? 'Saving…' : done ? 'Saved' : 'Save'}
          </button>
        </div>
      </form>
    </div>
  )
}
