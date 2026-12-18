import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import ReactMarkdown, { type Components } from 'react-markdown'
import { safeUrlTransform } from '../lib/safeMarkdown'
import { WikiImage } from '../components/wiki/WikiImage'
import { ModalDialog } from '../components/common/ModalDialog'
import { SupplementImage } from '../components/supplements/SupplementImage'
import { SupplementImpactCard } from '../components/supplements/SupplementImpactCard'
import { SupplementDnaCard } from '../components/supplements/SupplementDnaCard'
import {
  MergeSupplementModal,
  MobileActionSheet,
  StopSupplementModal,
  SUPPLEMENT_FORMS,
  SUPPLEMENT_FREQUENCIES,
  type ActionSheetItem,
} from '../components/supplements/SupplementQuickModals'
import {
  useSupplement,
  useSupplements,
  useUpdateSupplement,
  useDeleteSupplement,
  useResumeSupplement,
  useChangeSupplementDose,
  useUploadSupplementImage,
  useRefreshSupplementImage,
  useSupplementPeriods,
  useSupplementImpact,
  useAddSupplementPeriod,
  useUpdateSupplementPeriod,
  useDeleteSupplementPeriod,
  useSupplementWikiReferences,
  useSupplementNotes,
  type SupplementKind,
  type SupplementPeriod,
  type SupplementWikiReference,
} from '../hooks/useSupplements'
import { useWikiPage } from '../hooks/useWiki'
import { Outliner } from '../components/wiki/Outliner'
import {
  ACTION_PILL_CLS,
  FIELD_CLS,
  SECONDARY_PILL_CLS,
  togglePillCls,
} from '../components/common/controls'
import { localDay } from '../hooks/useToday'
import { formatDay } from '../lib/datetime'

const DESTRUCTIVE_PILL_CLS =
  'px-3 py-1.5 rounded-full text-[10px] uppercase tracking-[0.12em] font-medium shrink-0 ' +
  'border border-neutral-200 dark:border-neutral-800 text-neutral-600 dark:text-neutral-300 ' +
  'hover:border-red-500 hover:text-red-600 dark:hover:text-red-400 transition-colors disabled:opacity-50'

const END_REASON_LABEL: Record<string, string> = {
  dose_change: 'Dose changed',
  paused: 'Paused',
  stopped: 'Stopped',
}

function safeHttpUrl(raw: string | null | undefined): string | null {
  if (!raw) return null
  try {
    const parsed = new URL(raw)
    if (parsed.protocol === 'http:' || parsed.protocol === 'https:') {
      return parsed.href
    }
    return null
  } catch {
    return null
  }
}

