import { useState } from 'react'
import {
  useFamilyHistory,
  useCreateFamilyCondition,
  useUpdateFamilyCondition,
  useDeleteFamilyCondition,
  FAMILY_RELATIONS,
  COMMON_CONDITIONS,
  getRelationLabel,
  type FamilyCondition,
} from '../../hooks/useHealthHistory'
import { ACTION_PILL_CLS, INLINE_FORM_CLS } from '../common/controls'
import { EmptyState } from '../common/EmptyState'
import { Module, ROW_LIST_CLS, ROW_CLS, ROW_ACTIONS_CLS, TYPE_TAG_CLS } from './shared'

// Family History Section
export function FamilyHistorySection() {
  const { data: conditions, isLoading } = useFamilyHistory()
  const createCondition = useCreateFamilyCondition()
  const updateCondition = useUpdateFamilyCondition()
  const deleteCondition = useDeleteFamilyCondition()

  const [showForm, setShowForm] = useState(false)
  const [editingCondition, setEditingCondition] = useState<FamilyCondition | null>(null)
  const [relation, setRelation] = useState('')
  const [condition, setCondition] = useState('')
  const [customCondition, setCustomCondition] = useState('')
  const [ageOfOnset, setAgeOfOnset] = useState('')
  const [notes, setNotes] = useState('')

  const resetForm = () => {
    setShowForm(false)
    setEditingCondition(null)
    setRelation('')
    setCondition('')
    setCustomCondition('')
    setAgeOfOnset('')
    setNotes('')
  }

  const startEditing = (c: FamilyCondition) => {
    setEditingCondition(c)
    setRelation(c.relation)
    const isCommon = COMMON_CONDITIONS.includes(c.condition)
    setCondition(isCommon ? c.condition : 'Other')
    setCustomCondition(isCommon ? '' : c.condition)
    setAgeOfOnset(c.age_of_onset ? String(c.age_of_onset) : '')
    setNotes(c.notes || '')
    setShowForm(true)
  }

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    const conditionName = condition === 'Other' ? customCondition : condition
    if (!relation || !conditionName) return

    if (editingCondition) {
      await updateCondition.mutateAsync({
        id: editingCondition.id,
        relation,
        condition: conditionName,
        age_of_onset: ageOfOnset ? parseInt(ageOfOnset) : undefined,
        notes: notes || undefined,
      })
    } else {
      await createCondition.mutateAsync({
        relation,
        condition: conditionName,
        age_of_onset: ageOfOnset ? parseInt(ageOfOnset) : undefined,
        notes: notes || undefined,
      })
    }

    resetForm()
  }

  // Group by relation
  const grouped = conditions?.reduce((acc, c) => {
    if (!acc[c.relation]) acc[c.relation] = []
    acc[c.relation].push(c)
    return acc
  }, {} as Record<string, FamilyCondition[]>) || {}

  return (
    <Module
      title="Family Medical History"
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
                Family Member *
              </label>
              <select
                value={relation}
                onChange={(e) => setRelation(e.target.value)}
                className="w-full px-3 py-2 bg-transparent border border-neutral-200 dark:border-neutral-800 rounded-xl focus:border-neutral-900 dark:focus:border-white focus:outline-none transition-colors"
              >
                <option value="">Select...</option>
                {FAMILY_RELATIONS.map((r) => (
                  <option key={r.value} value={r.value}>{r.label}</option>
                ))}
              </select>
            </div>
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
                Age of Onset
              </label>
              <input
                type="number"
                value={ageOfOnset}
                onChange={(e) => setAgeOfOnset(e.target.value)}
                placeholder="Optional"
                className="w-full px-3 py-2 bg-transparent border border-neutral-200 dark:border-neutral-800 rounded-xl focus:border-neutral-900 dark:focus:border-white focus:outline-none transition-colors"
              />
            </div>
            <div>
              <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-1">
                Notes
              </label>
              <input
                type="text"
                value={notes}
                onChange={(e) => setNotes(e.target.value)}
                placeholder="Optional"
                className="w-full px-3 py-2 bg-transparent border border-neutral-200 dark:border-neutral-800 rounded-xl focus:border-neutral-900 dark:focus:border-white focus:outline-none transition-colors"
              />
            </div>
          </div>

          <div className="flex justify-end gap-2">
            <button type="button" onClick={resetForm} className="px-3 py-1.5 text-neutral-600 dark:text-neutral-400">
              Cancel
            </button>
            <button type="submit" className={ACTION_PILL_CLS}>
              {editingCondition ? 'Save condition' : 'Add condition'}
            </button>
          </div>
        </form>
      )}

      {isLoading ? (
        <p className="text-neutral-500">Loading...</p>
      ) : Object.keys(grouped).length === 0 ? (
        !showForm && (
          <EmptyState
            bare
            title="No family history yet"
            body="Conditions in your parents, siblings and grandparents, with the age they were diagnosed."
            actions={[{ label: 'New condition', onClick: () => setShowForm(true) }]}
          />
        )
      ) : (
        <div className="space-y-4">
          {Object.entries(grouped).map(([rel, conds]) => (
            <div key={rel}>
              <h4 className={`${TYPE_TAG_CLS} mb-1`}>{getRelationLabel(rel)}</h4>
              <div className={ROW_LIST_CLS}>
                {conds.map((c) => (
                  <div key={c.id} className={ROW_CLS}>
                    <span className="text-sm text-neutral-600 dark:text-neutral-400">
                      {c.condition}
                      {c.age_of_onset && <span className="text-neutral-400"> (age {c.age_of_onset})</span>}
                      {c.notes && <span className="text-neutral-400"> — {c.notes}</span>}
                    </span>
                    <div className={ROW_ACTIONS_CLS}>
                      <button
                        onClick={() => startEditing(c)}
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
            </div>
          ))}
        </div>
      )}
    </Module>
  )
}

