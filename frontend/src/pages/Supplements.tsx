import { useState, useMemo, useEffect, useRef } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { ModalDialog } from '../components/common/ModalDialog'
import {
  useSupplements,
  useCreateSupplement,
  useUpdateSupplement,
  useDeleteSupplement,
  useAllSupplementPeriods,
  useSupplementsContext,
  useScanSupplementLabel,
  useParseSupplementText,
  useResumeSupplement,
  useUploadSupplementImage,
  useRefreshSupplementImage,
  formatDoseSchedule,
  type ActiveIngredient,
  type BloodDrawTick,
  type ScannedLabel,
  type Supplement,
  type SupplementCreate,
  type SupplementDnaBadge,
  type SupplementFilter,
  type SupplementKind,
  type SupplementUpdate,
} from '../hooks/useSupplements'
import { SupplementImage } from '../components/supplements/SupplementImage'
import {
  MobileActionSheet,
  QuickChangeDoseModal,
  StopSupplementModal,
  SUPPLEMENT_FORMS,
  SUPPLEMENT_FREQUENCIES,
} from '../components/supplements/SupplementQuickModals'
import {
  ACTION_PILL_CLS,
  FIELD_CLS,
  INLINE_FORM_CLS,
  SECONDARY_PILL_CLS,
  togglePillCls,
} from '../components/common/controls'
import { EmptyState } from '../components/common/EmptyState'
import { SkeletonBlock } from '../components/common/ModuleSkeleton'
import { formatDay } from '../lib/datetime'

type ViewMode = 'list' | 'schedule'

const DESTRUCTIVE_PILL_CLS =
  'px-3 py-1.5 rounded-full text-[10px] uppercase tracking-[0.12em] font-medium shrink-0 ' +
  'border border-neutral-200 dark:border-neutral-800 text-neutral-600 dark:text-neutral-300 ' +
  'hover:border-red-500 hover:text-red-600 dark:hover:text-red-400 transition-colors disabled:opacity-50'

const ROW_ACTION_CLS =
  'inline-flex items-center justify-center min-h-[36px] sm:min-h-0 px-3 sm:px-2.5 py-1.5 sm:py-1 rounded-full text-[10px] uppercase tracking-[0.12em] font-medium ' +
  'border border-neutral-200 dark:border-neutral-800 text-neutral-700 dark:text-neutral-200 ' +
  'hover:border-neutral-900 dark:hover:border-white transition-colors whitespace-nowrap'

const ROW_ARCHIVE_CLS =
  'inline-flex items-center justify-center min-h-[36px] sm:min-h-0 px-3 sm:px-2.5 py-1.5 sm:py-1 rounded-full text-[10px] uppercase tracking-[0.12em] font-medium ' +
  'border border-neutral-200 dark:border-neutral-800 text-neutral-600 dark:text-neutral-300 ' +
  'hover:border-red-500 hover:text-red-600 dark:hover:text-red-400 transition-colors whitespace-nowrap'

function kindBadgeLabel(kind?: SupplementKind): string | null {
  if (kind === 'prescription') return 'Rx'
  if (kind === 'otc') return 'OTC'
  return null
}

function frequencyLabel(freq?: string | null): string | null {
  if (!freq || freq === 'daily') return null
  return SUPPLEMENT_FREQUENCIES.find((f) => f.value === freq)?.label ?? freq.replace(/_/g, ' ')
}

// =============================================================================
// ROW COMPONENT
// =============================================================================