export default function SupplementDetail() {
  const { id: idParam } = useParams<{ id: string }>()
  const id = idParam ? parseInt(idParam, 10) : undefined
  const navigate = useNavigate()
  const { data: supp, isLoading, error } = useSupplement(id)
  const { data: allSupps } = useSupplements('all')
  const { data: periods } = useSupplementPeriods(id)
  const { data: impact } = useSupplementImpact(id)
  const updateSupplement = useUpdateSupplement()
  const deleteSupplement = useDeleteSupplement()
  const resumeSupplement = useResumeSupplement()
  const uploadImage = useUploadSupplementImage()
  const refreshImage = useRefreshSupplementImage()
  const fileInputRef = useRef<HTMLInputElement>(null)
  const [imageError, setImageError] = useState<string | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)
  const [confirmingDelete, setConfirmingDelete] = useState(false)
  const [deleteError, setDeleteError] = useState<string | null>(null)
  const [stoppingOpen, setStoppingOpen] = useState(false)
  const [mergingOpen, setMergingOpen] = useState(false)
  const [moreActionsOpen, setMoreActionsOpen] = useState(false)

  if (!id || Number.isNaN(id)) {
    return <div className="p-6 text-sm text-red-500">Invalid supplement id.</div>
  }
  if (isLoading) {
    return <div className="p-6 text-sm text-neutral-500">Loading…</div>
  }
  if (error || !supp) {
    return (
      <div className="p-6 space-y-3">
        <p className="text-sm text-red-500">Supplement not found.</p>
        <Link
          to="/supplements"
          className="text-sm text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid"
        >
          ← Back to Meds &amp; Supplements
        </Link>
      </div>
    )
  }

  const isActive = !supp.end_date
  const currentKind: SupplementKind = supp.kind ?? 'supplement'
  const safeInfoUrl = safeHttpUrl(supp.info_url)
  const mobileMoreItems: ActionSheetItem[] = [
    ...(safeInfoUrl
      ? [
          {
            label: refreshImage.isPending ? 'Fetching image…' : 'Refresh photo from URL',
            disabled: refreshImage.isPending || uploadImage.isPending,
            onClick: async () => {
              setImageError(null)
              try {
                await refreshImage.mutateAsync({ id: supp.id })
              } catch (err) {
                setImageError(err instanceof Error ? err.message : 'Could not fetch image')
              }
            },
          },
          { label: 'Open product link', href: safeInfoUrl },
        ]
      : []),
    ...(allSupps && allSupps.length > 1
      ? [{ label: 'Merge duplicate', onClick: () => setMergingOpen(true) }]
      : []),
    { label: 'Archive', destructive: true, onClick: () => setConfirmingDelete(true) },
  ]

  return (
    <div className="max-w-4xl mx-auto p-1 sm:p-6 space-y-5 sm:space-y-6">
      <Link
        to="/supplements"
        className="inline-flex items-center gap-1 min-h-[44px] sm:min-h-0 text-sm text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white"
      >
        ← Meds &amp; Supplements
      </Link>

      {/* Header */}
      <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4 sm:p-6 space-y-4">
        <div className="flex items-start gap-3.5 sm:gap-4">
          <SupplementImage src={supp.image_url} alt={supp.name} size="md" />
          <div className="flex-1 min-w-0">
            <EditableName supplementId={supp.id} name={supp.name} />

            <div className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-neutral-500 dark:text-neutral-400">
              {supp.brand && <span>{supp.brand}</span>}
              {supp.category && <span>· {supp.category}</span>}
              <span
                className={`inline-flex items-center gap-1.5 ${
                  isActive ? 'text-emerald-700 dark:text-emerald-400' : 'text-neutral-500 dark:text-neutral-400'
                }`}
              >
                {supp.brand || supp.category ? '· ' : ''}
                <span className={`w-1.5 h-1.5 rounded-full ${isActive ? 'bg-emerald-500' : 'bg-neutral-400'}`} />
                {isActive
                  ? 'Currently taking'
                  : `${supp.end_reason === 'paused' ? 'Paused' : 'Last taken'} ${supp.end_date ? formatDay(supp.end_date) : ''}`}
              </span>
            </div>
          </div>
        </div>

        {/* Kind switcher — full-width single row on phone so pills never stack 3 tall */}
        <div className="flex items-center gap-1.5 overflow-x-auto no-scrollbar">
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
              disabled={updateSupplement.isPending}
              onClick={() => {
                if (opt.value !== currentKind) {
                  updateSupplement.mutate({ id: supp.id, kind: opt.value })
                }
              }}
              className={togglePillCls(currentKind === opt.value)}
            >
              {opt.label}
            </button>
          ))}
        </div>

        {/* Action bar — compact single row + overflow sheet on phone, full bar on desktop */}
        <div className="pt-3 border-t border-neutral-100 dark:border-neutral-800/80 flex flex-wrap items-center gap-2">
          {isActive ? (
            <button
              type="button"
              onClick={() => setStoppingOpen(true)}
              className={SECONDARY_PILL_CLS}
            >
              Stop / Pause
            </button>
          ) : (
            <button
              type="button"
              disabled={resumeSupplement.isPending}
              onClick={async () => {
                setActionError(null)
                try {
                  await resumeSupplement.mutateAsync({ id: supp.id })
                } catch (err) {
                  setActionError(err instanceof Error ? err.message : 'Could not resume supplement')
                }
              }}
              className={ACTION_PILL_CLS}
            >
              {resumeSupplement.isPending ? 'Resuming…' : 'Resume'}
            </button>
          )}

          <input
            ref={fileInputRef}
            type="file"
            accept="image/png,image/jpeg,image/webp,image/gif"
            onChange={async (e) => {
              const file = e.target.files?.[0]
              e.target.value = ''
              if (!file) return
              setImageError(null)
              try {
                await uploadImage.mutateAsync({ id: supp.id, file })
              } catch (err) {
                setImageError(err instanceof Error ? err.message : 'Could not upload photo')
              }
            }}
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

          {/* Mobile overflow sheet trigger */}
          <button
            type="button"
            onClick={() => setMoreActionsOpen(true)}
            aria-label={`More actions for ${supp.name}`}
            className={`${SECONDARY_PILL_CLS} sm:hidden ml-auto min-w-[44px]`}
          >
            ···
          </button>

          {/* Desktop secondary & destructive actions */}
          {safeInfoUrl && (
            <>
              <button
                type="button"
                onClick={async () => {
                  setImageError(null)
                  try {
                    await refreshImage.mutateAsync({ id: supp.id })
                  } catch (err) {
                    setImageError(err instanceof Error ? err.message : 'Could not fetch image')
                  }
                }}
                disabled={refreshImage.isPending || uploadImage.isPending}
                className={`${SECONDARY_PILL_CLS} hidden sm:inline-flex`}
              >
                {refreshImage.isPending ? 'Fetching…' : 'Refresh from URL'}
              </button>
              <a
                href={safeInfoUrl}
                target="_blank"
                rel="noopener noreferrer"
                className="hidden sm:inline-flex items-center gap-1 text-xs text-neutral-600 dark:text-neutral-300 underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white px-1"
              >
                Product link ↗
              </a>
            </>
          )}

          {allSupps && allSupps.length > 1 && (
            <button
              type="button"
              onClick={() => setMergingOpen(true)}
              className={`${SECONDARY_PILL_CLS} hidden sm:inline-flex`}
              title="Combine a duplicate entry into this one"
            >
              Merge duplicate
            </button>
          )}

          <button
            type="button"
            onClick={() => setConfirmingDelete(true)}
            className={`${DESTRUCTIVE_PILL_CLS} hidden sm:inline-flex sm:ml-auto`}
            title="Archive supplement"
          >
            Archive
          </button>
        </div>
        {(imageError || actionError) && (
          <p className="text-xs text-red-600 dark:text-red-400">{imageError || actionError}</p>
        )}
      </div>

      {/* Lab Impact — Before vs. On-Supplement biomarker overlays */}
      <SupplementImpactCard
        biomarkers={impact?.biomarkers ?? []}
        availableBiomarkers={impact?.available_biomarkers ?? []}
        pinnedTargets={supp.target_biomarkers ?? []}
        periods={periods ?? []}
        savingTargets={updateSupplement.isPending}
        onUpdateTargets={(next) => {
          updateSupplement.mutate({ id: supp.id, target_biomarkers: next })
        }}
      />

      {/* DNA, Active Ingredients & Guidance (renders only when present) */}
      <SupplementDnaCard
        dnaMatches={impact?.dna_matches ?? []}
        activeIngredients={supp.active_ingredients ?? []}
        intakeTip={impact?.intake_tip ?? null}
        sideEffects={impact?.side_effects ?? []}
      />

      {/* Notes — backed by a wiki page so they get outline mode + [[wikilinks]] */}
      <SupplementNotes supplementId={id} />

      {/* Dosage timeline */}
      <DosageTimeline supplementId={id} />

      {/* Wiki references */}
      <WikiReferences supplementId={id} />

      <StopSupplementModal
        key={stoppingOpen ? supp.id : 'closed'}
        supplement={stoppingOpen ? supp : null}
        onClose={() => setStoppingOpen(false)}
      />

      {mergingOpen && allSupps && (
        <MergeSupplementModal
          target={supp}
          candidates={allSupps}
          onClose={() => setMergingOpen(false)}
        />
      )}

      {moreActionsOpen && (
        <MobileActionSheet
          title={supp.name}
          subtitle={supp.brand}
          items={mobileMoreItems}
          onClose={() => setMoreActionsOpen(false)}
        />
      )}

      {confirmingDelete && (
        <ArchiveConfirmDialog
          name={supp.name}
          busy={deleteSupplement.isPending}
          error={deleteError}
          onCancel={() => {
            setConfirmingDelete(false)
            setDeleteError(null)
          }}
          onConfirm={async () => {
            setDeleteError(null)
            try {
              await deleteSupplement.mutateAsync(supp.id)
              navigate('/supplements')
            } catch (err) {
              setDeleteError(err instanceof Error ? err.message : 'Could not archive supplement')
            }
          }}
        />
      )}
    </div>
  )
}

