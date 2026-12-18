// The four mood questionnaires as people see them. Internal keys (`phq9`, ...)
// stay as the API and database know them; the clinical name appears only in
// `basedOn`, which the subtitles and the "About these check-ins" section show.

export type MoodCheckKey = 'phq9' | 'gad7' | 'asrm' | 'shaps'

export interface MoodCheck {
  key: MoodCheckKey
  /** The primary label, everywhere a person sees the questionnaire. */
  name: string
  /** What it asks about and for how long, ending in the clinical name. */
  subtitle: string
  /** One sentence on what it measures. */
  measures: string
  basedOn: string
  questions: number
  minutes: string
  window: string
  cadence: string
  /** Highest possible score. */
  max: number
}

export const MOOD_CHECKS: readonly MoodCheck[] = [
  {
    key: 'phq9',
    name: 'Low mood check',
    subtitle: 'Depression symptoms, past 2 weeks · based on the PHQ-9',
    measures: 'How often low mood, loss of interest, poor sleep or low energy have bothered you.',
    basedOn: 'PHQ-9',
    questions: 9,
    minutes: '2 minutes',
    window: 'Past 2 weeks',
    cadence: 'Every 2 weeks',
    max: 27,
  },
  {
    key: 'gad7',
    name: 'Anxiety check',
    subtitle: 'Worry and anxiety, past 2 weeks · based on the GAD-7',
    measures: 'How often worry, nervousness or feeling on edge have bothered you.',
    basedOn: 'GAD-7',
    questions: 7,
    minutes: '1 minute',
    window: 'Past 2 weeks',
    cadence: 'Every 2 weeks',
    max: 21,
  },
  {
    key: 'asrm',
    name: 'High mood & energy check',
    subtitle: 'Elevated mood, energy and sleep need, past week · based on the ASRM',
    measures: 'Whether your mood, confidence, sleep need, talkativeness and activity have run higher than usual.',
    basedOn: 'ASRM',
    questions: 5,
    minutes: '1 minute',
    window: 'Past week',
    cadence: 'Weekly',
    max: 20,
  },
  {
    key: 'shaps',
    name: 'Enjoyment check',
    subtitle: 'How much you can enjoy everyday things, past week · based on the SHAPS',
    measures: 'How much pleasure you would take in everyday things like food, company and hobbies.',
    basedOn: 'SHAPS',
    questions: 14,
    minutes: '3 minutes',
    window: 'Past week',
    cadence: 'Every 2 weeks',
    max: 42,
  },
]

export const MOOD_CHECK_BY_KEY: Record<MoodCheckKey, MoodCheck> = Object.fromEntries(
  MOOD_CHECKS.map((c) => [c.key, c]),
) as Record<MoodCheckKey, MoodCheck>

/** "8 · mild": the score with its band label beside it. */
export function scoreWithBand(score: number, bandLabel: string): string {
  return `${score} · ${bandLabel.toLowerCase()}`
}
