import { useState } from 'react'
import { ACTION_PILL_CLS } from '../common/controls'
import { useProfile, useUpdateProfile } from '../../hooks/useHealthHistory'
import { useUnits } from '../../hooks/useUnits'
import { formatHeight, heightInput } from '../../lib/units'
import { heightSave } from '../../lib/heightForm'
import { formatDay } from '../../lib/datetime'
import { Module, ROW_LIST_CLS, FIELD_LABEL_CLS } from './shared'

// Basic Info Section (Date of Birth)
export function BasicInfoSection() {
  const { data: profile, isLoading } = useProfile()
  const updateProfile = useUpdateProfile()
  const [dateOfBirth, setDateOfBirth] = useState('')
  const [isEditing, setIsEditing] = useState(false)
  const [height, setHeight] = useState('')
  // Inches, when the height unit is ft-in (HUD-425); `height` is then feet.
  const [heightIn, setHeightIn] = useState('')
  const [heightError, setHeightError] = useState<string | null>(null)
  const hu = useUnits().height
  const [isEditingHeight, setIsEditingHeight] = useState(false)
  const [education, setEducation] = useState('')
  const [isEditingEducation, setIsEditingEducation] = useState(false)
  const [website, setWebsite] = useState('')
  const [isEditingWebsite, setIsEditingWebsite] = useState(false)

  // Initialize from profile data
  const currentDob = profile?.date_of_birth || ''
  const currentHeight = profile?.height_cm ?? null
  const currentEducation = profile?.education || ''
  const currentWebsite = profile?.website || ''

  const handleSave = async () => {
    await updateProfile.mutateAsync({ date_of_birth: dateOfBirth || undefined })
    setIsEditing(false)
  }

  const handleSaveHeight = async () => {
    const next = heightSave(height, heightIn, hu, currentHeight)
    if (next.kind === 'error') { setHeightError(next.message); return }
    setHeightError(null)
    if (next.kind === 'save') await updateProfile.mutateAsync({ height_cm: next.cm })
    setIsEditingHeight(false)
  }

  const handleSaveEducation = async () => {
    if (!education.trim()) return
    await updateProfile.mutateAsync({ education: education.trim() })
    setIsEditingEducation(false)
  }

  const handleSaveWebsite = async () => {
    if (!website.trim()) return
    await updateProfile.mutateAsync({ website: website.trim() })
    setIsEditingWebsite(false)
  }

  const calculateAge = (dob: string): number => {
    const birthDate = new Date(dob)
    const today = new Date()
    let age = today.getFullYear() - birthDate.getFullYear()
    const monthDiff = today.getMonth() - birthDate.getMonth()
    if (monthDiff < 0 || (monthDiff === 0 && today.getDate() < birthDate.getDate())) {
      age--
    }
    return age
  }

  if (isLoading) {
    return <p className="text-neutral-500">Loading...</p>
  }

  return (
    <Module title="Basic Information">
      <div className={ROW_LIST_CLS}>
        <div className="flex items-center justify-between gap-3 py-3">
          <div>
            <label className={FIELD_LABEL_CLS}>
              Date of Birth
            </label>
            {isEditing ? (
              <input
                type="date"
                value={dateOfBirth || currentDob}
                onChange={(e) => setDateOfBirth(e.target.value)}
                className="mt-1 px-3 py-2 bg-transparent border border-neutral-200 dark:border-neutral-800 rounded-xl focus:border-neutral-900 dark:focus:border-white focus:outline-none transition-colors"
              />
            ) : (
              <div className="mt-1">
                {currentDob ? (
                  <span className="text-neutral-900 dark:text-white">
                    {formatDay(currentDob, {
                      year: 'numeric',
                      month: 'long',
                      day: 'numeric',
                    })}
                    <span className="text-neutral-500 dark:text-neutral-400 ml-2">
                      ({calculateAge(currentDob)} years old)
                    </span>
                  </span>
                ) : (
                  <span className="text-neutral-500 dark:text-neutral-400 italic">Not set</span>
                )}
              </div>
            )}
          </div>
          <div>
            {isEditing ? (
              <div className="flex gap-2">
                <button
                  onClick={() => {
                    setIsEditing(false)
                    setDateOfBirth('')
                  }}
                  className="px-3 py-1.5 text-neutral-600 dark:text-neutral-400"
                >
                  Cancel
                </button>
                <button
                  onClick={handleSave}
                  className={ACTION_PILL_CLS}
                >
                  Save
                </button>
              </div>
            ) : (
              <button
                onClick={() => {
                  setDateOfBirth(currentDob)
                  setIsEditing(true)
                }}
                className="text-sm text-neutral-900 dark:text-white hover:opacity-60"
              >
                {currentDob ? 'Edit' : 'Add'}
              </button>
            )}
          </div>
        </div>

        <div className="flex items-center justify-between gap-3 py-3">
          <div>
            <label className={FIELD_LABEL_CLS}>
              Height
            </label>
            {isEditingHeight ? (
              <div className="mt-1 flex items-center gap-2">
                {hu === 'ftin' ? (
                  <>
                    <input
                      type="number"
                      inputMode="numeric"
                      min={3}
                      max={8}
                      value={height}
                      onChange={(e) => setHeight(e.target.value)}
                      placeholder="ft"
                      aria-label="Feet"
                      className="w-16 px-3 py-2 bg-transparent border border-neutral-200 dark:border-neutral-800 rounded-xl focus:border-neutral-900 dark:focus:border-white focus:outline-none transition-colors"
                    />
                    <span className="text-sm text-neutral-500 dark:text-neutral-400">ft</span>
                    <input
                      type="number"
                      inputMode="numeric"
                      min={0}
                      max={11}
                      value={heightIn}
                      onChange={(e) => setHeightIn(e.target.value)}
                      placeholder="in"
                      aria-label="Inches"
                      className="w-16 px-3 py-2 bg-transparent border border-neutral-200 dark:border-neutral-800 rounded-xl focus:border-neutral-900 dark:focus:border-white focus:outline-none transition-colors"
                    />
                    <span className="text-sm text-neutral-500 dark:text-neutral-400">in</span>
                  </>
                ) : (
                  <>
                    <input
                      type="number"
                      step="0.5"
                      min={100}
                      max={250}
                      value={height}
                      onChange={(e) => setHeight(e.target.value)}
                      placeholder="e.g. 183"
                      className="w-28 px-3 py-2 bg-transparent border border-neutral-200 dark:border-neutral-800 rounded-xl focus:border-neutral-900 dark:focus:border-white focus:outline-none transition-colors"
                    />
                    <span className="text-sm text-neutral-500 dark:text-neutral-400">cm</span>
                  </>
                )}
              </div>
            ) : null}
            {isEditingHeight && heightError && (
              <p role="alert" className="mt-1 text-xs text-red-600 dark:text-red-400">{heightError}</p>
            )}
            {isEditingHeight ? null : (
              <div className="mt-1">
                {currentHeight ? (
                  <span className="text-neutral-900 dark:text-white tabular-nums">
                    {formatHeight(currentHeight, hu)}
                  </span>
                ) : (
                  <span className="text-neutral-500 dark:text-neutral-400 italic">Not set</span>
                )}
              </div>
            )}
          </div>
          <div>
            {isEditingHeight ? (
              <div className="flex gap-2">
                <button
                  onClick={() => {
                    setIsEditingHeight(false)
                    setHeight('')
                    setHeightIn('')
                    setHeightError(null)
                  }}
                  className="px-3 py-1.5 text-neutral-600 dark:text-neutral-400"
                >
                  Cancel
                </button>
                <button
                  onClick={handleSaveHeight}
                  className={ACTION_PILL_CLS}
                >
                  Save
                </button>
              </div>
            ) : (
              <button
                onClick={() => {
                  const start = heightInput(currentHeight, hu)
                  setHeight(start.value)
                  setHeightIn(start.in)
                  setIsEditingHeight(true)
                }}
                className="text-sm text-neutral-900 dark:text-white hover:opacity-60"
              >
                {currentHeight ? 'Edit' : 'Add'}
              </button>
            )}
          </div>
        </div>

        <div className="flex items-center justify-between gap-3 py-3">
          <div className="flex-1 min-w-0 pr-3">
            <label className={FIELD_LABEL_CLS}>
              Education
            </label>
            {isEditingEducation ? (
              <input
                type="text"
                value={education}
                onChange={(e) => setEducation(e.target.value)}
                placeholder="e.g. left school at 16, BSc, PhD…"
                className="mt-1 w-full px-3 py-2 bg-transparent border border-neutral-200 dark:border-neutral-800 rounded-xl focus:border-neutral-900 dark:focus:border-white focus:outline-none transition-colors"
              />
            ) : (
              <div className="mt-1">
                {currentEducation ? (
                  <span className="text-neutral-900 dark:text-white">{currentEducation}</span>
                ) : (
                  <span className="text-neutral-500 dark:text-neutral-400 italic">Not set</span>
                )}
              </div>
            )}
          </div>
          <div className="shrink-0">
            {isEditingEducation ? (
              <div className="flex gap-2">
                <button
                  onClick={() => {
                    setIsEditingEducation(false)
                    setEducation('')
                  }}
                  className="px-3 py-1.5 text-neutral-600 dark:text-neutral-400"
                >
                  Cancel
                </button>
                <button
                  onClick={handleSaveEducation}
                  className={ACTION_PILL_CLS}
                >
                  Save
                </button>
              </div>
            ) : (
              <button
                onClick={() => {
                  setEducation(currentEducation)
                  setIsEditingEducation(true)
                }}
                className="text-sm text-neutral-900 dark:text-white hover:opacity-60"
              >
                {currentEducation ? 'Edit' : 'Add'}
              </button>
            )}
          </div>
        </div>

        <div className="flex items-center justify-between gap-3 py-3">
          <div className="flex-1 min-w-0 pr-3">
            <label className={FIELD_LABEL_CLS}>
              Personal website
            </label>
            {isEditingWebsite ? (
              <input
                type="url"
                value={website}
                onChange={(e) => setWebsite(e.target.value)}
                placeholder="e.g. example.com"
                className="mt-1 w-full px-3 py-2 bg-transparent border border-neutral-200 dark:border-neutral-800 rounded-xl focus:border-neutral-900 dark:focus:border-white focus:outline-none transition-colors"
              />
            ) : (
              <div className="mt-1">
                {currentWebsite ? (
                  <a
                    href={currentWebsite.startsWith('http') ? currentWebsite : `https://${currentWebsite}`}
                    target="_blank"
                    rel="noreferrer"
                    className="text-neutral-900 dark:text-white underline underline-offset-2 decoration-neutral-300 dark:decoration-neutral-600 hover:decoration-current"
                  >
                    {currentWebsite}
                  </a>
                ) : (
                  <span className="text-neutral-500 dark:text-neutral-400 italic">Not set</span>
                )}
              </div>
            )}
          </div>
          <div className="shrink-0">
            {isEditingWebsite ? (
              <div className="flex gap-2">
                <button
                  onClick={() => {
                    setIsEditingWebsite(false)
                    setWebsite('')
                  }}
                  className="px-3 py-1.5 text-neutral-600 dark:text-neutral-400"
                >
                  Cancel
                </button>
                <button
                  onClick={handleSaveWebsite}
                  className={ACTION_PILL_CLS}
                >
                  Save
                </button>
              </div>
            ) : (
              <button
                onClick={() => {
                  setWebsite(currentWebsite)
                  setIsEditingWebsite(true)
                }}
                className="text-sm text-neutral-900 dark:text-white hover:opacity-60"
              >
                {currentWebsite ? 'Edit' : 'Add'}
              </button>
            )}
          </div>
        </div>
      </div>
    </Module>
  )
}