function ArchiveConfirmDialog({
  name,
  busy,
  error,
  onCancel,
  onConfirm,
}: {
  name: string
  busy: boolean
  error?: string | null
  onCancel: () => void
  onConfirm: () => void
}) {
  return (
    <ModalDialog mobileSheet onClose={onCancel} ariaLabel={`Archive ${name}`} className="sm:max-w-md">
      <div className="bg-white dark:bg-black rounded-t-2xl sm:rounded-2xl border-t sm:border border-neutral-200 dark:border-neutral-800 w-full px-5 pt-3 pb-[max(1.25rem,env(safe-area-inset-bottom))] sm:p-5">
        <div className="sm:hidden flex justify-center pb-2" aria-hidden="true">
          <span className="w-9 h-1 rounded-full bg-neutral-300 dark:bg-neutral-700" />
        </div>
        <h2 className="font-body text-lg font-medium text-neutral-900 dark:text-white mb-2">
          Archive “{name}”?
        </h2>
        <p className="prose-body text-[14px] text-neutral-600 dark:text-neutral-300 mb-4">
          It'll disappear from your supplements list, but every period and the notes page stay on file in case you want to bring it back.
        </p>
        {error && <p className="mb-3 text-xs text-red-600 dark:text-red-400">{error}</p>}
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

function ConfirmDialog({
  title,
  message,
  confirmLabel,
  busy,
  onCancel,
  onConfirm,
}: {
  title: string
  message: string
  confirmLabel: string
  busy: boolean
  onCancel: () => void
  onConfirm: () => void
}) {
  return (
    <ModalDialog mobileSheet onClose={onCancel} ariaLabel={title} className="sm:max-w-md">
      <div className="bg-white dark:bg-black rounded-t-2xl sm:rounded-2xl border-t sm:border border-neutral-200 dark:border-neutral-800 w-full px-5 pt-3 pb-[max(1.25rem,env(safe-area-inset-bottom))] sm:p-5">
        <div className="sm:hidden flex justify-center pb-2" aria-hidden="true">
          <span className="w-9 h-1 rounded-full bg-neutral-300 dark:bg-neutral-700" />
        </div>
        <h2 className="font-body text-lg font-medium text-neutral-900 dark:text-white mb-2">{title}</h2>
        <p className="prose-body text-[14px] text-neutral-600 dark:text-neutral-300 mb-4">{message}</p>
        <div className="flex justify-end gap-2">
          <button type="button" onClick={onCancel} disabled={busy} autoFocus className={`${SECONDARY_PILL_CLS} flex-1 min-h-[44px] sm:flex-none sm:min-h-0`}>
            Cancel
          </button>
          <button type="button" onClick={onConfirm} disabled={busy} className={`${DESTRUCTIVE_PILL_CLS} flex-1 min-h-[44px] sm:flex-none sm:min-h-0`}>
            {busy ? `${confirmLabel}…` : confirmLabel}
          </button>
        </div>
      </div>
    </ModalDialog>
  )
}

// ─── Editable name (inline, inline error feedback) ────────────────

function EditableName({ supplementId, name }: { supplementId: number; name: string }) {
  const update = useUpdateSupplement()
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState(name)
  const [renameError, setRenameError] = useState<string | null>(null)

  useEffect(() => {
    setDraft(name)
  }, [name])

  const commit = async () => {
    const next = draft.trim()
    if (!next || next === name) {
      setDraft(name)
      setEditing(false)
      return
    }
    setRenameError(null)
    try {
      await update.mutateAsync({ id: supplementId, name: next })
      setEditing(false)
    } catch (e: unknown) {
      setRenameError(e instanceof Error ? e.message : 'Rename failed')
      setDraft(name)
      setEditing(false)
    }
  }

  return (
    <div>
      {editing ? (
        <input
          autoFocus
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onBlur={commit}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.nativeEvent.isComposing && e.keyCode !== 229) {
              e.preventDefault()
              commit()
            }
            if (e.key === 'Escape') {
              setDraft(name)
              setEditing(false)
            }
          }}
          className="w-full bg-transparent border-b border-neutral-300 dark:border-neutral-700 focus:border-neutral-900 dark:focus:border-white outline-none font-body text-2xl font-medium text-neutral-900 dark:text-white py-0.5"
        />
      ) : (
        <h1
          onClick={() => {
            setRenameError(null)
            setEditing(true)
          }}
          title="Click to rename"
          className="font-body text-2xl font-medium text-neutral-900 dark:text-white truncate cursor-text hover:bg-neutral-50 dark:hover:bg-neutral-900 rounded px-1 -mx-1"
        >
          {name}
        </h1>
      )}
      {renameError && (
        <p className="mt-1 text-xs text-red-600 dark:text-red-400">{renameError}</p>
      )}
    </div>
  )
}

