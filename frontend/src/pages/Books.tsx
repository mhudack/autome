import { useState, useEffect, useCallback, useRef } from 'react'
import { Metric, MetricSlab } from '../components/common/Metric'
import { ACTION_PILL_CLS } from '../components/common/controls'
import { useSearchParams } from 'react-router-dom'
import { LoadingSpinner } from '../components/common/LoadingSpinner'
import { ModalDialog } from '../components/common/ModalDialog'
import { formatDay } from '../lib/datetime'
import { EmptyState } from '../components/common/EmptyState'

interface Book {
  id: number
  title: string
  author: string | null
  acquired_date: string | null
  source: string
  status: string
  rating: number | null
  notes: string | null
  cover_url: string | null
  created_at: string | null
  updated_at: string | null
}

interface BookStats {
  total: number
  by_source: Record<string, number>
  by_status: Record<string, number>
  top_authors: { author: string; count: number }[]
}

const STATUS_OPTIONS = ['unread', 'reading', 'read', 'abandoned']
const STATUS_COLORS: Record<string, string> = {
  unread: 'text-neutral-500 dark:text-neutral-400',
  reading: 'text-neutral-900 dark:text-white',
  read: 'text-green-700 dark:text-green-400',
  abandoned: 'bg-red-100 text-red-700 dark:bg-red-900 dark:text-red-300',
}

// Older book imports landed with `http://` cover URLs (Amazon CDN, Open
// Library, etc.). Loading those over HTTPS triggers a mixed-content
// console warning per cover; every major cover host supports https so
// just upgrade the scheme at render time. Protocol-relative URLs pass
// through unchanged.
function httpsify(url: string | null | undefined): string | undefined {
  if (!url) return undefined
  return url.startsWith('http://') ? 'https://' + url.slice('http://'.length) : url
}

function StarRating({ rating, onChange }: { rating: number | null; onChange?: (r: number) => void }) {
  return (
    <div className="flex items-center gap-0.5">
      {[1, 2, 3, 4, 5].map((star) => (
        <button
          key={star}
          type="button"
          onClick={() => onChange?.(star)}
          disabled={!onChange}
          className={`text-lg ${onChange ? 'cursor-pointer hover:scale-110' : 'cursor-default'} transition-transform ${
            rating && star <= rating ? 'text-yellow-400' : 'text-neutral-300 dark:text-neutral-600'
          }`}
        >
          ★
        </button>
      ))}
    </div>
  )
}