function SupplementRow({
  supplement,
  dnaBadges,
  intakeTip,
  slotDose,
  onEdit,
  onChangeDose,
  onStop,
  onResume,
  onDelete,
}: {
  supplement: Supplement
  dnaBadges?: SupplementDnaBadge[]
  intakeTip?: string
  /** In AM/PM view, highlight only this slot's dose. */
  slotDose?: string | null
  onEdit: () => void
  onChangeDose: () => void
  onStop: () => void
  onResume: () => void
  onDelete: () => void
}) {
  const isActive = !supplement.end_date
  const kindTag = kindBadgeLabel(supplement.kind)
  const freq = frequencyLabel(supplement.frequency)
  const metaParts = [
    supplement.brand,
    slotDose ?? formatDoseSchedule(supplement),
    supplement.form,
    freq,
  ].filter(Boolean)

  // True cautions/warnings expand automatically so an alarming badge never
  // appears without its plain-English explanation; info notes expand on click.
  const [toggledBadges, setToggledBadges] = useState<Record<string, boolean>>({})
  const badgeKey = (b: SupplementDnaBadge, i: number) => `${b.kind}-${b.gene}-${i}`
  const isBadgeOpen = (b: SupplementDnaBadge, i: number) => {
    const key = badgeKey(b, i)
    if (key in toggledBadges) return toggledBadges[key]
    return b.severity === 'alert' || b.severity === 'warn'
  }
  const toggleBadge = (b: SupplementDnaBadge, i: number) => {
    const key = badgeKey(b, i)
    const currentlyOpen = isBadgeOpen(b, i)
    setToggledBadges((prev) => ({ ...prev, [key]: !currentlyOpen }))
  }

  const openBadges = (dnaBadges ?? [])
    .map((b, i) => ({ b, i, key: badgeKey(b, i) }))
    .filter(({ b, i }) => isBadgeOpen(b, i) && Boolean(b.detail))

  const navigate = useNavigate()
  const [sheetOpen, setSheetOpen] = useState(false)

  return (
    <div className="py-4 px-1 sm:px-2 border-b border-neutral-100 dark:border-neutral-800 last:border-b-0 transition-colors">
      {/* On mobile (< sm), keep thumbnail beside only the title/dose header so
          DNA badges, caution boxes, notes, and actions get the full card width.
          On desktop (sm:+), align everything in the classic left-media column. */}
      <div className="flex items-start gap-3 sm:gap-3.5">
        <Link to={`/supplements/${supplement.id}`} className="shrink-0">
          <SupplementImage src={supplement.image_url} alt={supplement.name} size="sm" />
        </Link>

        <div className="flex-1 min-w-0">
          <div className="flex flex-wrap items-center gap-1.5 sm:gap-2 mb-0.5">
            <h3 className="font-body text-[15px] font-medium text-neutral-900 dark:text-neutral-100">
              <Link
                to={`/supplements/${supplement.id}`}
                className="hover:opacity-65 hover:underline decoration-dotted underline-offset-2"
              >
                {supplement.name}
              </Link>
            </h3>

            {kindTag && (
              <span className="px-1.5 py-0.5 rounded-full text-[9px] uppercase tracking-[0.14em] font-semibold border border-neutral-300 dark:border-neutral-700 text-neutral-700 dark:text-neutral-300">
                {kindTag}
              </span>
            )}

            {!isActive && (
              <span className="text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500">
                {supplement.end_reason === 'paused' ? 'Paused' : 'Past'}
              </span>
            )}

            {/* Desktop inline DNA badges sit beside the title; mobile shows them full-width below */}
            <div className="hidden sm:contents">
              {dnaBadges?.map((b, i) => {
                const isAlert = b.severity === 'alert' || b.severity === 'warn'
                const open = isBadgeOpen(b, i)
                return (
                  <button
                    key={badgeKey(b, i)}
                    type="button"
                    aria-expanded={open}
                    onClick={() => toggleBadge(b, i)}
                    className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[9.5px] uppercase tracking-[0.12em] font-medium border transition-colors ${
                      isAlert
                        ? 'border-red-300 dark:border-red-900/70 text-red-600 dark:text-red-400 hover:border-red-500'
                        : 'border-neutral-200 dark:border-neutral-700 text-neutral-600 dark:text-neutral-300 hover:border-neutral-900 dark:hover:border-white'
                    }`}
                  >
                    <span>{b.label}</span>
                    <span aria-hidden="true" className="text-[8px] opacity-70">
                      {open ? '▴' : '▾'}
                    </span>
                  </button>
                )
              })}
            </div>
          </div>

          <p className="text-sm text-neutral-500 dark:text-neutral-400 tabular-nums">
            {metaParts.join(' · ')}
          </p>

          {(supplement.start_date || supplement.end_date) && (
            <div className="flex flex-wrap items-center gap-2 mt-1 text-xs text-neutral-400 dark:text-neutral-500 tabular-nums">
              {supplement.start_date && <span>Started {formatDay(supplement.start_date)}</span>}
              {supplement.end_date && <span>· Ended {formatDay(supplement.end_date)}</span>}
            </div>
          )}
        </div>
      </div>

      {/* Body & controls: full-width on phone, indented to match thumbnail (64px + 14px gap) on sm:+ */}
      <div className="sm:pl-[78px]">
        {/* Mobile DNA badge pills — full-width row so labels never wrap awkwardly */}
        {dnaBadges && dnaBadges.length > 0 && (
          <div className="flex flex-wrap items-center gap-1.5 mt-2 sm:hidden">
            {dnaBadges.map((b, i) => {
              const isAlert = b.severity === 'alert' || b.severity === 'warn'
              const open = isBadgeOpen(b, i)
              return (
                <button
                  key={badgeKey(b, i)}
                  type="button"
                  aria-expanded={open}
                  onClick={() => toggleBadge(b, i)}
                  className={`inline-flex items-center gap-1.5 min-h-[32px] px-2.5 py-1 rounded-full text-[10px] uppercase tracking-[0.11em] font-medium border text-left leading-snug transition-colors ${
                    isAlert
                      ? 'border-red-300 dark:border-red-900/70 text-red-600 dark:text-red-400'
                      : 'border-neutral-200 dark:border-neutral-700 text-neutral-600 dark:text-neutral-300'
                  }`}
                >
                  <span>{b.label}</span>
                  <span aria-hidden="true" className="text-[8px] opacity-70 shrink-0">
                    {open ? '▴' : '▾'}
                  </span>
                </button>
              )
            })}
          </div>
        )}

        {openBadges.length > 0 && (
          <div className="mt-2 space-y-1.5">
            {openBadges.map(({ b, key }) => {
              const isAlert = b.severity === 'alert' || b.severity === 'warn'
              return (
                <div
                  key={key}
                  className={`rounded-xl border px-3 py-2 space-y-1 ${
                    isAlert
                      ? 'border-red-200 dark:border-red-900/60 bg-red-50/40 dark:bg-red-950/20'
                      : 'border-neutral-200 dark:border-neutral-800 bg-neutral-50/60 dark:bg-neutral-950'
                  }`}
                >
                  <div className="flex items-baseline justify-between gap-2 flex-wrap">
                    <span
                      className={`text-[10px] uppercase tracking-[0.14em] font-semibold ${
                        isAlert
                          ? 'text-red-600 dark:text-red-400'
                          : 'text-neutral-700 dark:text-neutral-300'
                      }`}
                    >
                      {b.label}
                    </span>
                    <Link
                      to={b.link}
                      className="text-[10px] uppercase tracking-[0.12em] text-neutral-700 dark:text-neutral-300 underline decoration-dotted underline-offset-2 hover:decoration-solid shrink-0 whitespace-nowrap"
                    >
                      View in DNA →
                    </Link>
                  </div>
                  <p className="prose-body text-[13px] text-neutral-700 dark:text-neutral-300">
                    {b.detail}
                  </p>
                  {b.kind === 'cpic' && (
                    <p className="prose-body text-[12.5px] text-neutral-500 dark:text-neutral-400">
                      Discuss with your prescriber before changing or stopping any prescription medication.
                    </p>
                  )}
                </div>
              )
            })}
          </div>
        )}

        {intakeTip && isActive && (
          <p className="text-xs text-neutral-400 dark:text-neutral-500 mt-1.5 line-clamp-1" title={intakeTip}>
            {intakeTip.charAt(0).toUpperCase() + intakeTip.slice(1)}
          </p>
        )}

        {supplement.notes && (
          <p className="prose-body text-[13px] text-neutral-500 dark:text-neutral-400 mt-1.5 italic">
            {supplement.notes}
          </p>
        )}

        {/* Lifecycle & edit controls: single row + overflow sheet on phone; all 4 inline on sm:+ */}
        <div className="flex items-center gap-1.5 mt-2.5">
          {isActive ? (
            <>
              <button type="button" onClick={onChangeDose} className={ROW_ACTION_CLS}>
                Change dose
              </button>
              <button type="button" onClick={onStop} className={ROW_ACTION_CLS}>
                Stop / Pause
              </button>
            </>
          ) : (
            <button type="button" onClick={onResume} className={ROW_ACTION_CLS}>
              Resume
            </button>
          )}
          <button
            type="button"
            onClick={() => setSheetOpen(true)}
            aria-label={`More actions for ${supplement.name}`}
            className={`${ROW_ACTION_CLS} sm:hidden ml-auto min-w-[40px]`}
          >
            ···
          </button>
          <button type="button" onClick={onEdit} className={`${ROW_ACTION_CLS} hidden sm:inline-flex`}>
            Edit
          </button>
          <button type="button" onClick={onDelete} className={`${ROW_ARCHIVE_CLS} hidden sm:inline-flex`}>
            Archive
          </button>
        </div>
      </div>

      {sheetOpen && (
        <MobileActionSheet
          title={supplement.name}
          subtitle={metaParts.join(' · ') || null}
          items={[
            { label: 'View details & lab impact', onClick: () => navigate(`/supplements/${supplement.id}`) },
            { label: 'Edit entry', onClick: onEdit },
            { label: 'Archive', destructive: true, onClick: onDelete },
          ]}
          onClose={() => setSheetOpen(false)}
        />
      )}
    </div>
  )
}

// =============================================================================
// SIMPLIFIED ENTRY FORM + QUICK ADD (PLAIN TEXT OR PHOTO)
// =============================================================================

function SupplementForm({
  supplement,
  prefill,
  scannedPreviewUrl,
  onSubmit,
  onCancel,
  onBackToQuickAdd,
}: {
  supplement?: Supplement
  prefill?: ScannedLabel | null
  scannedPreviewUrl?: string | null
  onSubmit: (data: SupplementCreate | (SupplementUpdate & { id: number })) => Promise<void> | void
  onCancel: () => void
  onBackToQuickAdd?: () => void
}) {
  const isEditing = !!supplement
  const [name, setName] = useState(supplement?.name ?? prefill?.name ?? '')
  const [kind, setKind] = useState<SupplementKind>(supplement?.kind ?? prefill?.kind ?? 'supplement')
  const [morningDose, setMorningDose] = useState(supplement?.morning_dose ?? prefill?.morning_dose ?? '')
  const [eveningDose, setEveningDose] = useState(supplement?.evening_dose ?? prefill?.evening_dose ?? '')
  const [frequency, setFrequency] = useState(supplement?.frequency ?? prefill?.frequency ?? 'daily')
  const [startDate, setStartDate] = useState(supplement?.start_date ?? '')
  const [notes, setNotes] = useState(supplement?.notes ?? prefill?.notes ?? '')

  // Optional fields kept behind "More details" in Edit mode (and preserved silently from scans)
  const [brand, setBrand] = useState(supplement?.brand ?? prefill?.brand ?? '')
  const [form, setForm] = useState(supplement?.form ?? prefill?.form ?? '')
  const [infoUrl, setInfoUrl] = useState(supplement?.info_url ?? '')
  const [endDate, setEndDate] = useState(supplement?.end_date ?? '')
  const [showMore, setShowMore] = useState(false)

  const [previewUrl, setPreviewUrl] = useState<string | null>(
    supplement?.image_url ?? scannedPreviewUrl ?? null,
  )
  const [imageError, setImageError] = useState<string | null>(null)
  const [submitError, setSubmitError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const fileInputRef = useRef<HTMLInputElement>(null)
  const uploadImage = useUploadSupplementImage()
  const refreshImage = useRefreshSupplementImage()

  // Preserve parsed/existing active ingredients silently for overlap & DNA matching
  const preservedIngredients: ActiveIngredient[] =
    supplement?.active_ingredients ?? prefill?.active_ingredients ?? []

  const handleRefreshImage = async () => {
    if (!supplement) return
    setImageError(null)
    try {
      const updated = await refreshImage.mutateAsync({
        id: supplement.id,
        url: infoUrl.trim() || undefined,
      })
      setPreviewUrl(updated.image_url)
    } catch (err) {
      setImageError(err instanceof Error ? err.message : 'Could not fetch image')
    }
  }

  const handleUploadPhoto = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    e.target.value = ''
    if (!file || !supplement) return
    setImageError(null)
    try {
      const updated = await uploadImage.mutateAsync({ id: supplement.id, file })
      setPreviewUrl(updated.image_url)
    } catch (err) {
      setImageError(err instanceof Error ? err.message : 'Could not upload photo')
    }
  }

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!name.trim() || saving) return
    setSubmitError(null)
    setSaving(true)
    try {
      if (isEditing) {
        const updateData: SupplementUpdate & { id: number } = {
          id: supplement.id,
          name: name.trim(),
          kind,
          brand: brand.trim() || null,
          morning_dose: morningDose.trim() || null,
          evening_dose: eveningDose.trim() || null,
          form: form || null,
          frequency: frequency || null,
          category: supplement.category ?? null,
          info_url: infoUrl.trim() || null,
          notes: notes.trim() || null,
          active_ingredients: preservedIngredients,
          start_date: startDate || null,
          end_date: endDate || null,
        }
        await onSubmit(updateData)
      } else {
        const data: SupplementCreate = {
          name: name.trim(),
          kind,
          brand: brand.trim() || undefined,
          morning_dose: morningDose.trim() || undefined,
          evening_dose: eveningDose.trim() || undefined,
          form: form || null,
          frequency: frequency || null,
          category: prefill?.category || undefined,
          notes: notes.trim() || undefined,
          active_ingredients: preservedIngredients,
          start_date: startDate || undefined,
        }
        await onSubmit(data)
      }
    } catch (err) {
      setSubmitError(err instanceof Error ? err.message : 'Could not save entry')
    } finally {
      setSaving(false)
    }
  }

  return (
    <form onSubmit={handleSubmit} className={`${INLINE_FORM_CLS} bg-white dark:bg-black space-y-4`}>
      <div className="flex items-start gap-4">
        {(isEditing || previewUrl) && (
          <SupplementImage src={previewUrl} alt={name || 'Entry'} size="lg" />
        )}
        <div className="flex-1 min-w-0">
          <div className="flex items-center justify-between gap-2 flex-wrap">
            <h3 className="font-body text-lg font-medium text-neutral-900 dark:text-white">
              {isEditing ? 'Edit entry' : prefill ? 'Review & save' : 'New entry'}
            </h3>
            {onBackToQuickAdd && !isEditing && (
              <button
                type="button"
                onClick={onBackToQuickAdd}
                className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white"
              >
                ← Describe or photo
              </button>
            )}
          </div>

          <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
            {(
              [
                { value: 'supplement', label: 'Supplement' },
                { value: 'prescription', label: 'Prescription (Rx)' },
                { value: 'otc', label: 'OTC' },
              ] as const
            ).map((opt) => (
              <button
                key={opt.value}
                type="button"
                onClick={() => setKind(opt.value)}
                className={togglePillCls(kind === opt.value)}
              >
                {opt.label}
              </button>
            ))}
          </div>

          {isEditing && (
            <div className="mt-2.5 flex flex-wrap items-center gap-2">
              <input
                ref={fileInputRef}
                type="file"
                accept="image/png,image/jpeg,image/webp,image/gif"
                onChange={handleUploadPhoto}
                className="hidden"
              />
              <button
                type="button"
                onClick={() => fileInputRef.current?.click()}
                disabled={uploadImage.isPending || refreshImage.isPending}
                className={SECONDARY_PILL_CLS}
              >
                {uploadImage.isPending ? 'Uploading…' : 'Upload photo'}
              </button>
              {infoUrl.trim() && (
                <button
                  type="button"
                  onClick={handleRefreshImage}
                  disabled={refreshImage.isPending || uploadImage.isPending}
                  className={SECONDARY_PILL_CLS}
                >
                  {refreshImage.isPending ? 'Fetching…' : 'Refresh from URL'}
                </button>
              )}
            </div>
          )}
          {imageError && <p className="text-xs text-red-600 dark:text-red-400 mt-1.5">{imageError}</p>}
        </div>
      </div>

      {/* Name */}
      <label className="block">
        <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
          Name *
        </span>
        <input
          type="text"
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder="e.g., Rosuvastatin, Magnesium Glycinate, Ibuprofen"
          className={`${FIELD_CLS} w-full mt-1 text-base sm:text-sm`}
          autoFocus
        />
      </label>

      {/* Morning and Evening Doses */}
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <label className="block">
          <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
            Morning dose
          </span>
          <input
            type="text"
            value={morningDose}
            onChange={(e) => setMorningDose(e.target.value)}
            placeholder="e.g., 5000 IU, 10 mg"
            className={`${FIELD_CLS} w-full mt-1 text-base sm:text-sm`}
          />
        </label>
        <label className="block">
          <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
            Evening dose
          </span>
          <input
            type="text"
            value={eveningDose}
            onChange={(e) => setEveningDose(e.target.value)}
            placeholder="e.g., 400 mg, 1 tablet"
            className={`${FIELD_CLS} w-full mt-1 text-base sm:text-sm`}
          />
        </label>
      </div>

      {/* Frequency and Start date */}
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <label className="block">
          <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
            Frequency
          </span>
          <select
            value={frequency}
            onChange={(e) => setFrequency(e.target.value)}
            className={`${FIELD_CLS} bg-white dark:bg-black w-full mt-1 text-base sm:text-sm`}
          >
            {SUPPLEMENT_FREQUENCIES.map((f) => (
              <option key={f.value} value={f.value}>
                {f.label}
              </option>
            ))}
          </select>
        </label>
        <label className="block">
          <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
            Start date
          </span>
          <input
            type="date"
            value={startDate}
            onChange={(e) => setStartDate(e.target.value)}
            className={`${FIELD_CLS} w-full mt-1 text-base sm:text-sm`}
          />
        </label>
      </div>

      {/* Notes */}
      <label className="block">
        <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
          Notes
        </span>
        <textarea
          value={notes}
          onChange={(e) => setNotes(e.target.value)}
          placeholder="Optional — why you take it, prescriber, or timing"
          rows={2}
          className={`${FIELD_CLS} w-full mt-1 text-base sm:text-sm resize-y`}
        />
      </label>

      {isEditing && (
        <div>
          <button
            type="button"
            onClick={() => setShowMore((v) => !v)}
            className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white"
          >
            {showMore ? 'Hide extra details ▴' : 'Brand, form & end date ▾'}
          </button>
          {showMore && (
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 mt-3 pt-3 border-t border-neutral-100 dark:border-neutral-800">
              <label className="block">
                <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                  Brand
                </span>
                <input
                  type="text"
                  value={brand}
                  onChange={(e) => setBrand(e.target.value)}
                  placeholder="Optional"
                  className={`${FIELD_CLS} w-full mt-1 text-base sm:text-sm`}
                />
              </label>
              <label className="block">
                <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                  Form
                </span>
                <select
                  value={form}
                  onChange={(e) => setForm(e.target.value)}
                  className={`${FIELD_CLS} bg-white dark:bg-black w-full mt-1 text-base sm:text-sm`}
                >
                  <option value="">Any form</option>
                  {SUPPLEMENT_FORMS.map((f) => (
                    <option key={f} value={f}>
                      {f}
                    </option>
                  ))}
                </select>
              </label>
              <label className="block">
                <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                  End date
                </span>
                <input
                  type="date"
                  value={endDate}
                  onChange={(e) => setEndDate(e.target.value)}
                  className={`${FIELD_CLS} w-full mt-1 text-base sm:text-sm`}
                />
              </label>
              <label className="block sm:col-span-3">
                <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                  Product URL
                </span>
                <input
                  type="url"
                  value={infoUrl}
                  onChange={(e) => setInfoUrl(e.target.value)}
                  placeholder="https://..."
                  className={`${FIELD_CLS} w-full mt-1 text-base sm:text-sm`}
                />
              </label>
            </div>
          )}
        </div>
      )}

      {submitError && <p className="text-xs text-red-600 dark:text-red-400">{submitError}</p>}

      <div className="flex justify-end gap-2 pt-1">
        <button type="button" onClick={onCancel} className={SECONDARY_PILL_CLS} disabled={saving}>
          Cancel
        </button>
        <button type="submit" disabled={!name.trim() || saving} className={`${ACTION_PILL_CLS} disabled:opacity-40`}>
          {saving ? 'Saving…' : isEditing ? 'Save changes' : 'Save'}
        </button>
      </div>
    </form>
  )
}

function QuickAddPanel({
  onParsed,
  onManual,
  onCancel,
}: {
  onParsed: (extracted: ScannedLabel, file: File | null, previewUrl: string | null) => void
  onManual: () => void
  onCancel: () => void
}) {
  const [text, setText] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [previewUrl, setPreviewUrl] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const fileRef = useRef<HTMLInputElement>(null)
  const handedOffRef = useRef(false)
  const scanLabel = useScanSupplementLabel()
  const parseText = useParseSupplementText()

  const busy = scanLabel.isPending || parseText.isPending

  useEffect(() => {
    return () => {
      if (previewUrl && !handedOffRef.current) URL.revokeObjectURL(previewUrl)
    }
  }, [previewUrl])

  const pickFile = (e: React.ChangeEvent<HTMLInputElement>) => {
    const picked = e.target.files?.[0]
    e.target.value = ''
    if (!picked) return
    if (previewUrl) URL.revokeObjectURL(previewUrl)
    setFile(picked)
    setPreviewUrl(URL.createObjectURL(picked))
    setError(null)
  }

  const removeFile = () => {
    if (previewUrl) URL.revokeObjectURL(previewUrl)
    setFile(null)
    setPreviewUrl(null)
  }

  const handleContinue = async (e: React.FormEvent) => {
    e.preventDefault()
    const trimmed = text.trim()
    if ((!trimmed && !file) || busy) return
    setError(null)
    try {
      const extracted = file
        ? await scanLabel.mutateAsync({ file, note: trimmed || undefined })
        : await parseText.mutateAsync(trimmed)
      handedOffRef.current = true
      onParsed(extracted, file, previewUrl)
    } catch (err) {
      setError(err instanceof Error ? err.message : "Couldn't read that — try manual entry.")
    }
  }

  return (
    <form onSubmit={handleContinue} className={`${INLINE_FORM_CLS} bg-white dark:bg-black space-y-3`}>
      <div className="flex items-center justify-between gap-2">
        <span className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
          New entry
        </span>
        <div className="flex items-center gap-3">
          <button
            type="button"
            onClick={onManual}
            disabled={busy}
            className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white hover:decoration-solid"
          >
            Enter manually
          </button>
          <button
            type="button"
            onClick={onCancel}
            disabled={busy}
            className="text-sm text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white"
          >
            Cancel
          </button>
        </div>
      </div>

      <textarea
        value={text}
        onChange={(e) => {
          setText(e.target.value)
          if (error) setError(null)
        }}
        maxLength={1000}
        rows={2}
        autoFocus
        aria-label="Describe medication or supplement"
        placeholder='Type what you take (e.g., "Rosuvastatin 10 mg every night" or "NAC 600 mg morning") or snap a photo of the bottle / Rx label'
        className={`${FIELD_CLS} w-full text-base sm:text-sm resize-none`}
      />

      {previewUrl && (
        <div className="flex items-center gap-3 rounded-xl border border-neutral-200 dark:border-neutral-800 p-2">
          <img
            src={previewUrl}
            alt="Label preview"
            className="w-12 h-12 rounded-lg object-cover shrink-0 border border-neutral-200 dark:border-neutral-800"
          />
          <div className="min-w-0 flex-1 text-xs text-neutral-600 dark:text-neutral-300 truncate">
            {file?.name || 'Attached photo'}
          </div>
          <button
            type="button"
            onClick={removeFile}
            disabled={busy}
            className="text-[10px] uppercase tracking-[0.12em] text-neutral-500 hover:text-red-600 dark:hover:text-red-400 px-2 py-1"
          >
            Remove
          </button>
        </div>
      )}

      {error && (
        <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-red-600 dark:text-red-400">
          <span>{error}</span>
          <button
            type="button"
            onClick={onManual}
            className="underline decoration-dotted underline-offset-2 text-neutral-900 dark:text-white"
          >
            Enter manually instead
          </button>
        </div>
      )}

      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <input
            ref={fileRef}
            type="file"
            accept="image/png,image/jpeg,image/webp,image/gif"
            onChange={pickFile}
            className="hidden"
          />
          <button
            type="button"
            onClick={() => fileRef.current?.click()}
            disabled={busy}
            className={SECONDARY_PILL_CLS}
          >
            {file ? 'Change photo' : 'Add photo'}
          </button>
        </div>
        <button
          type="submit"
          disabled={(!text.trim() && !file) || busy}
          className={`${ACTION_PILL_CLS} disabled:opacity-40`}
        >
          {busy ? (file ? 'Reading photo…' : 'Parsing…') : 'Continue'}
        </button>
      </div>
    </form>
  )
}

// =============================================================================
// MAIN STACK MODULE
// =============================================================================

function MySupplementsTab({
  bloodDrawDates,
}: {
  bloodDrawDates: BloodDrawTick[]
}) {
  const [searchParams] = useSearchParams()
  const highlightName = searchParams.get('highlight')?.trim() || null

  const [newMode, setNewMode] = useState<'closed' | 'quick' | 'form'>('closed')
  const [editingSupplement, setEditingSupplement] = useState<Supplement | null>(null)
  const [scannedPrefill, setScannedPrefill] = useState<ScannedLabel | null>(null)
  const [scannedFile, setScannedFile] = useState<File | null>(null)
  const [scannedPreviewUrl, setScannedPreviewUrl] = useState<string | null>(null)

  const [filter, setFilter] = useState<SupplementFilter>(highlightName ? 'all' : 'current')
  const [viewMode, setViewMode] = useState<ViewMode>('list')

  const [pendingDelete, setPendingDelete] = useState<Supplement | null>(null)
  const [pendingStop, setPendingStop] = useState<Supplement | null>(null)
  const [pendingChangeDose, setPendingChangeDose] = useState<Supplement | null>(null)
  const [deleteError, setDeleteError] = useState<string | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)

  const { data: supplements, isLoading, isError, refetch, isFetching } = useSupplements(filter)
  const { data: context, isLoading: contextLoading } = useSupplementsContext()
  // Hold initial list paint until both supplements and DNA/overlap context
  // settle so overlap banners and per-row DNA badges never shift existing rows
  // (or push the Timeline below) on staggered API responses (HUD-544).
  const stackLoading = isLoading || (contextLoading && !context)
  const createSupplement = useCreateSupplement()
  const updateSupplement = useUpdateSupplement()
  const deleteSupplement = useDeleteSupplement()
  const resumeSupplement = useResumeSupplement()
  const uploadImage = useUploadSupplementImage()

  useEffect(() => {
    return () => {
      if (scannedPreviewUrl) URL.revokeObjectURL(scannedPreviewUrl)
    }
  }, [scannedPreviewUrl])

  const highlightRef = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (highlightName) highlightRef.current?.scrollIntoView({ behavior: 'smooth', block: 'center' })
  }, [highlightName, supplements])

  const clearScan = () => {
    setScannedPrefill(null)
    setScannedFile(null)
    if (scannedPreviewUrl) URL.revokeObjectURL(scannedPreviewUrl)
    setScannedPreviewUrl(null)
  }

  const openNew = () => {
    clearScan()
    setEditingSupplement(null)
    setNewMode('quick')
  }

  const closeNew = () => {
    clearScan()
    setNewMode('closed')
  }

  const handleFormSubmit = async (data: SupplementCreate | (SupplementUpdate & { id: number })) => {
    if ('id' in data) {
      await updateSupplement.mutateAsync(data)
      setEditingSupplement(null)
    } else {
      const created = await createSupplement.mutateAsync(data)
      if (scannedFile) {
        try {
          await uploadImage.mutateAsync({ id: created.id, file: scannedFile })
        } catch {
          // Entry is saved; thumbnail upload failure shouldn't block creation
        }
      }
      clearScan()
      setNewMode('closed')
    }
  }

  const confirmDelete = async () => {
    if (!pendingDelete) return
    setDeleteError(null)
    try {
      await deleteSupplement.mutateAsync(pendingDelete.id)
      setPendingDelete(null)
    } catch (e) {
      setDeleteError(e instanceof Error ? e.message : 'Could not archive it')
    }
  }

  const matchesHighlight = (s: Supplement) =>
    !!highlightName && s.name.toLowerCase() === highlightName.toLowerCase()

  const highlightedSupps = useMemo(
    () => supplements?.filter(matchesHighlight) ?? [],
    [supplements, highlightName],
  )

  const filteredSupps = useMemo(
    () => (supplements ?? []).filter((s) => !matchesHighlight(s)),
    [supplements, highlightName],
  )

  // Daily AM / PM schedule buckets (active entries only)
  const scheduleGroups = useMemo(() => {
    const active = filteredSupps.filter((s) => !s.end_date)
    const morning = active.filter((s) => !!s.morning_dose)
    const evening = active.filter((s) => !!s.evening_dose)
    const other = active.filter((s) => !s.morning_dose && !s.evening_dose)
    const past = filteredSupps.filter((s) => !!s.end_date)
    return { morning, evening, other, past }
  }, [filteredSupps])

  const dnaMap = context?.dna_matches ?? {}
  const tipMap = context?.intake_tips ?? {}
  const overlaps = context?.overlaps ?? []

  const renderRow = (supplement: Supplement, slotDose?: string | null) => (
    <SupplementRow
      key={`${supplement.id}-${slotDose ?? 'all'}`}
      supplement={supplement}
      dnaBadges={dnaMap[String(supplement.id)]}
      intakeTip={tipMap[String(supplement.id)]}
      slotDose={slotDose}
      onEdit={() => {
        clearScan()
        setEditingSupplement(supplement)
        setNewMode('closed')
      }}
      onChangeDose={() => setPendingChangeDose(supplement)}
      onStop={() => setPendingStop(supplement)}
      onResume={async () => {
        setActionError(null)
        try {
          await resumeSupplement.mutateAsync({ id: supplement.id })
        } catch (err) {
          setActionError(err instanceof Error ? err.message : `Could not resume ${supplement.name}`)
        }
      }}
      onDelete={() => setPendingDelete(supplement)}
    />
  )

  return (
    <div className="space-y-4">
      {/* Header row */}
      <div className="flex items-center justify-between gap-3 flex-wrap">
        <h1 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
          Meds &amp; Supplements
        </h1>
        {newMode === 'closed' && !editingSupplement && (
          <button
            type="button"
            onClick={openNew}
            className={ACTION_PILL_CLS}
          >
            New
          </button>
        )}
      </div>

      {actionError && (
        <div className="rounded-xl border border-red-200 dark:border-red-900/60 px-3.5 py-2.5 text-xs text-red-600 dark:text-red-400 flex items-center justify-between gap-2">
          <span>{actionError}</span>
          <button
            type="button"
            onClick={() => setActionError(null)}
            className="underline"
          >
            Dismiss
          </button>
        </div>
      )}

      {/* Edit Form */}
      {editingSupplement && (
        <SupplementForm
          key={editingSupplement.id}
          supplement={editingSupplement}
          onSubmit={handleFormSubmit}
          onCancel={() => setEditingSupplement(null)}
        />
      )}

      {/* Quick Add (describe or photo) */}
      {newMode === 'quick' && !editingSupplement && (
        <QuickAddPanel
          onParsed={(extracted, pickedFile, objectUrl) => {
            clearScan()
            setScannedPrefill(extracted)
            setScannedFile(pickedFile)
            setScannedPreviewUrl(objectUrl)
            setNewMode('form')
          }}
          onManual={() => {
            clearScan()
            setNewMode('form')
          }}
          onCancel={closeNew}
        />
      )}

      {/* Review / Manual Form */}
      {newMode === 'form' && !editingSupplement && (
        <SupplementForm
          key={scannedPrefill ? `scan-${scannedPrefill.name}` : 'new'}
          prefill={scannedPrefill}
          scannedPreviewUrl={scannedPreviewUrl}
          onSubmit={handleFormSubmit}
          onCancel={closeNew}
          onBackToQuickAdd={() => {
            clearScan()
            setNewMode('quick')
          }}
        />
      )}

      {/* Highlighted-from-wiki section */}
      {highlightName && highlightedSupps.length > 0 && (
        <div
          ref={highlightRef}
          className="bg-white dark:bg-black border border-neutral-200 dark:border-neutral-800 rounded-2xl p-3 sm:p-4"
        >
          <div className="pb-2 mb-1 border-b border-neutral-100 dark:border-neutral-800 text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-600 dark:text-neutral-300">
            From wiki link · {highlightName} · {highlightedSupps.length}{' '}
            {highlightedSupps.length === 1 ? 'entry' : 'entries'}
          </div>
          {highlightedSupps.map((s) => renderRow(s))}
        </div>
      )}

      {/* Main Stack Surface */}
      <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-3 sm:p-4">
        <div className="mb-3 flex items-baseline justify-between gap-3">
          <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
            {viewMode === 'schedule'
              ? 'Daily schedule'
              : filter === 'all'
                ? 'Current and past'
                : 'Current'}
          </h2>
          {filteredSupps.length > 0 && (
            <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">
              {filteredSupps.length} {filteredSupps.length === 1 ? 'entry' : 'entries'}
            </span>
          )}
        </div>

        {/* View switch & past toggle */}
        <div className="flex items-center justify-between gap-3 pb-3 border-b border-neutral-100 dark:border-neutral-800 overflow-x-auto no-scrollbar">
          <div className="flex items-center gap-1.5 shrink-0">
            <button
              type="button"
              onClick={() => setViewMode('list')}
              className={togglePillCls(viewMode === 'list')}
            >
              List
            </button>
            <button
              type="button"
              onClick={() => setViewMode('schedule')}
              className={togglePillCls(viewMode === 'schedule')}
            >
              AM / PM
            </button>
          </div>

          <button
            type="button"
            onClick={() => setFilter(filter === 'all' ? 'current' : 'all')}
            aria-pressed={filter === 'all'}
            className={`${togglePillCls(filter === 'all')} shrink-0 md:hidden`}
          >
            Show past
          </button>

          <label className="hidden md:inline-flex items-center gap-1.5 cursor-pointer select-none shrink-0">
            <input
              type="checkbox"
              checked={filter === 'all'}
              onChange={(e) => setFilter(e.target.checked ? 'all' : 'current')}
              className="accent-neutral-900 dark:accent-white"
            />
            <span className="text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400">
              Show past
            </span>
          </label>
        </div>

        {/* Duplicate / overlapping active nutrients banner */}
        {!stackLoading && overlaps.length > 0 && (
          <div className="py-2.5 px-2 border-b border-neutral-100 dark:border-neutral-800 flex flex-wrap items-baseline gap-x-3 gap-y-1 text-xs">
            <span className="text-[10px] uppercase tracking-[0.14em] font-semibold text-neutral-700 dark:text-neutral-300 shrink-0">
              Overlapping nutrients
            </span>
            {overlaps.map((ov) => (
              <span
                key={ov.ingredient}
                className="text-neutral-600 dark:text-neutral-400 tabular-nums"
                title={ov.items.map((i) => `${i.name}${i.dose ? ` (${i.dose})` : ''}`).join(' + ')}
              >
                <strong className="font-medium text-neutral-900 dark:text-white">{ov.ingredient}</strong>{' '}
                in {ov.items.length} items
                {ov.total_text ? ` (${ov.total_text})` : ''}
              </span>
            ))}
          </div>
        )}

        <div>
          {stackLoading ? (
            <div
              aria-busy="true"
              aria-label="Loading meds and supplements"
              className="divide-y divide-neutral-100 dark:divide-neutral-800"
            >
              {Array.from({ length: 5 }, (_, i) => (
                <div key={i} className="py-4 px-1 sm:px-2 flex items-start gap-3 sm:gap-3.5" aria-hidden="true">
                  <SkeletonBlock className="w-16 h-16 rounded-xl shrink-0" />
                  <div className="flex-1 min-w-0 space-y-2 pt-0.5">
                    <div className="flex items-center gap-2">
                      <SkeletonBlock className="h-4 w-36" />
                      <SkeletonBlock className="h-4 w-20 rounded-full" />
                    </div>
                    <SkeletonBlock className="h-3.5 w-52 max-w-full" />
                    <SkeletonBlock className="h-3 w-28" />
                  </div>
                </div>
              ))}
            </div>
          ) : isError && !supplements ? (
            <div className="p-8 text-center space-y-2.5">
              <p className="text-sm text-neutral-500 dark:text-neutral-400">
                Couldn&apos;t load your meds &amp; supplements.
              </p>
              <button
                type="button"
                onClick={() => refetch()}
                disabled={isFetching}
                className={SECONDARY_PILL_CLS}
              >
                {isFetching ? 'Retrying…' : 'Retry'}
              </button>
            </div>
          ) : filteredSupps.length === 0 ? (
            filter === 'current' ? (
              <EmptyState
                bare
                title="No active meds or supplements"
                body="Track prescriptions, OTC medications, and supplements with morning and evening doses, lab overlays, and DNA checks."
                actions={
                  newMode !== 'closed'
                    ? []
                    : [
                        { label: 'New', onClick: openNew },
                        { label: 'Show past', onClick: () => setFilter('all') },
                      ]
                }
              />
            ) : (
              <EmptyState
                bare
                title="No meds or supplements yet"
                body="Track prescriptions, OTC medications, and supplements with morning and evening doses, lab overlays, and DNA checks."
                actions={newMode !== 'closed' ? [] : [{ label: 'New', onClick: openNew }]}
              />
            )
          ) : viewMode === 'schedule' ? (
            <div className="divide-y divide-neutral-200 dark:divide-neutral-800">
              {scheduleGroups.morning.length > 0 && (
                <div className="pt-3 pb-1">
                  <div className="text-[10px] uppercase tracking-[0.16em] font-semibold text-neutral-500 dark:text-neutral-400 px-1 mb-1">
                    Morning · {scheduleGroups.morning.length}
                  </div>
                  {scheduleGroups.morning.map((s) => renderRow(s, s.morning_dose))}
                </div>
              )}
              {scheduleGroups.evening.length > 0 && (
                <div className="pt-3 pb-1">
                  <div className="text-[10px] uppercase tracking-[0.16em] font-semibold text-neutral-500 dark:text-neutral-400 px-1 mb-1">
                    Evening · {scheduleGroups.evening.length}
                  </div>
                  {scheduleGroups.evening.map((s) => renderRow(s, s.evening_dose))}
                </div>
              )}
              {scheduleGroups.other.length > 0 && (
                <div className="pt-3 pb-1">
                  <div className="text-[10px] uppercase tracking-[0.16em] font-semibold text-neutral-500 dark:text-neutral-400 px-1 mb-1">
                    As needed / Unscheduled · {scheduleGroups.other.length}
                  </div>
                  {scheduleGroups.other.map((s) => renderRow(s))}
                </div>
              )}
              {scheduleGroups.past.length > 0 && (
                <div className="pt-3 pb-1">
                  <div className="text-[10px] uppercase tracking-[0.16em] font-semibold text-neutral-400 dark:text-neutral-500 px-1 mb-1">
                    Past · {scheduleGroups.past.length}
                  </div>
                  {scheduleGroups.past.map((s) => renderRow(s))}
                </div>
              )}
            </div>
          ) : (
            <div>{filteredSupps.map((s) => renderRow(s))}</div>
          )}
        </div>
      </div>

      {/* Interactive Timeline with Blood Draw Ticks (wait for main stack so
          Timeline paints once at its final vertical position without shifting) */}
      {!stackLoading && <SupplementTimeline bloodDrawDates={bloodDrawDates} />}

      <ConfirmDeleteSupplementDialog
        supplement={pendingDelete}
        busy={deleteSupplement.isPending}
        error={deleteError}
        onCancel={() => {
          setPendingDelete(null)
          setDeleteError(null)
        }}
        onConfirm={confirmDelete}
      />

      <StopSupplementModal
        key={pendingStop?.id ?? 'closed'}
        supplement={pendingStop}
        onClose={() => setPendingStop(null)}
      />

      <QuickChangeDoseModal
        key={pendingChangeDose?.id ?? 'closed'}
        supplement={pendingChangeDose}
        onClose={() => setPendingChangeDose(null)}
      />
    </div>
  )
}

function ConfirmDeleteSupplementDialog({
  supplement,
  busy,
  error,
  onCancel,
  onConfirm,
}: {
  supplement: Supplement | null
  busy: boolean
  error?: string | null
  onCancel: () => void
  onConfirm: () => void
}) {
  if (!supplement) return null
  return (
    <ModalDialog mobileSheet onClose={onCancel} ariaLabel={`Archive ${supplement.name}`} className="sm:max-w-md">
      <div className="bg-white dark:bg-black rounded-t-2xl sm:rounded-2xl border-t sm:border border-neutral-200 dark:border-neutral-800 w-full px-5 pt-3 pb-[max(1.25rem,env(safe-area-inset-bottom))] sm:p-5">
        <div className="sm:hidden flex justify-center pb-2" aria-hidden="true">
          <span className="w-9 h-1 rounded-full bg-neutral-300 dark:bg-neutral-700" />
        </div>
        <h2 className="font-body text-lg font-medium text-neutral-900 dark:text-white mb-2">
          Archive “{supplement.name}”?
        </h2>
        <p className="prose-body text-[14px] text-neutral-600 dark:text-neutral-300 mb-4">
          It'll disappear from your list, but every period and the notes page stay on file in case you want to bring it back.
        </p>
        {error && <p className="mb-4 text-sm text-red-600 dark:text-red-400">{error}</p>}
        <div className="flex justify-end gap-2">
          <button type="button" onClick={onCancel} disabled={busy} autoFocus className={`${SECONDARY_PILL_CLS} flex-1 min-h-[44px] sm:flex-none sm:min-h-0`}>
            Cancel
          </button>
          <button type="button" onClick={onConfirm} disabled={busy} className={`${DESTRUCTIVE_PILL_CLS} flex-1 min-h-[44px] sm:flex-none sm:min-h-0`}>
            {busy ? 'Archiving…' : 'Archive'}
          </button>
        </div>
      </div>
    </ModalDialog>
  )
}

// =============================================================================
// TIMELINE (Clickable lanes + Blood Draw Date Ticks)
// =============================================================================

const DAY = 24 * 60 * 60 * 1000

function parseDay(value: string | null): Date | null {
  return value ? new Date(`${value}T00:00:00`) : null
}

function SupplementTimeline({ bloodDrawDates }: { bloodDrawDates: BloodDrawTick[] }) {
  const { data: periods, isLoading } = useAllSupplementPeriods()

  const model = useMemo(() => {
    if (!periods || periods.length === 0) return null

    const dated = periods.filter((p) => p.start_date || p.end_date)
    const drawn = new Set(dated.map((p) => p.name.trim().toLowerCase()))
    const undated = Array.from(
      new Set(
        periods
          .filter((p) => !p.start_date && !p.end_date)
          .map((p) => p.name.trim())
          .filter((name) => !drawn.has(name.toLowerCase())),
      ),
    ).sort((a, b) => a.localeCompare(b))

    if (dated.length === 0) return { lanes: [], months: [], draws: [], undated, periodCount: 0 }

    const today = new Date()
    today.setHours(0, 0, 0, 0)
    const edges = dated.flatMap((p) =>
      [parseDay(p.start_date), parseDay(p.end_date)].filter((d): d is Date => d !== null),
    )
    const axisStart = new Date(Math.min(...edges.map((d) => d.getTime())))
    const axisEnd = new Date(Math.max(today.getTime(), ...edges.map((d) => d.getTime())))
    const span = Math.max(axisEnd.getTime() - axisStart.getTime(), DAY)
    const pct = (d: Date) => ((d.getTime() - axisStart.getTime()) / span) * 100

    const byName = new Map<
      string,
      { id: number; name: string; bars: Bar[]; active: boolean; latest: number }
    >()
    const ordered = dated.toSorted((a, b) =>
      (a.start_date ?? '').localeCompare(b.start_date ?? ''),
    )
    const lastEnd = new Map<string, Date | null>()
    for (const p of ordered) {
      const start = parseDay(p.start_date)
      const end = parseDay(p.end_date)
      const right = end ? pct(end) : 100
      const key = p.name.trim().toLowerCase()
      const lane = byName.get(key) ?? {
        id: p.definition_id,
        name: p.name.trim(),
        bars: [],
        active: false,
        latest: 0,
      }
      const prev = lane.bars[lane.bars.length - 1]
      const prevEnd = lastEnd.get(key)
      const dose = [p.morning_dose && `AM ${p.morning_dose}`, p.evening_dose && `PM ${p.evening_dose}`]
        .filter(Boolean)
        .join(' · ')
      const dates = `${p.start_date ?? 'start not recorded'} → ${p.end_date ?? 'now'}${dose ? ` (${dose})` : ''}`
      if (prev && prevEnd && start && start.getTime() - prevEnd.getTime() <= 1.5 * DAY) {
        prev.ticks.push(pct(start))
        prev.width = Math.max(right - prev.left, 0)
        prev.ongoing = !end
        prev.label += `; ${dates}`
      } else {
        const left = start ? pct(start) : right
        lane.bars.push({
          left,
          width: Math.max(right - left, 0),
          ongoing: !end,
          openStart: !start,
          ticks: [],
          label: `${p.name}: ${dates}`,
        })
      }
      lastEnd.set(key, end)
      lane.active = lane.active || !end
      lane.latest = Math.max(lane.latest, (end ?? start ?? axisStart).getTime())
      byName.set(key, lane)
    }

    const lanes = Array.from(byName.values()).sort((a, b) => {
      if (a.active !== b.active) return a.active ? -1 : 1
      if (a.active) return a.name.localeCompare(b.name)
      return b.latest - a.latest
    })

    const years = span > 396 * DAY
    const months: { label: string | null; pct: number }[] = []
    const cursor = new Date(axisStart.getFullYear(), axisStart.getMonth(), 1)
    if (cursor < axisStart) cursor.setMonth(cursor.getMonth() + 1)
    while (cursor <= axisEnd) {
      const m = cursor.getMonth()
      if (years) {
        if (m % 3 === 0) months.push({ label: m === 0 ? String(cursor.getFullYear()) : null, pct: pct(cursor) })
      } else {
        months.push({ label: cursor.toLocaleDateString('en-US', { month: 'short' }), pct: pct(cursor) })
      }
      cursor.setMonth(cursor.getMonth() + 1)
    }
    const every = years ? 1 : Math.ceil(months.length / 5)

    // Blood draw ticks falling within the timeline span
    const draws = bloodDrawDates
      .map((d) => ({ ...d, dt: parseDay(d.date) }))
      .filter((d): d is BloodDrawTick & { dt: Date } => !!d.dt && d.dt >= axisStart && d.dt <= axisEnd)
      .map((d) => ({
        date: d.date,
        lab_name: d.lab_name,
        pct: pct(d.dt),
      }))

    return {
      lanes,
      months: months.filter((_, i) => i % every === 0),
      draws,
      undated,
      periodCount: dated.length,
    }
  }, [periods, bloodDrawDates])

  if (isLoading || !model || model.lanes.length === 0) return null

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-3 sm:p-4">
      <div className="mb-3 flex items-baseline justify-between gap-3 flex-wrap">
        <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
          Timeline
        </h2>
        <span className="flex items-center gap-3 flex-wrap text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
          <span className="flex items-center gap-1.5 text-neutral-900 dark:text-white font-medium">
            <span className="inline-block w-4 h-2 rounded-full bg-emerald-600 dark:bg-emerald-400" />
            current
          </span>
          <span className="flex items-center gap-1.5">
            <span className="inline-block w-4 h-2 rounded-full bg-neutral-300 dark:bg-neutral-700 border border-neutral-400 dark:border-neutral-500" />
            past
          </span>
          {model.draws.length > 0 && (
            <span className="flex items-center gap-1.5">
              <span className="inline-block w-px h-2.5 bg-red-500/70 dark:bg-red-400/70" />
              blood draw ({model.draws.length})
            </span>
          )}
          <span className="tabular-nums normal-case tracking-normal text-neutral-400 dark:text-neutral-500">
            {model.periodCount} periods
          </span>
        </span>
      </div>

      <div className="border-t border-neutral-200 dark:border-neutral-800 pt-3">
        {/* Month axis + blood draw markers */}
        <div className="flex items-end mb-2">
          <div className="hidden sm:block sm:w-36 shrink-0" />
          <div className="relative flex-1 h-5">
            {model.months.map((m) =>
              m.label ? (
                <span
                  key={m.pct}
                  className="absolute top-0 text-[10px] tabular-nums text-neutral-400 dark:text-neutral-500 -translate-x-1/2 whitespace-nowrap"
                  style={{ left: `${m.pct}%` }}
                >
                  {m.label}
                </span>
              ) : (
                <span
                  key={m.pct}
                  className="absolute bottom-0 h-1.5 w-px bg-neutral-300 dark:bg-neutral-700"
                  style={{ left: `${m.pct}%` }}
                />
              ),
            )}
            {model.draws.map((d) => (
              <Link
                key={d.date}
                to="/blood"
                title={`Blood draw · ${formatDay(d.date)}${d.lab_name ? ` (${d.lab_name})` : ''}`}
                className="absolute bottom-0 w-1.5 h-1.5 rounded-full bg-red-500/80 dark:bg-red-400/80 -translate-x-1/2 hover:scale-125 transition-transform"
                style={{ left: `${d.pct}%` }}
              />
            ))}
          </div>
        </div>

        <div className="relative space-y-1.5">
          {model.lanes.map((lane) => (
            <div key={lane.name} className="sm:flex sm:items-center">
              <Link
                to={`/supplements/${lane.id}`}
                className={`block sm:w-36 shrink-0 sm:pr-2 leading-tight break-words text-[11px] hover:underline decoration-dotted underline-offset-2 ${
                  lane.active
                    ? 'text-neutral-900 dark:text-white'
                    : 'text-neutral-500 dark:text-neutral-400'
                }`}
                title={lane.name}
              >
                {lane.name}
              </Link>
              <Link
                to={`/supplements/${lane.id}`}
                className="block relative flex-1 h-2 mt-0.5 sm:mt-0 rounded-full bg-neutral-100 dark:bg-neutral-900"
                aria-label={`${lane.name} timeline`}
              >
                {/* Faint vertical blood draw hairlines across every track */}
                {model.draws.map((d) => (
                  <span
                    key={d.date}
                    aria-hidden
                    className="pointer-events-none absolute -inset-y-1 w-px bg-red-500/20 dark:bg-red-400/20"
                    style={{ left: `${d.pct}%` }}
                  />
                ))}
                {lane.bars.map((bar, i) => (
                  <div key={i} title={bar.label}>
                    {bar.openStart && (
                      <div
                        className={`absolute top-1/2 h-0 w-3 -translate-x-full border-t border-dashed ${leadTone(bar)}`}
                        style={{ left: `${bar.left}%` }}
                      />
                    )}
                    <div
                      className={`absolute inset-y-0 rounded-full min-w-[6px] ${barTone(bar)}`}
                      style={{ left: `${bar.left}%`, width: `${bar.width}%` }}
                    />
                    {bar.ticks.map((t) => (
                      <div
                        key={t}
                        className="absolute -inset-y-0.5 w-px bg-white dark:bg-black"
                        style={{ left: `${t}%` }}
                      />
                    ))}
                  </div>
                ))}
              </Link>
            </div>
          ))}
        </div>

        {model.undated.length > 0 && (
          <p className="mt-3 text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
            Not shown — no dates recorded: {model.undated.join(' · ')}
          </p>
        )}
      </div>
    </div>
  )
}

interface Bar {
  left: number
  width: number
  ongoing: boolean
  openStart: boolean
  ticks: number[]
  label: string
}

function barTone(bar: Bar): string {
  return bar.ongoing
    ? 'bg-emerald-600 dark:bg-emerald-400'
    : 'bg-neutral-300 dark:bg-neutral-700 border border-neutral-400 dark:border-neutral-500'
}

function leadTone(bar: Bar): string {
  return bar.ongoing
    ? 'border-emerald-600 dark:border-emerald-400'
    : 'border-neutral-400 dark:border-neutral-500'
}

export default function Supplements() {
  const { data: context } = useSupplementsContext()
  return (
    <div className="max-w-4xl mx-auto space-y-4">
      <MySupplementsTab bloodDrawDates={context?.blood_draw_dates ?? []} />
    </div>
  )
}
