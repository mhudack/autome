import { useState } from 'react'
import {
  useHealthNotes,
  useCreateHealthNote,
  useDeleteHealthNote,
  NOTE_TYPES,
  getNoteTypeLabel,
} from '../../hooks/useHealthHistory'
import { ACTION_PILL_CLS, INLINE_FORM_CLS } from '../common/controls'
import { EmptyState } from '../common/EmptyState'
import { formatDay } from '../../lib/datetime'
import { Module, ROW_LIST_CLS, ROW_CLS, TYPE_TAG_CLS } from './shared'

// Health Notes Section
export function HealthNotesSection() {
  const { data: notes, isLoading } = useHealthNotes()
  const createNote = useCreateHealthNote()
  const deleteNote = useDeleteHealthNote()

  const [showForm, setShowForm] = useState(false)
  const [noteType, setNoteType] = useState('general')
  const [title, setTitle] = useState('')
  const [content, setContent] = useState('')
  const [date, setDate] = useState('')

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!content.trim()) return

    await createNote.mutateAsync({
      note_type: noteType,
      title: title.trim() || undefined,
      content: content.trim(),
      date: date || undefined,
    })

    setShowForm(false)
    setNoteType('general')
    setTitle('')
    setContent('')
    setDate('')
  }

  return (
    <Module
      title="Additional Health Notes"
      action={
        !showForm && !!notes?.length && (
          <button onClick={() => setShowForm(true)} className={ACTION_PILL_CLS}>
            New note
          </button>
        )
      }
    >

      {showForm && (
        <form onSubmit={handleSubmit} className={INLINE_FORM_CLS}>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
            <div>
              <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-1">
                Type
              </label>
              <select
                value={noteType}
                onChange={(e) => setNoteType(e.target.value)}
                className="w-full px-3 py-2 bg-transparent border border-neutral-200 dark:border-neutral-800 rounded-xl focus:border-neutral-900 dark:focus:border-white focus:outline-none transition-colors"
              >
                {NOTE_TYPES.map((t) => (
                  <option key={t.value} value={t.value}>{t.label}</option>
                ))}
              </select>
            </div>
            <div>
              <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-1">
                Title
              </label>
              <input
                type="text"
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                placeholder="Optional"
                className="w-full px-3 py-2 bg-transparent border border-neutral-200 dark:border-neutral-800 rounded-xl focus:border-neutral-900 dark:focus:border-white focus:outline-none transition-colors"
              />
            </div>
            <div>
              <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-1">
                Date
              </label>
              <input
                type="date"
                value={date}
                onChange={(e) => setDate(e.target.value)}
                className="w-full px-3 py-2 bg-transparent border border-neutral-200 dark:border-neutral-800 rounded-xl focus:border-neutral-900 dark:focus:border-white focus:outline-none transition-colors"
              />
            </div>
          </div>

          <div>
            <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-1">
              Content *
            </label>
            <textarea
              value={content}
              onChange={(e) => setContent(e.target.value)}
              rows={4}
              placeholder="Enter your health notes here..."
              className="w-full px-3 py-2 bg-transparent border border-neutral-200 dark:border-neutral-800 rounded-xl focus:border-neutral-900 dark:focus:border-white focus:outline-none transition-colors resize-none"
            />
          </div>

          <div className="flex justify-end gap-2">
            <button type="button" onClick={() => setShowForm(false)} className="px-3 py-1.5 text-neutral-600 dark:text-neutral-400">
              Cancel
            </button>
            <button type="submit" className={ACTION_PILL_CLS}>
              Add note
            </button>
          </div>
        </form>
      )}

      {isLoading ? (
        <p className="text-neutral-500">Loading...</p>
      ) : !notes?.length ? (
        !showForm && (
          <EmptyState
            bare
            title="No notes yet"
            body="Allergies, surgeries, medications, lifestyle — anything about your health that isn't a condition."
            actions={[{ label: 'New note', onClick: () => setShowForm(true) }]}
          />
        )
      ) : (
        <div className={ROW_LIST_CLS}>
          {notes.map((note) => (
            <div key={note.id} className={ROW_CLS}>
              <div className="flex items-start justify-between w-full gap-3">
                <div className="flex-1 min-w-0">
                  <div className="flex items-center gap-2 mb-1">
                    <span className={TYPE_TAG_CLS}>
                      {getNoteTypeLabel(note.note_type)}
                    </span>
                    {note.date && (
                      <span className="text-[10px] tabular-nums text-neutral-400 dark:text-neutral-500">
                        {formatDay(note.date)}
                      </span>
                    )}
                  </div>
                  {note.title && (
                    <h4 className="font-medium text-neutral-900 dark:text-white">{note.title}</h4>
                  )}
                  <p className="prose-body text-[15px] text-neutral-600 dark:text-neutral-400 whitespace-pre-wrap">{note.content}</p>
                </div>
                <button
                  onClick={() => deleteNote.mutate(note.id)}
                  aria-label={`Delete ${note.title || 'note'}`}
                  className="p-1 ml-2 shrink-0 text-neutral-400 hover:text-red-500 sm:opacity-0 sm:group-hover:opacity-100 transition-opacity"
                >
                  <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
                  </svg>
                </button>
              </div>
            </div>
          ))}
        </div>
      )}
    </Module>
  )
}