function BookCard({ book, onUpdate, onDelete, highlight }: {
  book: Book
  onUpdate: (id: number, data: Partial<Book>) => void
  onDelete: (id: number) => void
  highlight?: boolean
}) {
  const [editing, setEditing] = useState(false)
  const [editStatus, setEditStatus] = useState(book.status)
  const [editRating, setEditRating] = useState(book.rating)
  const [editNotes, setEditNotes] = useState(book.notes || '')
  const ref = useRef<HTMLDivElement>(null)

  // When the wiki sends ?highlight=<id>, scroll to the card and pulse a
  // ring around it. Re-runs whenever a new highlight target arrives.
  useEffect(() => {
    if (highlight && ref.current) {
      ref.current.scrollIntoView({ behavior: 'smooth', block: 'center' })
    }
  }, [highlight])

  const handleSave = () => {
    onUpdate(book.id, { status: editStatus, rating: editRating, notes: editNotes })
    setEditing(false)
  }

  return (
    /* A row inside the module now, not a card. Its own border and radius
       would be a second surface drawn on top of the one it already sits in. */
    <div
      ref={ref}
      className={`p-3 transition-colors ${
        highlight ? 'bg-neutral-50 dark:bg-neutral-950' : ''
      }`}
    >
      <div className="flex items-start gap-4 group">
        {/* Cover Image */}
        <div className="flex-shrink-0 w-14 sm:w-16 aspect-[2/3] rounded-lg overflow-hidden border border-neutral-200 dark:border-neutral-800">
          {book.cover_url ? (
            <img
              src={httpsify(book.cover_url)}
              alt={book.title}
              className="w-full h-full object-cover"
              onError={(e) => { (e.target as HTMLImageElement).style.display = 'none'; (e.target as HTMLImageElement).parentElement!.innerHTML = '<div class="w-full h-full flex items-center justify-center text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">No cover</div>'; }}
            />
          ) : (
            <div className="w-full h-full flex items-center justify-center text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
              No cover
            </div>
          )}
        </div>

        <div className="flex-1 min-w-0">
          <div className="flex items-start justify-between gap-3">
            <div className="flex-1 min-w-0">
              <h3 className="font-medium text-neutral-900 dark:text-white truncate">{book.title}</h3>
              {book.author && (
                <p className="text-sm text-neutral-500 dark:text-neutral-400">{book.author}</p>
              )}
            </div>
            <div className="flex items-center gap-2 flex-shrink-0">
              {book.rating && <StarRating rating={book.rating} />}
              <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
                {book.source === 'kindle' ? 'Kindle' : 'Physical'}
              </span>
              {/* Status changes in place — the commonest edit by far, and it
                  never needed a form. */}
              <select
                value={book.status}
                onChange={(e) => {
                  const next = e.target.value
                  if (next !== book.status) onUpdate(book.id, { status: next })
                }}
                className={`bg-transparent text-[10px] uppercase tracking-[0.14em] border-0 cursor-pointer focus:outline-none ${STATUS_COLORS[book.status] || STATUS_COLORS.unread}`}
                title="Change status"
              >
                {STATUS_OPTIONS.map((s) => (
                  <option key={s} value={s}>{s}</option>
                ))}
              </select>

              {/* Edit and delete on the row, surfaced on hover, exactly as
                  Health History and Supplements do it. They were behind a
                  click that expanded the row to reveal two links — a
                  disclosure whose only content was its own controls. */}
              <div className="flex items-center gap-1 sm:opacity-0 sm:group-hover:opacity-100 transition-opacity">
                <button
                  onClick={() => setEditing(!editing)}
                  aria-label={`Edit ${book.title}`}
                  className="p-1 text-neutral-400 hover:text-neutral-900 dark:hover:text-white"
                >
                  <svg className="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M11 5H6a2 2 0 00-2 2v11a2 2 0 002 2h11a2 2 0 002-2v-5m-1.414-9.414a2 2 0 112.828 2.828L11.828 15H9v-2.828l8.586-8.586z" />
                  </svg>
                </button>
                <button
                  onClick={() => { if (confirm(`Delete "${book.title}"?`)) onDelete(book.id) }}
                  aria-label={`Delete ${book.title}`}
                  className="p-1 text-neutral-400 hover:text-red-500"
                >
                  <svg className="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
                  </svg>
                </button>
              </div>
            </div>
          </div>

          {book.acquired_date && (
            <p className="text-xs text-neutral-400 dark:text-neutral-500 mt-1">
              Acquired: {formatDay(book.acquired_date + 'T00:00:00', { day: 'numeric', month: 'short', year: 'numeric' })}
            </p>
          )}
          {/* The only thing the disclosure actually held. Two lines on the
              row beats a click to find out whether there is anything here. */}
          {book.notes && !editing && (
            <p className="prose-body mt-1 text-[15px] text-neutral-600 dark:text-neutral-400 line-clamp-2">
              {book.notes}
            </p>
          )}
        </div>
      </div>

      {editing && (
        <div className="mt-4 pt-4 border-t border-neutral-200 dark:border-neutral-800">
          {editing ? (
            <div className="space-y-3">
              <div>
                <label className="text-xs text-neutral-500 dark:text-neutral-400">Status</label>
                <select
                  value={editStatus}
                  onChange={(e) => setEditStatus(e.target.value)}
                  className="mt-1 block w-full text-sm rounded-md border-neutral-200 dark:border-neutral-800 bg-transparent text-neutral-900 dark:text-white px-3 py-2"
                >
                  {STATUS_OPTIONS.map((s) => (
                    <option key={s} value={s}>{s}</option>
                  ))}
                </select>
              </div>
              <div>
                <label className="text-xs text-neutral-500 dark:text-neutral-400">Rating</label>
                <StarRating rating={editRating} onChange={(r) => setEditRating(r === editRating ? null : r)} />
              </div>
              <div>
                <label className="text-xs text-neutral-500 dark:text-neutral-400">Notes</label>
                <textarea
                  value={editNotes}
                  onChange={(e) => setEditNotes(e.target.value)}
                  className="mt-1 block w-full text-sm rounded-md border-neutral-200 dark:border-neutral-800 bg-transparent text-neutral-900 dark:text-white px-3 py-2 h-20 resize-none"
                  placeholder="Your thoughts on this book..."
                />
              </div>
              <div className="flex gap-2">
                <button onClick={handleSave} className={ACTION_PILL_CLS}>Save</button>
                <button onClick={() => setEditing(false)} className="px-3 py-1.5 text-sm text-neutral-600 dark:text-neutral-400 hover:text-neutral-800 dark:hover:text-neutral-200">Cancel</button>
              </div>
            </div>
          ) : null}
        </div>
      )}
    </div>
  )
}

