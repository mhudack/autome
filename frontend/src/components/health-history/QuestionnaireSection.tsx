import { useEffect, useState } from 'react'
import {
  useQuestionnaire,
  useSaveQuestionnaire,
  QUESTIONNAIRE_QUESTIONS,
  type QuestionnaireAnswer,
} from '../../hooks/useHealthHistory'
import { ACTION_PILL_CLS } from '../common/controls'
import { Module, ROW_LIST_CLS } from './shared'

// Questionnaire Section
export function QuestionnaireSection() {
  const { data: savedAnswers, isLoading } = useQuestionnaire()
  const saveAnswers = useSaveQuestionnaire()
  const [answers, setAnswers] = useState<Record<string, { answer: string; details: string }>>({})
  const [hasChanges, setHasChanges] = useState(false)

  // Was useState(() => ...), which runs its initialiser once at mount — when
  // the query hasn't resolved and savedAnswers is still undefined. So the form
  // never loaded: twelve answers in the database, twelve empty selects on the
  // page, and no way to tell them apart from never having answered.
  useEffect(() => {
    if (!savedAnswers) return
    if (hasChanges) return          // don't clobber edits in progress on a refetch
    const initial: Record<string, { answer: string; details: string }> = {}
    savedAnswers.forEach((a) => {
      initial[a.question_key] = { answer: a.answer, details: a.details || '' }
    })
    setAnswers(initial)
  }, [savedAnswers, hasChanges])

  const handleChange = (key: string, answer: string, details: string = '') => {
    setAnswers((prev) => ({ ...prev, [key]: { answer, details } }))
    setHasChanges(true)
  }

  const handleSave = async () => {
    const toSave: QuestionnaireAnswer[] = Object.entries(answers).map(([key, val]) => ({
      question_key: key,
      answer: val.answer,
      details: val.details || undefined,
    }))
    await saveAnswers.mutateAsync(toSave)
    setHasChanges(false)
  }

  if (isLoading) return <p className="text-neutral-500">Loading...</p>

  return (
    <Module
      title="Health Questionnaire"
      action={
        hasChanges && (
          <button onClick={handleSave} className={ACTION_PILL_CLS}>
            Save changes
          </button>
        )
      }
    >

      <div className={ROW_LIST_CLS}>
        {QUESTIONNAIRE_QUESTIONS.map((q) => {
          const value = answers[q.key] || { answer: '', details: '' }

          return (
            <div key={q.key} className="py-3">
              <label className="block text-sm text-neutral-700 dark:text-neutral-300 mb-2">
                {q.question}
              </label>

              {q.type === 'select' && (
                <select
                  value={value.answer}
                  onChange={(e) => handleChange(q.key, e.target.value)}
                  className="w-full md:w-64 px-3 py-2 bg-transparent border border-neutral-200 dark:border-neutral-800 rounded-xl focus:border-neutral-900 dark:focus:border-white focus:outline-none transition-colors"
                >
                  <option value="">Select...</option>
                  {q.options?.map((opt) => (
                    <option key={opt} value={opt}>{opt}</option>
                  ))}
                </select>
              )}

              {q.type === 'yesno_details' && (
                <div className="space-y-2">
                  <div className="flex gap-4">
                    <label className="flex items-center gap-2">
                      <input
                        type="radio"
                        name={q.key}
                        checked={value.answer === 'Yes'}
                        onChange={() => handleChange(q.key, 'Yes', value.details)}
                        className="text-neutral-900 dark:text-white"
                      />
                      <span className="text-sm">Yes</span>
                    </label>
                    <label className="flex items-center gap-2">
                      <input
                        type="radio"
                        name={q.key}
                        checked={value.answer === 'No'}
                        onChange={() => handleChange(q.key, 'No', '')}
                        className="text-neutral-900 dark:text-white"
                      />
                      <span className="text-sm">No</span>
                    </label>
                  </div>
                  {value.answer === 'Yes' && (
                    <input
                      type="text"
                      value={value.details}
                      onChange={(e) => handleChange(q.key, 'Yes', e.target.value)}
                      placeholder="Please provide details..."
                      className="w-full px-3 py-2 bg-transparent border border-neutral-200 dark:border-neutral-800 rounded-xl focus:border-neutral-900 dark:focus:border-white focus:outline-none transition-colors text-sm"
                    />
                  )}
                </div>
              )}
            </div>
          )
        })}
      </div>
    </Module>
  )
}