function formatDose(s: { morning_dose: string | null; evening_dose: string | null }): string {
  const parts: string[] = []
  if (s.morning_dose) parts.push(`AM ${s.morning_dose}`)
  if (s.evening_dose) parts.push(`PM ${s.evening_dose}`)
  return parts.join(' · ')
}

// ─── Notes (wiki-backed) ──────────────────────────────────────────

function SupplementNotes({ supplementId }: { supplementId: number }) {
  const { data: meta } = useSupplementNotes(supplementId)
  const { data: page, isLoading } = useWikiPage(meta?.title)

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-5 sm:p-6">
      <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white mb-3">
        Notes
      </h2>
      {isLoading || !page ? (
        <p className="text-xs text-neutral-400">Loading notes…</p>
      ) : (
        <Outliner title={page.title} blocks={page.blocks} />
      )}
    </div>
  )
}

// ─── Dosage timeline ──────────────────────────────────────────────

function DosageTimeline({ supplementId }: { supplementId: number }) {
  const { data: periods, isLoading } = useSupplementPeriods(supplementId)
  const add = useAddSupplementPeriod()
  const changeDose = useChangeSupplementDose()
  type Mode = 'closed' | 'new' | 'change'
  const [mode, setMode] = useState<Mode>('closed')

  const activePeriod = periods?.find((p) => !p.end_date) ?? null

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-5 sm:p-6">
      <div className="flex items-center justify-between mb-4 flex-wrap gap-2">
        <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
          Dosage timeline
        </h2>
        <div className="flex items-center gap-2">
          {activePeriod && mode !== 'change' && (
            <button
              type="button"
              onClick={() => setMode('change')}
              className={ACTION_PILL_CLS}
              title="End the current dose and start a new one"
            >
              Change dose
            </button>
          )}
          <button
            type="button"
            onClick={() => setMode(mode === 'new' ? 'closed' : 'new')}
            className={SECONDARY_PILL_CLS}
          >
            {mode === 'new' ? 'Cancel' : '+ New period'}
          </button>
        </div>
      </div>

      {mode === 'change' && activePeriod && (
        <ChangeDoseForm
          activePeriod={activePeriod}
          onCancel={() => setMode('closed')}
          onSubmit={async ({ endCurrent, next }) => {
            await changeDose.mutateAsync({
              id: supplementId,
              end_current: endCurrent || undefined,
              start_next: next.start_date || undefined,
              brand: next.brand,
              morning_dose: next.morning_dose,
              evening_dose: next.evening_dose,
              form: next.form,
              frequency: next.frequency,
              notes: next.notes,
            })
            setMode('closed')
          }}
        />
      )}

      {mode === 'new' && (
        <PeriodForm
          onCancel={() => setMode('closed')}
          onSubmit={async (input) => {
            await add.mutateAsync({ supplementId, ...input })
            setMode('closed')
          }}
          submitLabel="Add period"
        />
      )}

      {isLoading ? (
        <div className="text-sm text-neutral-400">Loading…</div>
      ) : !periods || periods.length === 0 ? (
        <div className="text-sm text-neutral-400">No periods recorded yet.</div>
      ) : (
        <ol className="relative pl-5 space-y-4">
          <span className="absolute left-1.5 top-1.5 bottom-1.5 w-px bg-neutral-200 dark:bg-neutral-800" aria-hidden />
          {periods.map((p) => (
            <PeriodRow key={p.id} period={p} supplementId={supplementId} />
          ))}
        </ol>
      )}
    </div>
  )
}