export default function Books() {
  const [books, setBooks] = useState<Book[]>([])
  const [stats, setStats] = useState<BookStats | null>(null)
  const [loading, setLoading] = useState(true)
  const [offset, setOffset] = useState(0)
  const [hasMore, setHasMore] = useState(true)
  const [loadingMore, setLoadingMore] = useState(false)
  const sentinelRef = useRef<HTMLDivElement | null>(null)
  const [showAdd, setShowAdd] = useState(false)
  const limit = 50
  const [searchParams] = useSearchParams()
  const highlightId = Number(searchParams.get('highlight') || 0) || null

  // A page's worth at a time, appended.
  const fetchPage = useCallback(async (nextOffset: number, reset: boolean) => {
    const params = new URLSearchParams()
    params.set('limit', String(limit))
    params.set('offset', String(nextOffset))
    const res = await fetch(`/api/books?${params}`, { credentials: 'include' })
    if (!res.ok) return
    const page: Book[] = await res.json()
    setBooks((prev) => (reset ? page : [...prev, ...page]))
    setHasMore(page.length === limit)
    setOffset(nextOffset + page.length)
  }, [])

  const fetchBooks = useCallback(async () => {
    await fetchPage(0, true)
  }, [fetchPage])

  const fetchStats = useCallback(async () => {
    const res = await fetch('/api/books/stats', { credentials: 'include' })
    if (res.ok) setStats(await res.json())
  }, [])

  useEffect(() => {
    setLoading(true)
    Promise.all([fetchBooks(), fetchStats()]).finally(() => setLoading(false))
  }, [fetchBooks, fetchStats])

  const handleUpdate = async (id: number, data: Partial<Book>) => {
    const res = await fetch(`/api/books/${id}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'include',
      body: JSON.stringify(data),
    })
    if (res.ok) {
      const updated = await res.json()
      setBooks((prev) => prev.map((b) => (b.id === id ? updated : b)))
      fetchStats()
    }
  }

  const handleDelete = async (id: number) => {
    const res = await fetch(`/api/books/${id}`, { method: 'DELETE', credentials: 'include' })
    if (res.ok) {
      setBooks((prev) => prev.filter((b) => b.id !== id))
      fetchStats()
    }
  }

  // If we navigated in via /books?highlight=<id> and that book isn't in the
  // current paginated slice, fetch it directly and prepend so the user
  // immediately sees what they were trying to look at.
  useEffect(() => {
    if (!highlightId) return
    if (books.some(b => b.id === highlightId)) return
    let cancelled = false
    fetch(`/api/books/${highlightId}`, { credentials: 'include' })
      .then(r => r.ok ? r.json() : null)
      .then(b => { if (!cancelled && b) setBooks(prev => [b, ...prev]) })
    return () => { cancelled = true }
  }, [highlightId, books])

  // Load the next page when the foot of the list comes into view. rootMargin
  // fires it a screen early, so the next rows are usually there before the
  // scroll reaches them.
  useEffect(() => {
    const node = sentinelRef.current
    if (!node || !hasMore || loading) return
    const io = new IntersectionObserver(
      (entries) => {
        if (!entries[0].isIntersecting || loadingMore) return
        setLoadingMore(true)
        fetchPage(offset, false).finally(() => setLoadingMore(false))
      },
      { rootMargin: '600px' },
    )
    io.observe(node)
    return () => io.disconnect()
  }, [offset, hasMore, loading, loadingMore, fetchPage])

  return (
    <div className="space-y-6">
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <div>
          <h1 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">Books</h1>
        </div>
        <button
          onClick={() => setShowAdd(true)}
          className={ACTION_PILL_CLS}
        >
          New book
        </button>
      </div>

      {/* One module: the counts, the filters that narrow them, and the list
          they describe. They were three floating things on the page
          background; everywhere else in the app a filter bar lives inside the
          module with the list it filters, separated by a rule. */}
      {stats && stats.total === 0 && !loading ? (
        <EmptyState
          title="No books yet"
          body="Your Kindle and physical books, and which ones you've read."
          actions={[{ label: 'New book', onClick: () => setShowAdd(true) }]}
        />
      ) : (
      <section className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-3 sm:p-4">
      {stats && (
        <MetricSlab className="grid-cols-2 sm:grid-cols-4 mb-3">
          <Metric label="Total" value={stats.total} />
          <Metric label="Kindle" value={stats.by_source.kindle || 0} />
          <Metric label="Physical" value={stats.by_source.physical || 0} />
          <Metric label="Read" value={stats.by_status.read || 0} />
        </MetricSlab>
      )}

      {/* Book List */}
      {loading ? (
        <div className="flex justify-center py-12"><LoadingSpinner /></div>
      ) : (
        <>
          {/* Rows inside the module, two abreast from xl. A card each was a
              mile of scrolling for 1,289 books you mostly want to scan. */}
          <div className="border-t border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-800 xl:grid xl:grid-cols-2 xl:divide-y-0 xl:[&>*]:border-b xl:[&>*]:border-neutral-100 xl:dark:[&>*]:border-neutral-800">
            {books.map((book) => (
              <BookCard
                key={book.id}
                book={book}
                onUpdate={handleUpdate}
                onDelete={handleDelete}
                highlight={book.id === highlightId}
              />
            ))}
            {books.length === 0 && (
              <p className="text-sm text-neutral-500 dark:text-neutral-400 py-8 text-center">No books found.</p>
            )}
          </div>

          {/* Loads the next page as the foot comes into view. */}
          <div ref={sentinelRef} />
          {loadingMore && (
            <p className="py-4 text-center text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
              Loading…
            </p>
          )}
          {!hasMore && books.length > 0 && (
            <p className="py-4 text-center text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
              {books.length} books · that's all of them
            </p>
          )}
        </>
      )}
      </section>
      )}

      {showAdd && (
        <AddBookDialog
          onClose={() => setShowAdd(false)}
          onAdded={(book) => {
            setShowAdd(false)
            setBooks((prev) => [book, ...prev])
            fetchStats()
          }}
        />
      )}
    </div>
  )
}

// ─── Add-book modal ──────────────────────────────────────────────

function AddBookDialog({
  onClose,
  onAdded,
}: {
  onClose: () => void
  onAdded: (book: Book) => void
}) {
  const [url, setUrl] = useState('')
  const [title, setTitle] = useState('')
  const [author, setAuthor] = useState('')
  const [coverUrl, setCoverUrl] = useState('')
  const [source, setSource] = useState('manual')
  const [status, setStatus] = useState('unread')
  const [rating, setRating] = useState<number | null>(null)
  const [notes, setNotes] = useState('')
  const [looking, setLooking] = useState(false)
  const [saving, setSaving] = useState(false)
  const [lookupError, setLookupError] = useState<string | null>(null)
  const [saveError, setSaveError] = useState<string | null>(null)

  const lookup = async () => {
    const trimmed = url.trim()
    if (!trimmed) return
    setLookupError(null)
    setLooking(true)
    try {
      const res = await fetch('/api/books/lookup', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'include',
        body: JSON.stringify({ url: trimmed }),
      })
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: 'Lookup failed' }))
        throw new Error(err.detail || `Lookup failed (${res.status})`)
      }
      const data = await res.json() as {
        title: string | null
        author: string | null
        cover_url: string | null
        source: string
      }
      if (data.title) setTitle(data.title)
      if (data.author) setAuthor(data.author)
      if (data.cover_url) setCoverUrl(data.cover_url)
      if (data.source) setSource(data.source)
      if (!data.title && !data.author && !data.cover_url) {
        setLookupError("Couldn't pull anything from that URL — fill it in manually below.")
      }
    } catch (e: any) {
      setLookupError(e.message || 'Lookup failed')
    } finally {
      setLooking(false)
    }
  }

  const save = async () => {
    setSaveError(null)
    if (!title.trim()) {
      setSaveError('Title is required.')
      return
    }
    setSaving(true)
    try {
      const res = await fetch('/api/books', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'include',
        body: JSON.stringify({
          title: title.trim(),
          author: author.trim() || null,
          cover_url: coverUrl.trim() || null,
          source: source || 'manual',
          status: status || 'unread',
          rating,
          notes: notes.trim() || null,
        }),
      })
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: 'Save failed' }))
        throw new Error(err.detail || `Save failed (${res.status})`)
      }
      const book = await res.json() as Book
      onAdded(book)
    } catch (e: any) {
      setSaveError(e.message || 'Save failed')
    } finally {
      setSaving(false)
    }
  }

  return (
    <ModalDialog onClose={onClose} ariaLabel="Add book" className="w-[calc(100%-2rem)] max-w-xl">
      <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 w-full max-h-[90vh] overflow-y-auto">
        <div className="px-5 py-4 border-b border-neutral-200 dark:border-neutral-800 flex items-center justify-between">
          <h2 className="text-lg font-semibold text-neutral-900 dark:text-white">Add book</h2>
          <button onClick={onClose} className="text-neutral-400 hover:text-neutral-600 dark:hover:text-neutral-300 text-2xl leading-none">
            &times;
          </button>
        </div>

        <div className="p-5 space-y-4">
          {/* URL lookup */}
          <div>
            <label className="block">
              <span className="text-[11px] uppercase tracking-wider text-neutral-500 dark:text-neutral-400">
                Bookshop.org / Goodreads URL
              </span>
              <div className="mt-1 flex gap-2">
                <input
                  autoFocus
                  value={url}
                  onChange={(e) => setUrl(e.target.value)}
                  onKeyDown={(e) => { if (e.key === 'Enter' && !e.nativeEvent.isComposing && e.keyCode !== 229) { e.preventDefault(); lookup() } }}
                  placeholder="https://bookshop.org/p/books/…"
                  className="flex-1 px-3 py-2 text-sm rounded border border-neutral-200 dark:border-neutral-800 bg-transparent text-neutral-900 dark:text-white"
                />
                <button
                  onClick={lookup}
                  disabled={!url.trim() || looking}
                  className={`${ACTION_PILL_CLS} disabled:opacity-50 disabled:cursor-not-allowed`}
                >
                  {looking ? 'Looking…' : 'Look up'}
                </button>
              </div>
              {lookupError && <p className="text-xs text-amber-600 dark:text-amber-400 mt-1">{lookupError}</p>}
            </label>
          </div>

          {/* Preview / editable fields */}
          <div className="flex items-start gap-3">
            <div className="w-16 aspect-[2/3] flex-shrink-0 rounded-lg overflow-hidden border border-neutral-200 dark:border-neutral-800 flex items-center justify-center">
              {coverUrl ? (
                <img src={httpsify(coverUrl)} alt="cover" className="w-full h-full object-cover" />
              ) : (
                <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">No cover</span>
              )}
            </div>
            <div className="flex-1 space-y-2">
              <label className="block">
                <span className="text-[11px] uppercase tracking-wider text-neutral-500 dark:text-neutral-400">Title *</span>
                <input
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                  className="mt-1 w-full px-3 py-2 text-sm rounded border border-neutral-200 dark:border-neutral-800 bg-transparent text-neutral-900 dark:text-white"
                />
              </label>
              <label className="block">
                <span className="text-[11px] uppercase tracking-wider text-neutral-500 dark:text-neutral-400">Author</span>
                <input
                  value={author}
                  onChange={(e) => setAuthor(e.target.value)}
                  className="mt-1 w-full px-3 py-2 text-sm rounded border border-neutral-200 dark:border-neutral-800 bg-transparent text-neutral-900 dark:text-white"
                />
              </label>
            </div>
          </div>

          <label className="block">
            <span className="text-[11px] uppercase tracking-wider text-neutral-500 dark:text-neutral-400">Cover URL</span>
            <input
              value={coverUrl}
              onChange={(e) => setCoverUrl(e.target.value)}
              placeholder="https://…"
              className="mt-1 w-full px-3 py-2 text-sm rounded border border-neutral-200 dark:border-neutral-800 bg-transparent text-neutral-900 dark:text-white"
            />
          </label>

          <div className="grid grid-cols-2 gap-3">
            <label className="block">
              <span className="text-[11px] uppercase tracking-wider text-neutral-500 dark:text-neutral-400">Source</span>
              <select
                value={source}
                onChange={(e) => setSource(e.target.value)}
                className="mt-1 w-full px-3 py-2 text-sm rounded border border-neutral-200 dark:border-neutral-800 bg-transparent text-neutral-900 dark:text-white"
              >
                <option value="manual">Manual</option>
                <option value="kindle">Kindle</option>
                <option value="physical">Physical</option>
                <option value="bookshop">Bookshop.org</option>
                <option value="goodreads">Goodreads</option>
              </select>
            </label>
            <label className="block">
              <span className="text-[11px] uppercase tracking-wider text-neutral-500 dark:text-neutral-400">Status</span>
              <select
                value={status}
                onChange={(e) => setStatus(e.target.value)}
                className="mt-1 w-full px-3 py-2 text-sm rounded border border-neutral-200 dark:border-neutral-800 bg-transparent text-neutral-900 dark:text-white"
              >
                {STATUS_OPTIONS.map(s => <option key={s} value={s}>{s}</option>)}
              </select>
            </label>
          </div>

          <div>
            <span className="text-[11px] uppercase tracking-wider text-neutral-500 dark:text-neutral-400">Rating</span>
            <div className="mt-1">
              <StarRating rating={rating} onChange={(r) => setRating(r === rating ? null : r)} />
            </div>
          </div>

          <label className="block">
            <span className="text-[11px] uppercase tracking-wider text-neutral-500 dark:text-neutral-400">Notes</span>
            <textarea
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
              rows={3}
              className="mt-1 w-full px-3 py-2 text-sm rounded border border-neutral-200 dark:border-neutral-800 bg-transparent text-neutral-900 dark:text-white resize-y"
            />
          </label>

          {saveError && <p className="text-xs text-red-500">{saveError}</p>}
        </div>

        <div className="px-5 py-3 border-t border-neutral-200 dark:border-neutral-800 flex justify-end gap-2 bg-neutral-50 dark:bg-neutral-900/40">
          <button
            onClick={onClose}
            disabled={saving}
            className="px-3 py-1.5 text-sm text-neutral-600 dark:text-neutral-300 hover:text-neutral-900 dark:hover:text-white disabled:opacity-50"
          >
            Cancel
          </button>
          <button
            onClick={save}
            disabled={saving || !title.trim()}
            className={`${ACTION_PILL_CLS} disabled:opacity-50 disabled:cursor-not-allowed`}
          >
            {saving ? 'Adding…' : 'Add book'}
          </button>
        </div>
      </div>
    </ModalDialog>
  )
}
