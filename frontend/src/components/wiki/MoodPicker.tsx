import { useState } from 'react'
import { MOOD_EMOJI, MOOD_LABEL, MOOD_VALUES, useSetWikiMood, type WikiMood } from '../../hooks/useWiki'

/** The daily note's mood, set from its emoji. On the daily-note page and
 *  the dashboard's Diary card (HUD-420), where it sits at the right edge and
 *  opens inward (`align="right"`). 44px targets: it's tapped on a phone. */
export function MoodPicker({ title, current, align = 'left', disabled = false }: {
  title: string
  current: WikiMood | null
  align?: 'left' | 'right'
  disabled?: boolean
}) {
  const setMood = useSetWikiMood()
  const [open, setOpen] = useState(false)

  return (
    <span className="relative inline-flex">
      <button
        type="button"
        onClick={() => setOpen(o => !o)}
        disabled={disabled}
        title={current ? `Mood: ${MOOD_LABEL[current]} — click to change` : 'Set mood'}
        className={`h-11 w-11 inline-flex items-center justify-center font-emoji text-2xl leading-none rounded hover:bg-neutral-100 dark:hover:bg-neutral-700 ${current ? '' : 'opacity-40 hover:opacity-100'}`}
      >
        {current ? MOOD_EMOJI[current] : '😊'}
      </button>
      {open && (
        <div
          onMouseLeave={() => setOpen(false)}
          className={`absolute ${align === 'right' ? 'right-0' : 'left-0'} top-full mt-1 z-20 flex gap-1 p-1 bg-white dark:bg-black border border-neutral-200 dark:border-neutral-800 rounded-xl`}
        >
          {MOOD_VALUES.map(m => (
            <button
              key={m}
              type="button"
              onClick={async () => {
                await setMood.mutateAsync({ title, mood: m })
                setOpen(false)
              }}
              title={MOOD_LABEL[m]}
              className={`min-h-11 min-w-11 inline-flex items-center justify-center font-emoji text-2xl leading-none rounded hover:bg-neutral-100 dark:hover:bg-neutral-700 ${
                current === m ? 'ring-2 ring-neutral-900 dark:ring-white' : ''
              }`}
            >
              {MOOD_EMOJI[m]}
            </button>
          ))}
          {current && (
            <button
              type="button"
              onClick={async () => {
                await setMood.mutateAsync({ title, mood: null })
                setOpen(false)
              }}
              title="Clear mood"
              className="text-sm px-2 text-neutral-500 hover:text-neutral-800 dark:hover:text-neutral-100"
            >
              ✕
            </button>
          )}
        </div>
      )}
    </span>
  )
}