function ChangeDoseForm({
  activePeriod,
  onSubmit,
  onCancel,
}: {
  activePeriod: SupplementPeriod
  onSubmit: (args: {
    endCurrent: string
    next: {
      brand?: string | null
      morning_dose?: string | null
      evening_dose?: string | null
      form?: string | null
      frequency?: string | null
      notes?: string | null
      start_date?: string | null
      end_date?: string | null
    }
  }) => Promise<void> | void
  onCancel: () => void
}) {
  const today = localDay()
  const yesterday = (() => {
    const d = new Date()
    d.setDate(d.getDate() - 1)
    return localDay(d)
  })()
  const defaultEndCurrent =
    activePeriod.start_date && activePeriod.start_date > yesterday
      ? activePeriod.start_date
      : yesterday

  const [endCurrent, setEndCurrent] = useState(defaultEndCurrent)
  const [startNext, setStartNext] = useState(today)
  const [morning, setMorning] = useState(activePeriod.morning_dose ?? '')
  const [evening, setEvening] = useState(activePeriod.evening_dose ?? '')
  const [brand, setBrand] = useState(activePeriod.brand ?? '')
  const [form, setForm] = useState(activePeriod.form ?? '')
  const [frequency, setFrequency] = useState(activePeriod.frequency ?? 'daily')
  const [notes, setNotes] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const canSubmit = !busy && (morning.trim() || evening.trim())

  return (
    <form
      onSubmit={async (e) => {
        e.preventDefault()
        if (!canSubmit) return
        setError(null)
        setBusy(true)
        try {
          await onSubmit({
            endCurrent,
            next: {
              brand: brand.trim() || null,
              morning_dose: morning.trim() || null,
              evening_dose: evening.trim() || null,
              form: form || null,
              frequency: frequency || null,
              start_date: startNext || null,
              end_date: null,
              notes: notes.trim() || null,
            },
          })
        } catch (err) {
          setError(err instanceof Error ? err.message : 'Could not change dose')
        } finally {
          setBusy(false)
        }
      }}
      className="border border-neutral-200 dark:border-neutral-800 rounded-xl p-4 mb-4 space-y-3"
    >
      <div className="text-[10px] uppercase tracking-[0.14em] font-semibold text-neutral-900 dark:text-white">
        Change dose
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <Field label="End current period on">
          <input type="date" value={endCurrent} onChange={(e) => setEndCurrent(e.target.value)} className={`${FIELD_CLS} w-full text-sm`} />
        </Field>
        <Field label="Start new period on">
          <input type="date" value={startNext} onChange={(e) => setStartNext(e.target.value)} className={`${FIELD_CLS} w-full text-sm`} />
        </Field>
        <Field label="New morning dose">
          <input value={morning} onChange={(e) => setMorning(e.target.value)} placeholder="e.g. 500mg" className={`${FIELD_CLS} w-full text-sm`} />
        </Field>
        <Field label="New evening dose">
          <input value={evening} onChange={(e) => setEvening(e.target.value)} placeholder="e.g. 200mg" className={`${FIELD_CLS} w-full text-sm`} />
        </Field>
        <Field label="Form">
          <select value={form} onChange={(e) => setForm(e.target.value)} className={`${FIELD_CLS} bg-white dark:bg-black w-full text-sm`}>
            <option value="">Any form</option>
            {SUPPLEMENT_FORMS.map((f) => (
              <option key={f} value={f}>{f}</option>
            ))}
          </select>
        </Field>
        <Field label="Frequency">
          <select value={frequency} onChange={(e) => setFrequency(e.target.value)} className={`${FIELD_CLS} bg-white dark:bg-black w-full text-sm`}>
            {SUPPLEMENT_FREQUENCIES.map((f) => (
              <option key={f.value} value={f.value}>{f.label}</option>
            ))}
          </select>
        </Field>
        <Field label="Brand">
          <input value={brand} onChange={(e) => setBrand(e.target.value)} className={`${FIELD_CLS} w-full text-sm`} />
        </Field>
        <Field label="Notes (optional)">
          <input value={notes} onChange={(e) => setNotes(e.target.value)} placeholder="why you changed it" className={`${FIELD_CLS} w-full text-sm`} />
        </Field>
      </div>

      {error && <p className="text-xs text-red-600 dark:text-red-400">{error}</p>}

      <div className="flex items-center justify-end gap-2">
        <button type="button" onClick={onCancel} className={SECONDARY_PILL_CLS}>
          Cancel
        </button>
        <button type="submit" disabled={!canSubmit} className={`${ACTION_PILL_CLS} disabled:opacity-40`}>
          {busy ? 'Saving…' : 'Change dose'}
        </button>
      </div>
    </form>
  )
}

