import type { Detected } from '../../lib/importDetect'

/** A file the hub has identified (and, where it asked, had confirmed),
 *  handed to the row that imports it. `id` changes per hand-off, so the
 *  same file chosen twice starts twice. */
export interface Incoming {
  id: number
  file: File
  detected: Detected
  /** Strong only: the "Replace my Strong workouts" switch was on. */
  replace?: boolean
}

/** Every row's file handler: a drop or a pick, back to the hub. */
export type OnFiles = (files: File[], method: 'drop' | 'picker') => void
