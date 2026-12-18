import { useEffect, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { FIELD_CLS } from './common/controls'

/** The session note, editable in place.
 *
 * Lives here rather than in a page because a workout is read from two places
 * — the sheet you get by tapping one in the list, and the full page a
 * wikilink opens. The first version of this shipped only to the page, which
 * is the one nobody opens, so the notes stayed invisible.
 *
 * Autosaves on blur, like the logger's per-exercise field: no save button to
 * forget, and no modal for one paragraph.
 */
export function WorkoutNote({
  workoutId,
  initial,
  compact = false,
}: {
  workoutId: number | string
  initial: string
  compact?: boolean
}) {
  const qc = useQueryClient()
  const [value, setValue] = useState(initial)
  const [editing, setEditing] = useState(false)
  useEffect(() => { if (!editing) setValue(initial) }, [initial, editing])

  const save = useMutation({
    mutationFn: async (notes: string) => {
      const res = await fetch(`/api/workouts/log/${workoutId}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'include',
        body: JSON.stringify({ notes }),
      })
      if (!res.ok) throw new Error('Failed to save note')
      return res.json()
    },
    onSuccess: () => {
      // Both readers of a workout, plus the exercise charts that now show
      // notes beside the line.
      qc.invalidateQueries({ queryKey: ['workouts', 'detail'] })
      qc.invalidateQueries({ queryKey: ['workout-detail'] })
      qc.invalidateQueries({ queryKey: ['workouts', 'exercise-progress'] })
    },
  })

  if (!editing && !value) {
    return (
      <button
        onClick={() => setEditing(true)}
        className={`${compact ? 'text-xs' : 'text-sm'} text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white`}
      >
        + Add a note
      </button>
    )
  }

  return (
    <div>
      <textarea
        value={value}
        autoFocus={editing && !initial}
        onChange={(e) => setValue(e.target.value)}
        onFocus={() => setEditing(true)}
        onBlur={() => {
          setEditing(false)
          if (value !== initial) save.mutate(value)
        }}
        rows={Math.max(2, Math.min(8, value.split('\n').length + 1))}
        placeholder="How did it go?"
        className={`${FIELD_CLS} w-full ${compact ? 'text-xs' : 'text-sm'} whitespace-pre-wrap`}
      />
      {save.isError && (
        <p className="text-xs text-neutral-500 dark:text-neutral-400 mt-1">
          Couldn't save that note.
        </p>
      )}
    </div>
  )
}
