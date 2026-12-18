import { useState } from 'react'
import {
  usePersonalConditions,
  useCreatePersonalCondition,
  useUpdatePersonalCondition,
  useDeletePersonalCondition,
  COMMON_CONDITIONS,
  CONDITION_STATUS,
  getStatusLabel,
  type PersonalCondition,
} from '../../hooks/useHealthHistory'
import { ACTION_PILL_CLS, INLINE_FORM_CLS } from '../common/controls'
import { EmptyState } from '../common/EmptyState'
import { Module, ROW_LIST_CLS, ROW_CLS, ROW_ACTIONS_CLS } from './shared'

// Personal Conditions Section
export function PersonalConditionsSection() {
  const { data: conditions, isLoading } = usePersonalConditions()
  const createCondition = useCreatePersonalCondition()
  const updateCondition = useUpdatePersonalCondition()
  const deleteCondition = useDeletePersonalCondition()

  const [showForm, setShowForm] = useState(false)
  // The same form adds and edits: a second one would drift from the first,
  // and the fields are identical.
  const [editingId, setEditingId] = useState<number | null>(null)
  const [condition, setCondition] = useState('')
  const [customCondition, setCustomCondition] = useState('')
  const [diagnosedYear, setDiagnosedYear] = useState('')
  const [status, setStatus] = useState('active')
  const [treatment, setTreatment] = useState('')
  const [notes, setNotes] = useState('')

  const resetForm = () => {
    setShowForm(false)
    setEditingId(null)
    setCondition('')
    setCustomCondition('')
    setDiagnosedYear('')
    setStatus('active')
    setTreatment('')
    setNotes('')
  }

  const startEdit = (c: PersonalCondition) => {
    // A condition recorded as free text isn't in the common list, so it goes
    // to Other with the name carried across rather than being blanked.
    const known = COMMON_CONDITIONS.includes(c.condition)
    setEditingId(c.id)
    setCondition(known ? c.condition : 'Other')
    setCustomCondition(known ? '' : c.condition)
    setDiagnosedYear(c.diagnosed_year ? String(c.diagnosed_year) : '')
    setStatus(c.status || 'active')
    setTreatment(c.treatment || '')
    setNotes(c.notes || '')
    setShowForm(true)
  }

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    const conditionName = condition === 'Other' ? customCondition : condition
    if (!conditionName) return

    const payload = {
      condition: conditionName,
      diagnosed_year: diagnosedYear ? parseInt(diagnosedYear) : undefined,
      status,
      treatment: treatment || undefined,
      notes: notes || undefined,
    }
    if (editingId != null) {
      await updateCondition.mutateAsync({ id: editingId, ...payload })
    } else {
      await createCondition.mutateAsync(payload)
    }

    resetForm()
  }

  return (
    <Module
      title="Your Medical Conditions"
      action={
        !showForm && !!conditions?.length && (
          <button onClick={() => setShowForm(true)} className={ACTION_PILL_CLS}>
            New condition
          </button>
        )
      }
    >

      {showForm && (
        <form onSubmit={handleSubmit} className={INLINE_FORM_CLS}>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            <div>
              <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-1">
                Condition *
              </label>
              <select
                value={condition}
                onChange={(e) => setCondition(e.target.value)}
                className="w-full px-3 py-2 bg-transparent border border-neutral-200 dark:border-neutral-800 rounded-xl focus:border-neutral-900 dark:focus:border-white focus:outline-none transition-colors"
              >
                <option value="">Select...</option>
                {COMMON_CONDITIONS.map((c) => (
                  <option key={c} value={c}>{c}</option>
                ))}
              </select>
            </div>
            <div>
              <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-1">
                Status
              </label>
              <select
                value={status}
                onChange={(e) => setStatus(e.target.value)}
                className="w-full px-3 py-2 bg-transparent border border-neutral-200 dark:border-neutral-800 rounded-xl focus:border-neutral-900 dark:focus:border-white focus:outline-none transition-colors"
              >
                {CONDITION_STATUS.map((s) => (
                  <option key={s.value} value={s.value}>{s.label}</option>
                ))}
              </select>
            </div>
          </div>

          {condition === 'Other' && (
            <div>
              <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-1">
                Specify Condition *
              </label>
              <input
                type="text"
                value={customCondition}
                onChange={(e) => setCustomCondition(e.target.value)}
                className="w-full px-3 py-2 bg-transparent border border-neutral-200 dark:border-neutral-800 rounded-xl focus:border-neutral-900 dark:focus:border-white focus:outline-none transition-colors"
              />
            </div>
          )}

          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            <div>
              <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-1">
                Year Diagnosed
              </label>
              <input
                type="number"
                value={diagnosedYear}
                onChange={(e) => setDiagnosedYear(e.target.value)}
                placeholder="e.g., 2020"
                className="w-full px-3 py-2 bg-transparent border border-neutral-200 dark:border-neutral-800 rounded-xl focus:border-neutral-900 dark:focus:border-white focus:outline-none transition-colors"
              />
            </div>
            <div>
              <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-1">
                Treatment
              </label>
              <input
                type="text"
                value={treatment}
                onChange={(e) => setTreatment(e.target.value)}
                placeholder="Current treatment if any"
                className="w-full px-3 py-2 bg-transparent border border-neutral-200 dark:border-neutral-800 rounded-xl focus:border-neutral-900 dark:focus:border-white focus:outline-none transition-colors"
              />
            </div>
          </div>

          <div>
            <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-1">
              Notes
            </label>
            <input
              type="text"
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
              placeholder="Additional details"
              className="w-full px-3 py-2 bg-transparent border border-neutral-200 dark:border-neutral-800 rounded-xl focus:border-neutral-900 dark:focus:border-white focus:outline-none transition-colors"
            />
          </div>

          <div className="flex justify-end gap-2">
            <button type="button" onClick={resetForm} className="px-3 py-1.5 text-neutral-600 dark:text-neutral-400">
              Cancel
            </button>
            <button type="submit" className={ACTION_PILL_CLS}>
              {editingId != null ? 'Save condition' : 'Add condition'}
            </button>
          </div>
        </form>
      )}

      {isLoading ? (
        <p className="text-neutral-500">Loading...</p>
      ) : !conditions?.length ? (
        !showForm && (
          <EmptyState
            bare
            title="No conditions yet"
            body="Diagnoses you've had, current or past, and the year of each."
            actions={[{ label: 'New condition', onClick: () => setShowForm(true) }]}
          />
        )
      ) : (
        <div className={ROW_LIST_CLS}>
          {conditions.map((c) => (
            <div key={c.id} className={ROW_CLS}>
              <div className="min-w-0">
                <div className="flex items-baseline gap-2 flex-wrap">
                  <span className="font-medium text-neutral-900 dark:text-white">{c.condition}</span>
                  {/* Coloured text, not a filled capsule — a saturated block in
                      every row is the loudest thing on the page and says the
                      least. */}
                  <span className={`text-[10px] uppercase tracking-[0.14em] ${
                    c.status === 'active' ? 'text-red-600 dark:text-red-400' :
                    c.status === 'managed' ? 'text-amber-600 dark:text-amber-400' :
                    'text-green-700 dark:text-green-400'
                  }`}>
                    {getStatusLabel(c.status)}
                  </span>
                </div>
                <div className="text-sm text-neutral-500 dark:text-neutral-400 mt-0.5">
                  {c.diagnosed_year && <span>Diagnosed {c.diagnosed_year}</span>}
                  {c.treatment && <span className="ml-3">Treatment: {c.treatment}</span>}
                </div>
                {c.notes && <p className="prose-body text-[13px] text-neutral-400 dark:text-neutral-500 mt-0.5">{c.notes}</p>}
              </div>
              <div className={ROW_ACTIONS_CLS}>
                <button
                  onClick={() => startEdit(c)}
                  aria-label={`Edit ${c.condition}`}
                  className="p-1 text-neutral-400 hover:text-neutral-900 dark:hover:text-white"
                >
                  <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M11 5H6a2 2 0 00-2 2v11a2 2 0 002 2h11a2 2 0 002-2v-5m-1.414-9.414a2 2 0 112.828 2.828L11.828 15H9v-2.828l8.586-8.586z" />
                  </svg>
                </button>
                <button
                  onClick={() => deleteCondition.mutate(c.id)}
                  aria-label={`Delete ${c.condition}`}
                  className="p-1 text-neutral-400 hover:text-red-500"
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