function PeriodRow({ period, supplementId }: { period: SupplementPeriod; supplementId: number }) {
  const update = useUpdateSupplementPeriod()
  const del = useDeleteSupplementPeriod()
  const [editing, setEditing] = useState(false)
  const [confirmingDelete, setConfirmingDelete] = useState(false)
  const isActive = !period.end_date
  const range = formatDateRange(period.start_date, period.end_date)
  const dose = formatDose(period)
  const freqLabel =
    period.frequency && period.frequency !== 'daily'
      ? SUPPLEMENT_FREQUENCIES.find((f) => f.value === period.frequency)?.label ?? period.frequency
      : null
  const reasonLabel = period.end_reason ? END_REASON_LABEL[period.end_reason] ?? period.end_reason : null

  if (editing) {
    return (
      <li className="relative">
        <span
          className={`absolute -left-3.5 top-1.5 w-3 h-3 rounded-full ring-2 ring-white dark:ring-black ${
            isActive ? 'bg-emerald-500' : 'bg-neutral-400'
          }`}
          aria-hidden
        />
        <PeriodForm
          initial={period}
          onCancel={() => setEditing(false)}
          onSubmit={async (input) => {
            await update.mutateAsync({ supplementId, periodId: period.id, ...input })
            setEditing(false)
          }}
          submitLabel="Save changes"
        />
      </li>
    )
  }

  return (
    <li className="relative">
      <span
        className={`absolute -left-3.5 top-1.5 w-3 h-3 rounded-full ring-2 ring-white dark:ring-black ${
          isActive ? 'bg-emerald-500' : 'bg-neutral-400'
        }`}
        aria-hidden
      />
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="text-sm font-medium text-neutral-900 dark:text-white flex flex-wrap items-center gap-2 tabular-nums">
            <span>{range}</span>
            {isActive && (
              <span className="text-[10px] uppercase tracking-[0.14em] text-emerald-700 dark:text-emerald-400">
                Current
              </span>
            )}
            {!isActive && reasonLabel && (
              <span className="px-2 py-0.5 rounded-full text-[9px] uppercase tracking-[0.12em] border border-neutral-200 dark:border-neutral-800 text-neutral-500 dark:text-neutral-400">
                {reasonLabel}
              </span>
            )}
          </div>
          {(dose || period.brand || period.form || freqLabel) && (
            <div className="text-sm text-neutral-600 dark:text-neutral-300 mt-0.5">
              {[dose, period.brand, period.form, freqLabel].filter(Boolean).join(' · ')}
            </div>
          )}
          {period.notes && (
            <div className="prose-body text-[13px] text-neutral-500 dark:text-neutral-400 mt-1 whitespace-pre-wrap">
              {period.notes}
            </div>
          )}
        </div>
        <div className="flex items-center gap-2.5 shrink-0 text-[10px] uppercase tracking-[0.12em]">
          <button
            type="button"
            onClick={() => setEditing(true)}
            className="text-neutral-500 hover:text-neutral-900 dark:hover:text-white"
          >
            Edit
          </button>
          <button
            type="button"
            onClick={() => setConfirmingDelete(true)}
            className="text-neutral-400 hover:text-red-500"
          >
            Delete
          </button>
        </div>
      </div>
      {confirmingDelete && (
        <ConfirmDialog
          title="Delete this period?"
          message={`Remove the “${range}” dosage period from the timeline? This can't be undone.`}
          confirmLabel={del.isPending ? 'Deleting' : 'Delete'}
          busy={del.isPending}
          onCancel={() => setConfirmingDelete(false)}
          onConfirm={async () => {
            try {
              await del.mutateAsync({ supplementId, periodId: period.id })
              setConfirmingDelete(false)
            } catch {
              /* keep the dialog open so the user can retry */
            }
          }}
        />
      )}
    </li>
  )
}

function PeriodForm({
  initial,
  onSubmit,
  onCancel,
  submitLabel,
}: {
  initial?: SupplementPeriod
  onSubmit: (input: {
    brand?: string | null
    morning_dose?: string | null
    evening_dose?: string | null
    form?: string | null
    frequency?: string | null
    end_reason?: string | null
    notes?: string | null
    start_date?: string | null
    end_date?: string | null
  }) => Promise<void> | void
  onCancel: () => void
  submitLabel: string
}) {
  const [brand, setBrand] = useState(initial?.brand ?? '')
  const [morning, setMorning] = useState(initial?.morning_dose ?? '')
  const [evening, setEvening] = useState(initial?.evening_dose ?? '')
  const [form, setForm] = useState(initial?.form ?? '')
  const [frequency, setFrequency] = useState(initial?.frequency ?? 'daily')
  const [endReason, setEndReason] = useState(initial?.end_reason ?? '')
  const [start, setStart] = useState(initial?.start_date ?? '')
  const [end, setEnd] = useState(initial?.end_date ?? '')
  const [notes, setNotes] = useState(initial?.notes ?? '')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  return (
    <form
      onSubmit={async (e) => {
        e.preventDefault()
        setError(null)
        setBusy(true)
        try {
          await onSubmit({
            brand: brand.trim() || null,
            morning_dose: morning.trim() || null,
            evening_dose: evening.trim() || null,
            form: form || null,
            frequency: frequency || null,
            end_reason: end ? endReason || null : null,
            start_date: start || null,
            end_date: end || null,
            notes: notes.trim() || null,
          })
        } catch (err) {
          setError(err instanceof Error ? err.message : 'Could not save period')
        } finally {
          setBusy(false)
        }
      }}
      className="border border-neutral-200 dark:border-neutral-800 rounded-xl p-4 mb-4 grid grid-cols-1 sm:grid-cols-2 gap-3"
    >
      <Field label="Start date">
        <input type="date" value={start} onChange={(e) => setStart(e.target.value)} className={`${FIELD_CLS} w-full text-sm`} />
      </Field>
      <Field label="End date">
        <input type="date" value={end} onChange={(e) => setEnd(e.target.value)} className={`${FIELD_CLS} w-full text-sm`} />
      </Field>
      <Field label="Morning dose">
        <input value={morning} onChange={(e) => setMorning(e.target.value)} placeholder="e.g. 500mg" className={`${FIELD_CLS} w-full text-sm`} />
      </Field>
      <Field label="Evening dose">
        <input value={evening} onChange={(e) => setEvening(e.target.value)} placeholder="e.g. 200mg" className={`${FIELD_CLS} w-full text-sm`} />
      </Field>
      <Field label="Form">
        <select value={form} onChange={(e) => setForm(e.target.value)} className={`${FIELD_CLS} bg-white dark:bg-black w-full text-sm`}>
          <option value="">Any form</option>
          {SUPPLEMENT_FORMS.map((f) => (
            <option key={f} value={f}>{f}</option>
          ))}
        </select>
      </Field>
      <Field label="Frequency">
        <select value={frequency} onChange={(e) => setFrequency(e.target.value)} className={`${FIELD_CLS} bg-white dark:bg-black w-full text-sm`}>
          {SUPPLEMENT_FREQUENCIES.map((f) => (
            <option key={f.value} value={f.value}>{f.label}</option>
          ))}
        </select>
      </Field>
      <Field label="Brand">
        <input value={brand} onChange={(e) => setBrand(e.target.value)} className={`${FIELD_CLS} w-full text-sm`} />
      </Field>
      {end ? (
        <Field label="End reason">
          <select value={endReason} onChange={(e) => setEndReason(e.target.value)} className={`${FIELD_CLS} bg-white dark:bg-black w-full text-sm`}>
            <option value="">Unspecified</option>
            <option value="stopped">Stopped</option>
            <option value="paused">Paused</option>
            <option value="dose_change">Dose changed</option>
          </select>
        </Field>
      ) : (
        <Field label="Notes">
          <input value={notes} onChange={(e) => setNotes(e.target.value)} className={`${FIELD_CLS} w-full text-sm`} />
        </Field>
      )}
      {end && (
        <div className="sm:col-span-2">
          <Field label="Notes">
            <input value={notes} onChange={(e) => setNotes(e.target.value)} className={`${FIELD_CLS} w-full text-sm`} />
          </Field>
        </div>
      )}
      {error && <p className="sm:col-span-2 text-xs text-red-600 dark:text-red-400">{error}</p>}
      <div className="sm:col-span-2 flex items-center justify-end gap-2 mt-1">
        <button type="button" onClick={onCancel} className={SECONDARY_PILL_CLS}>
          Cancel
        </button>
        <button type="submit" disabled={busy} className={`${ACTION_PILL_CLS} disabled:opacity-40`}>
          {busy ? 'Saving…' : submitLabel}
        </button>
      </div>
    </form>
  )
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="block">
      <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
        {label}
      </span>
      <div className="mt-1">{children}</div>
    </label>
  )
}

function formatDateRange(start: string | null, end: string | null): string {
  if (!start && !end) return 'Undated period'
  const s = start ? formatDay(start, { day: 'numeric', month: 'short', year: 'numeric' }) : '?'
  const e = end ? formatDay(end, { day: 'numeric', month: 'short', year: 'numeric' }) : 'now'
  return `${s} → ${e}`
}

// ─── Wiki references ──────────────────────────────────────────────

function WikiReferences({ supplementId }: { supplementId: number }) {
  const { data: refs, isLoading } = useSupplementWikiReferences(supplementId)

  if (isLoading) {
    return null
  }

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-5 sm:p-6">
      <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white mb-3">
        Wiki references
      </h2>
      {!refs || refs.length === 0 ? (
        <p className="text-xs text-neutral-400">
          Nothing in the wiki links here yet. Use{' '}
          <code className="px-1 py-0.5 rounded bg-neutral-100 dark:bg-neutral-800">{'[[supp:Name]]'}</code>{' '}
          on a daily note or page to surface it here.
        </p>
      ) : (
        <ul className="space-y-4">
          {refs.map((r) => (
            <ReferenceItem key={r.page.id} ref_={r} />
          ))}
        </ul>
      )}
    </div>
  )
}

function ReferenceItem({ ref_ }: { ref_: SupplementWikiReference }) {
  return (
    <li>
      <div className="text-[11px] uppercase tracking-wider text-neutral-400 dark:text-neutral-500 mb-1">
        from{' '}
        <Link
          to={`/wiki/${encodeURIComponent(ref_.page.title)}`}
          className="text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid"
        >
          {ref_.page.title}
        </Link>
      </div>
      <div className="space-y-2 pl-2 border-l-2 border-neutral-200 dark:border-neutral-800">
        {ref_.matches.map((m, i) =>
          m.kind === 'block' ? (
            <div key={`b${m.id}`} className="text-[15px] text-neutral-800 dark:text-neutral-100">
              <Snippet content={m.content} />
              {m.children.length > 0 && (
                <div className="ml-4 mt-1 space-y-1 text-[13px] text-neutral-600 dark:text-neutral-300">
                  {m.children.map((c) => (
                    <Snippet key={c.id} content={c.content} />
                  ))}
                </div>
              )}
            </div>
          ) : (
            <div key={`m${i}`} className="text-[13px] italic text-neutral-600 dark:text-neutral-400">
              <Snippet content={m.snippet} />
            </div>
          ),
        )}
      </div>
    </li>
  )
}

const SNIPPET_MARKDOWN: Components = {
  img: ({ src, alt }) => (src ? <WikiImage src={src} alt={alt || ''} /> : null),
  p: ({ children }) => <span>{children}</span>,
  a: ({ href, children }) => (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      className="text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid break-all"
    >
      {children}
    </a>
  ),
}

function Snippet({ content }: { content: string }) {
  const processed = useMemo(() => preprocess(content), [content])
  return (
    <div className="prose-body">
      <ReactMarkdown urlTransform={safeUrlTransform} components={SNIPPET_MARKDOWN}>
        {processed}
      </ReactMarkdown>
    </div>
  )
}

const TYPED_PREFIX_RE = /^(book|song|album|artist|supp|metric):/i
const WIKILINK_RE = /\[\[([^\[\]\n]{1,500})\]\]/g
const BARE_URL_RE = /(?<![\w<(])((?:https?|ftp):\/\/[^\s)<>]+)(?![\w>)])/g

function preprocess(md: string): string {
  let out = md.replace(WIKILINK_RE, (_full, target: string) => {
    const t = target.trim()
    if (TYPED_PREFIX_RE.test(t)) return t.split(':').slice(1).join(':') || t
    return t
  })
  out = out.replace(BARE_URL_RE, '<$1>')
  return out
}
