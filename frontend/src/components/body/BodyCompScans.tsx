import { useEffect, useMemo, useRef, useState } from 'react'
import { useLocation } from 'react-router-dom'
import {
  useBodyCompScans,
  useCreateBodyCompScan,
  useDeleteBodyCompScan,
  useExtractBodyCompScan,
  useUpdateBodyCompScan,
  type BodyCompScan,
  type BodyCompScanPayload,
  type BodyCompSegment,
  type ScanType,
  type SegmentKey,
} from '../../hooks/useBodyCompScans'
import { CardAddButton } from '../common/CardAddButton'
import { LoadingSpinner } from '../common/LoadingSpinner'
import { ModalDialog } from '../common/ModalDialog'
import { ACTION_PILL_CLS, FIELD_CLS, SECONDARY_PILL_CLS, togglePillCls } from '../common/controls'
import { PALETTE } from '../charts/colors'
import { localDay } from '../../hooks/useToday'
import { formatDay } from '../../lib/datetime'
import {
  formatBodyWeight,
  KG_PER_LB,
  parseNumber,
  roundHalf,
  type BodyWeightUnit,
} from '../../lib/units'
import type { PhotoTrendLookup } from './ProgressPhotos'

const INBODY_COLOR = PALETTE[0]
const DEXA_COLOR = PALETTE[3]

const SEGMENT_LABELS: { key: SegmentKey; label: string }[] = [
  { key: 'trunk', label: 'Torso' },
  { key: 'left_arm', label: 'Left arm' },
  { key: 'right_arm', label: 'Right arm' },
  { key: 'left_leg', label: 'Left leg' },
  { key: 'right_leg', label: 'Right leg' },
]

function scanTitle(s: Pick<BodyCompScan, 'scan_type' | 'device_model'>): string {
  if (s.device_model) return s.device_model
  return s.scan_type === 'dexa' ? 'DEXA' : 'InBody'
}

function modalityBadge(scanType: ScanType): string {
  return scanType === 'dexa' ? 'DEXA' : 'InBody'
}

function modalityColor(scanType: ScanType): string {
  return scanType === 'dexa' ? DEXA_COLOR : INBODY_COLOR
}

function fmtDate(day: string): string {
  return formatDay(day, { month: 'short', day: 'numeric', year: 'numeric' })
}

function massUnitLabel(wu: BodyWeightUnit): 'kg' | 'lb' {
  return wu === 'kg' ? 'kg' : 'lb'
}

function kgToInput(kg: number | null | undefined, wu: BodyWeightUnit): string {
  if (kg == null || !Number.isFinite(kg)) return ''
  const v = wu === 'kg' ? kg : kg / KG_PER_LB
  return String(roundHalf(v, 1))
}

function inputToKg(text: string, wu: BodyWeightUnit): number | null {
  const n = parseNumber(text)
  if (n == null) return null
  return roundHalf(wu === 'kg' ? n : n * KG_PER_LB, 2)
}

function numToInput(v: number | null | undefined, dec = 2): string {
  if (v == null || !Number.isFinite(v)) return ''
  return String(roundHalf(v, dec))
}

function formatMass(kg: number | null | undefined, wu: BodyWeightUnit): string {
  if (kg == null || !Number.isFinite(kg)) return '—'
  return formatBodyWeight(kg, wu === 'st' ? 'lb' : wu, 1)
}

function fmtPtsDelta(delta: number): string {
  if (Math.abs(delta) < 0.05) return '0.0 pts'
  return `${delta > 0 ? '+' : '−'}${Math.abs(delta).toFixed(1)} pts`
}

function visceralHeadline(s: BodyCompScan): { value: string; sub?: string } {
  if (s.scan_type === 'dexa') {
    if (s.visceral_fat_mass_g != null) {
      return {
        value: `${Math.round(s.visceral_fat_mass_g).toLocaleString('en-US')} g`,
        sub: s.visceral_fat_area_cm2 != null ? `${Math.round(s.visceral_fat_area_cm2)} cm²` : 'VAT mass',
      }
    }
    if (s.visceral_fat_area_cm2 != null) {
      return { value: `${Math.round(s.visceral_fat_area_cm2)} cm²`, sub: 'VAT area' }
    }
    return { value: '—' }
  }
  if (s.visceral_fat_level != null) {
    return {
      value: `Level ${roundHalf(s.visceral_fat_level, 1)}`,
      sub: s.visceral_fat_area_cm2 != null ? `${Math.round(s.visceral_fat_area_cm2)} cm²` : '1–20 scale',
    }
  }
  if (s.visceral_fat_area_cm2 != null) {
    return { value: `${Math.round(s.visceral_fat_area_cm2)} cm²`, sub: 'VFA' }
  }
  return { value: '—' }
}

interface FormState {
  scan_type: ScanType
  scan_date: string
  scan_time: string
  device_model: string
  facility_name: string
  weight: string
  body_fat_pct: string
  fat_mass: string
  lean_mass: string
  skeletal_muscle: string
  bone_mineral: string
  total_body_water: string
  visceral_fat_level: string
  visceral_fat_area_cm2: string
  visceral_fat_mass_g: string
  bmr_kcal: string
  ecw_tbw_ratio: string
  phase_angle_deg: string
  inbody_score: string
  bmd_total_g_cm2: string
  bmd_t_score: string
  bmd_z_score: string
  almi_kg_m2: string
  ag_ratio: string
  notes: string
  segmental: Partial<Record<SegmentKey, BodyCompSegment>> | null
}

function draftToForm(draft: Partial<BodyCompScanPayload> | null, wu: BodyWeightUnit): FormState {
  return {
    scan_type: draft?.scan_type === 'dexa' ? 'dexa' : 'inbody',
    scan_date: draft?.scan_date || localDay(),
    scan_time: draft?.scan_time || '',
    device_model: draft?.device_model || '',
    facility_name: draft?.facility_name || '',
    weight: kgToInput(draft?.weight_kg, wu),
    body_fat_pct: numToInput(draft?.body_fat_pct, 1),
    fat_mass: kgToInput(draft?.fat_mass_kg, wu),
    lean_mass: kgToInput(draft?.lean_mass_kg, wu),
    skeletal_muscle: kgToInput(draft?.skeletal_muscle_mass_kg, wu),
    bone_mineral: kgToInput(draft?.bone_mineral_content_kg, wu),
    total_body_water: kgToInput(draft?.total_body_water_kg, wu),
    visceral_fat_level: numToInput(draft?.visceral_fat_level, 1),
    visceral_fat_area_cm2: numToInput(draft?.visceral_fat_area_cm2, 1),
    visceral_fat_mass_g: numToInput(draft?.visceral_fat_mass_g, 0),
    bmr_kcal: numToInput(draft?.bmr_kcal, 0),
    ecw_tbw_ratio: numToInput(draft?.ecw_tbw_ratio, 3),
    phase_angle_deg: numToInput(draft?.phase_angle_deg, 1),
    inbody_score: numToInput(draft?.inbody_score, 0),
    bmd_total_g_cm2: numToInput(draft?.bmd_total_g_cm2, 3),
    bmd_t_score: numToInput(draft?.bmd_t_score, 1),
    bmd_z_score: numToInput(draft?.bmd_z_score, 1),
    almi_kg_m2: numToInput(draft?.almi_kg_m2, 2),
    ag_ratio: numToInput(draft?.ag_ratio, 2),
    notes: draft?.notes || '',
    segmental: draft?.segmental ?? null,
  }
}

function formToPayload(f: FormState, wu: BodyWeightUnit): BodyCompScanPayload {
  return {
    scan_type: f.scan_type,
    scan_date: f.scan_date || localDay(),
    scan_time: f.scan_time.trim() || null,
    device_model: f.device_model.trim() || null,
    facility_name: f.facility_name.trim() || null,
    weight_kg: inputToKg(f.weight, wu),
    body_fat_pct: parseNumber(f.body_fat_pct),
    fat_mass_kg: inputToKg(f.fat_mass, wu),
    lean_mass_kg: inputToKg(f.lean_mass, wu),
    skeletal_muscle_mass_kg: inputToKg(f.skeletal_muscle, wu),
    bone_mineral_content_kg: inputToKg(f.bone_mineral, wu),
    total_body_water_kg: inputToKg(f.total_body_water, wu),
    visceral_fat_level: parseNumber(f.visceral_fat_level),
    visceral_fat_area_cm2: parseNumber(f.visceral_fat_area_cm2),
    visceral_fat_mass_g: parseNumber(f.visceral_fat_mass_g),
    bmr_kcal: parseNumber(f.bmr_kcal),
    ecw_tbw_ratio: parseNumber(f.ecw_tbw_ratio),
    phase_angle_deg: parseNumber(f.phase_angle_deg),
    inbody_score: parseNumber(f.inbody_score),
    bmd_total_g_cm2: parseNumber(f.bmd_total_g_cm2),
    bmd_t_score: parseNumber(f.bmd_t_score),
    bmd_z_score: parseNumber(f.bmd_z_score),
    almi_kg_m2: parseNumber(f.almi_kg_m2),
    ag_ratio: parseNumber(f.ag_ratio),
    notes: f.notes.trim() || null,
    segmental: f.segmental,
  }
}

function FieldInput({
  label,
  value,
  onChange,
  placeholder,
  type = 'text',
  inputMode = 'decimal',
}: {
  label: string
  value: string
  onChange: (v: string) => void
  placeholder?: string
  type?: string
  inputMode?: 'text' | 'decimal' | 'numeric'
}) {
  return (
    <label className="block">
      <span className="block text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 mb-1">
        {label}
      </span>
      <input
        type={type}
        inputMode={type === 'text' ? inputMode : undefined}
        value={value}
        placeholder={placeholder}
        onChange={(e) => onChange(e.target.value)}
        className={`${FIELD_CLS} w-full px-2.5 py-1.5 text-base sm:text-xs tabular-nums`}
      />
    </label>
  )
}

function SegmentalTable({
  segmental,
  wu,
}: {
  segmental: Partial<Record<SegmentKey, BodyCompSegment>>
  wu: BodyWeightUnit
}) {
  const rows = SEGMENT_LABELS.filter(({ key }) => segmental[key] && Object.keys(segmental[key]!).length > 0)
  if (!rows.length) return null
  const hasLeanPct = rows.some(({ key }) => segmental[key]?.lean_pct_ideal != null)
  const hasFat = rows.some(({ key }) => segmental[key]?.fat_kg != null || segmental[key]?.fat_pct != null)
  const hasEcw = rows.some(({ key }) => segmental[key]?.ecw_tbw != null)
  const la = segmental.left_arm?.lean_kg
  const ra = segmental.right_arm?.lean_kg
  const ll = segmental.left_leg?.lean_kg
  const rl = segmental.right_leg?.lean_kg
  const symParts = [
    la != null && ra != null && la + ra > 0 && `Arms L/R ${((la - ra) / ((la + ra) / 2) * 100 >= 0 ? '+' : '−')}${Math.abs(((la - ra) / ((la + ra) / 2)) * 100).toFixed(1)}%`,
    ll != null && rl != null && ll + rl > 0 && `Legs L/R ${((ll - rl) / ((ll + rl) / 2) * 100 >= 0 ? '+' : '−')}${Math.abs(((ll - rl) / ((ll + rl) / 2)) * 100).toFixed(1)}%`,
  ].filter(Boolean)

  return (
    <div className="space-y-2">
      <div className="overflow-x-auto">
        <table className="w-full text-xs tabular-nums">
          <thead>
            <tr className="border-b border-neutral-100 dark:border-neutral-800 text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
              <th className="py-1.5 text-left font-medium">Region</th>
              <th className="py-1.5 text-right font-medium">Lean</th>
              {hasLeanPct && <th className="py-1.5 text-right font-medium">% ideal</th>}
              {hasFat && <th className="py-1.5 text-right font-medium">Fat</th>}
              {hasEcw && <th className="py-1.5 text-right font-medium">ECW/TBW</th>}
            </tr>
          </thead>
          <tbody className="divide-y divide-neutral-100 dark:divide-neutral-900">
            {rows.map(({ key, label }) => {
              const s = segmental[key]!
              return (
                <tr key={key}>
                  <td className="py-1.5 text-neutral-700 dark:text-neutral-300">{label}</td>
                  <td className="py-1.5 text-right font-medium text-neutral-900 dark:text-white">
                    {formatMass(s.lean_kg, wu)}
                  </td>
                  {hasLeanPct && (
                    <td className="py-1.5 text-right text-neutral-500 dark:text-neutral-400">
                      {s.lean_pct_ideal != null ? `${s.lean_pct_ideal.toFixed(1)}%` : '—'}
                    </td>
                  )}
                  {hasFat && (
                    <td className="py-1.5 text-right text-neutral-500 dark:text-neutral-400">
                      {s.fat_kg != null
                        ? formatMass(s.fat_kg, wu)
                        : s.fat_pct != null
                          ? `${s.fat_pct.toFixed(1)}%`
                          : '—'}
                    </td>
                  )}
                  {hasEcw && (
                    <td className="py-1.5 text-right text-neutral-500 dark:text-neutral-400">
                      {s.ecw_tbw != null ? s.ecw_tbw.toFixed(3) : '—'}
                    </td>
                  )}
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
      {symParts.length > 0 && (
        <div className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-400 dark:text-neutral-500">
          Symmetry · {symParts.join(' · ')}
        </div>
      )}
    </div>
  )
}

function ScanEditorModal({
  wu,
  existing,
  onClose,
}: {
  wu: BodyWeightUnit
  existing?: BodyCompScan | null
  onClose: () => void
}) {
  const fileRef = useRef<HTMLInputElement>(null)
  const extract = useExtractBodyCompScan()
  const create = useCreateBodyCompScan()
  const update = useUpdateBodyCompScan()

  const [step, setStep] = useState<'pick' | 'review'>(existing ? 'review' : 'pick')
  const [sourceFile, setSourceFile] = useState<File | null>(null)
  const [pagesRead, setPagesRead] = useState<number | null>(null)
  const [form, setForm] = useState<FormState>(() => draftToForm(existing ?? null, wu))

  const busy = extract.isPending || create.isPending || update.isPending
  const unitLbl = massUnitLabel(wu)

  const handleFile = (file: File) => {
    setSourceFile(file)
    extract.reset()
    extract.mutate(
      { file },
      {
        onSuccess: (res) => {
          setForm(draftToForm(res.extracted, wu))
          setPagesRead(res.pages_read)
          setStep('review')
        },
      },
    )
  }

  const submit = () => {
    const payload = formToPayload(form, wu)
    if (existing) {
      update.mutate(
        { id: existing.id, payload },
        { onSuccess: () => onClose() },
      )
    } else {
      create.mutate(
        { payload, file: sourceFile },
        { onSuccess: () => onClose() },
      )
    }
  }

  const patch = (key: keyof FormState, val: string) =>
    setForm((cur) => ({ ...cur, [key]: val }))

  const segCount = form.segmental ? Object.keys(form.segmental).length : 0

  return (
    <ModalDialog
      mobileSheet
      closedby={busy ? 'none' : 'any'}
      onClose={busy ? () => {} : onClose}
      ariaLabel={existing ? 'Edit body composition scan' : 'Upload InBody or DEXA scan'}
      className="sm:max-w-xl backdrop:bg-black/80"
    >
      <div className="bg-white dark:bg-black rounded-t-2xl sm:rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-hidden w-full max-h-[92dvh] sm:max-h-[calc(100dvh-2rem-env(safe-area-inset-top,0px)-env(safe-area-inset-bottom,0px))] flex flex-col pb-[env(safe-area-inset-bottom,0px)] sm:pb-0">
        <div className="sm:hidden flex justify-center pt-2 pb-1 shrink-0" aria-hidden="true">
          <div className="w-8 h-1 rounded-full bg-neutral-200 dark:bg-neutral-800" />
        </div>
        <div className="px-4 py-2.5 border-b border-neutral-100 dark:border-neutral-800 flex items-center justify-between gap-2 shrink-0">
          <div className="min-w-0">
            <h3 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
              {existing ? 'Edit Scan' : step === 'pick' ? 'Upload InBody / DEXA' : 'Review Scan'}
            </h3>
            <span className="block text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 truncate">
              {existing
                ? `${scanTitle(existing)} · ${fmtDate(existing.scan_date)}`
                : step === 'pick'
                  ? 'PDF export or photo of printed sheet'
                  : sourceFile
                    ? `${sourceFile.name}${pagesRead ? ` · ${pagesRead}p read` : ''}`
                    : 'Manual entry'}
            </span>
          </div>
          <button
            type="button"
            disabled={busy}
            onClick={onClose}
            aria-label="Close"
            className="shrink-0 inline-flex items-center justify-center min-h-[36px] sm:min-h-0 rounded-full border border-neutral-200 dark:border-neutral-800 px-3 py-1 text-[10px] uppercase tracking-[0.14em] text-neutral-700 dark:text-neutral-200 hover:border-neutral-900 dark:hover:border-white transition-colors disabled:opacity-50"
          >
            Close ✕
          </button>
        </div>

        <input
          ref={fileRef}
          type="file"
          accept=".pdf,application/pdf,image/*"
          className="hidden"
          onChange={(e) => {
            const f = e.target.files?.[0]
            if (f) handleFile(f)
            e.target.value = ''
          }}
        />

        {step === 'pick' ? (
          <div className="p-5 space-y-4 overflow-y-auto">
            {extract.isPending ? (
              <div className="py-10 flex flex-col items-center justify-center gap-3 text-center">
                <LoadingSpinner size="md" />
                <div className="text-xs uppercase tracking-[0.16em] text-neutral-500 dark:text-neutral-400">
                  Reading {sourceFile?.name || 'scan'}…
                </div>
              </div>
            ) : (
              <>
                <div className="rounded-xl border border-dashed border-neutral-300 dark:border-neutral-700 p-6 text-center space-y-3">
                  <p className="text-sm text-neutral-700 dark:text-neutral-300">
                    Upload an InBody result sheet (PDF or photo) or a DEXA report PDF.
                  </p>
                  <p className="text-xs text-neutral-500 dark:text-neutral-400">
                    Values are extracted for you to check before saving.
                  </p>
                  <div className="flex flex-wrap items-center justify-center gap-2 pt-1">
                    <button
                      type="button"
                      onClick={() => fileRef.current?.click()}
                      className={ACTION_PILL_CLS}
                    >
                      Choose PDF or photo
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        setSourceFile(null)
                        setForm(draftToForm(null, wu))
                        setStep('review')
                      }}
                      className={SECONDARY_PILL_CLS}
                    >
                      Enter manually
                    </button>
                  </div>
                </div>
                {extract.isError && (
                  <div role="alert" className="rounded-xl border border-red-200 dark:border-red-900/60 bg-red-50/50 dark:bg-red-950/20 px-3.5 py-2.5 text-xs text-red-700 dark:text-red-300 space-y-1">
                    <p>{(extract.error as Error)?.message || 'Could not read scan.'}</p>
                    <button
                      type="button"
                      onClick={() => {
                        setForm(draftToForm(null, wu))
                        setStep('review')
                      }}
                      className="underline text-[11px]"
                    >
                      Enter values manually with this file attached
                    </button>
                  </div>
                )}
              </>
            )}
          </div>
        ) : (
          <>
            <div className="p-4 space-y-4 overflow-y-auto flex-1 min-h-0">
              <div className="flex items-center justify-between gap-2 flex-wrap">
                <div className="flex gap-1" role="group" aria-label="Scan modality">
                  {(['inbody', 'dexa'] as const).map((t) => (
                    <button
                      key={t}
                      type="button"
                      onClick={() => setForm((cur) => ({ ...cur, scan_type: t }))}
                      aria-pressed={form.scan_type === t}
                      className={togglePillCls(form.scan_type === t)}
                    >
                      {modalityBadge(t)}
                    </button>
                  ))}
                </div>
                {segCount > 0 && (
                  <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                    {segCount} {segCount === 1 ? 'segment' : 'segments'} extracted
                  </span>
                )}
              </div>

              <div className="grid grid-cols-2 sm:grid-cols-3 gap-3">
                <FieldInput
                  label="Scan date"
                  type="date"
                  value={form.scan_date}
                  onChange={(v) => patch('scan_date', v)}
                />
                <FieldInput
                  label="Device model"
                  inputMode="text"
                  placeholder={form.scan_type === 'dexa' ? 'GE Lunar iDXA' : 'InBody 570'}
                  value={form.device_model}
                  onChange={(v) => patch('device_model', v)}
                />
                <div className="col-span-2 sm:col-span-1">
                  <FieldInput
                    label="Facility"
                    inputMode="text"
                    placeholder="Gym or clinic"
                    value={form.facility_name}
                    onChange={(v) => patch('facility_name', v)}
                  />
                </div>
              </div>

              <div className="grid grid-cols-2 sm:grid-cols-3 gap-3">
                <FieldInput label={`Weight (${unitLbl})`} value={form.weight} onChange={(v) => patch('weight', v)} />
                <FieldInput label="Body fat (%)" value={form.body_fat_pct} onChange={(v) => patch('body_fat_pct', v)} />
                <FieldInput label={`Fat mass (${unitLbl})`} value={form.fat_mass} onChange={(v) => patch('fat_mass', v)} />
                <FieldInput label={`Lean / fat-free (${unitLbl})`} value={form.lean_mass} onChange={(v) => patch('lean_mass', v)} />
                <FieldInput
                  label={form.scan_type === 'dexa' ? `App. lean (${unitLbl})` : `Skeletal muscle (${unitLbl})`}
                  value={form.skeletal_muscle}
                  onChange={(v) => patch('skeletal_muscle', v)}
                />
                <FieldInput label="Resting burn (kcal)" value={form.bmr_kcal} onChange={(v) => patch('bmr_kcal', v)} />
              </div>

              {form.scan_type === 'inbody' ? (
                <div className="grid grid-cols-2 sm:grid-cols-3 gap-3">
                  <FieldInput label="Visceral fat level" value={form.visceral_fat_level} onChange={(v) => patch('visceral_fat_level', v)} />
                  <FieldInput label="Visceral area (cm²)" value={form.visceral_fat_area_cm2} onChange={(v) => patch('visceral_fat_area_cm2', v)} />
                  <FieldInput label="ECW / TBW" value={form.ecw_tbw_ratio} onChange={(v) => patch('ecw_tbw_ratio', v)} />
                  <FieldInput label={`Body water (${unitLbl})`} value={form.total_body_water} onChange={(v) => patch('total_body_water', v)} />
                  <FieldInput label="Phase angle (°)" value={form.phase_angle_deg} onChange={(v) => patch('phase_angle_deg', v)} />
                  <FieldInput label="InBody score" value={form.inbody_score} onChange={(v) => patch('inbody_score', v)} />
                </div>
              ) : (
                <div className="grid grid-cols-2 sm:grid-cols-3 gap-3">
                  <FieldInput label="VAT mass (g)" value={form.visceral_fat_mass_g} onChange={(v) => patch('visceral_fat_mass_g', v)} />
                  <FieldInput label="VAT area (cm²)" value={form.visceral_fat_area_cm2} onChange={(v) => patch('visceral_fat_area_cm2', v)} />
                  <FieldInput label={`Bone mineral (${unitLbl})`} value={form.bone_mineral} onChange={(v) => patch('bone_mineral', v)} />
                  <FieldInput label="BMD (g/cm²)" value={form.bmd_total_g_cm2} onChange={(v) => patch('bmd_total_g_cm2', v)} />
                  <FieldInput label="BMD T-score" value={form.bmd_t_score} onChange={(v) => patch('bmd_t_score', v)} />
                  <FieldInput label="BMD Z-score" value={form.bmd_z_score} onChange={(v) => patch('bmd_z_score', v)} />
                  <FieldInput label="ALMI (kg/m²)" value={form.almi_kg_m2} onChange={(v) => patch('almi_kg_m2', v)} />
                  <FieldInput label="A/G ratio" value={form.ag_ratio} onChange={(v) => patch('ag_ratio', v)} />
                </div>
              )}

              <FieldInput
                label="Notes"
                inputMode="text"
                placeholder="Optional note (e.g. fasted morning)"
                value={form.notes}
                onChange={(v) => patch('notes', v)}
              />

              {form.segmental && segCount > 0 && (
                <div className="rounded-xl border border-neutral-100 dark:border-neutral-800 p-3">
                  <div className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 mb-1.5">
                    Extracted segmental breakdown
                  </div>
                  <SegmentalTable segmental={form.segmental} wu={wu} />
                </div>
              )}

              {(create.isError || update.isError) && (
                <p role="alert" className="text-xs text-red-600 dark:text-red-400">
                  {((create.error || update.error) as Error)?.message || 'Could not save scan.'}
                </p>
              )}
            </div>

            <div className="px-4 py-2.5 border-t border-neutral-100 dark:border-neutral-800 flex items-center justify-between gap-2 shrink-0">
              {!existing ? (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => setStep('pick')}
                  className={SECONDARY_PILL_CLS}
                >
                  Back
                </button>
              ) : (
                <span />
              )}
              <button
                type="button"
                disabled={busy || !form.scan_date}
                onClick={submit}
                className={`${ACTION_PILL_CLS} disabled:opacity-50`}
              >
                {create.isPending || update.isPending ? 'Saving…' : existing ? 'Save changes' : 'Save scan'}
              </button>
            </div>
          </>
        )}
      </div>
    </ModalDialog>
  )
}

function ScanDetailModal({
  scan,
  wu,
  scaleBfOnDate,
  onEdit,
  onClose,
}: {
  scan: BodyCompScan
  wu: BodyWeightUnit
  scaleBfOnDate: number | null
  onEdit: () => void
  onClose: () => void
}) {
  const remove = useDeleteBodyCompScan()
  const [confirmDelete, setConfirmDelete] = useState(false)
  const visceral = visceralHeadline(scan)
  const scaleDiff =
    scaleBfOnDate != null && scan.body_fat_pct != null ? scaleBfOnDate - scan.body_fat_pct : null

  return (
    <ModalDialog
      mobileSheet
      closedby={remove.isPending ? 'none' : 'any'}
      onClose={remove.isPending ? () => {} : onClose}
      ariaLabel={`${scanTitle(scan)} scan ${scan.scan_date}`}
      className="sm:max-w-lg backdrop:bg-black/80"
    >
      <div className="bg-white dark:bg-black rounded-t-2xl sm:rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-hidden w-full max-h-[92dvh] sm:max-h-[calc(100dvh-2rem-env(safe-area-inset-top,0px)-env(safe-area-inset-bottom,0px))] flex flex-col pb-[env(safe-area-inset-bottom,0px)] sm:pb-0">
        <div className="sm:hidden flex justify-center pt-2 pb-1 shrink-0" aria-hidden="true">
          <div className="w-8 h-1 rounded-full bg-neutral-200 dark:bg-neutral-800" />
        </div>
        <div className="px-4 py-2.5 border-b border-neutral-100 dark:border-neutral-800 flex items-center justify-between gap-2 shrink-0">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <span
                className="inline-block h-2 w-2 rounded-sm shrink-0"
                style={{ backgroundColor: modalityColor(scan.scan_type) }}
              />
              <h3 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white truncate">
                {scanTitle(scan)}
              </h3>
            </div>
            <div className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-400 dark:text-neutral-500">
              {fmtDate(scan.scan_date)}
              {scan.facility_name ? ` · ${scan.facility_name}` : ''}
            </div>
          </div>
          <button
            type="button"
            disabled={remove.isPending}
            onClick={onClose}
            aria-label="Close"
            className="shrink-0 inline-flex items-center justify-center min-h-[36px] sm:min-h-0 rounded-full border border-neutral-200 dark:border-neutral-800 px-3 py-1 text-[10px] uppercase tracking-[0.14em] text-neutral-700 dark:text-neutral-200 hover:border-neutral-900 dark:hover:border-white transition-colors disabled:opacity-50"
          >
            Close ✕
          </button>
        </div>

        <div className="p-4 space-y-4 overflow-y-auto flex-1 min-h-0">
          <div className="grid grid-cols-2 sm:grid-cols-3 gap-2.5 text-xs tabular-nums">
            {[
              { k: 'Body fat', v: scan.body_fat_pct != null ? `${scan.body_fat_pct.toFixed(1)}%` : '—' },
              { k: 'Weight', v: formatMass(scan.weight_kg, wu) },
              {
                k: scan.scan_type === 'dexa' ? 'App. lean' : 'Skeletal muscle',
                v: formatMass(scan.skeletal_muscle_mass_kg, wu),
              },
              { k: 'Lean / fat-free', v: formatMass(scan.lean_mass_kg, wu) },
              { k: 'Fat mass', v: formatMass(scan.fat_mass_kg, wu) },
              {
                k: 'Visceral fat',
                v: visceral.sub && visceral.value !== '—' ? `${visceral.value} · ${visceral.sub}` : visceral.value,
              },
              ...(scan.total_body_water_kg != null ? [{ k: 'Body water', v: formatMass(scan.total_body_water_kg, wu) }] : []),
              ...(scan.bone_mineral_content_kg != null ? [{ k: 'Bone mineral', v: formatMass(scan.bone_mineral_content_kg, wu) }] : []),
              ...(scan.ecw_tbw_ratio != null ? [{ k: 'ECW / TBW', v: scan.ecw_tbw_ratio.toFixed(3) }] : []),
              ...(scan.phase_angle_deg != null ? [{ k: 'Phase angle', v: `${scan.phase_angle_deg.toFixed(1)} deg` }] : []),
              ...(scan.bmr_kcal != null ? [{ k: 'Resting burn', v: `${Math.round(scan.bmr_kcal).toLocaleString('en-US')} kcal` }] : []),
              ...(scan.inbody_score != null ? [{ k: 'InBody score', v: String(Math.round(scan.inbody_score)) }] : []),
              ...(scan.bmd_total_g_cm2 != null ? [{ k: 'Total BMD', v: `${scan.bmd_total_g_cm2.toFixed(3)} g/cm²` }] : []),
              ...(scan.bmd_t_score != null ? [{ k: 'T-score', v: scan.bmd_t_score.toFixed(1) }] : []),
              ...(scan.bmd_z_score != null ? [{ k: 'Z-score', v: scan.bmd_z_score.toFixed(1) }] : []),
              ...(scan.almi_kg_m2 != null ? [{ k: 'ALMI (kg/m²)', v: scan.almi_kg_m2.toFixed(2) }] : []),
              ...(scan.ag_ratio != null ? [{ k: 'A/G ratio', v: scan.ag_ratio.toFixed(2) }] : []),
            ].map((item) => (
              <div key={item.k} className="rounded-xl border border-neutral-100 dark:border-neutral-800 px-3 py-2">
                <div className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
                  {item.k}
                </div>
                <div className="mt-0.5 text-sm font-semibold text-neutral-900 dark:text-white">{item.v}</div>
              </div>
            ))}
          </div>

          {scaleDiff != null && scaleBfOnDate != null && (
            <div className="text-xs tabular-nums text-neutral-500 dark:text-neutral-400">
              Scale 14d trend on {fmtDate(scan.scan_date)}: {scaleBfOnDate.toFixed(1)}% ({fmtPtsDelta(scaleDiff)} vs {modalityBadge(scan.scan_type)})
            </div>
          )}

          {scan.segmental && <SegmentalTable segmental={scan.segmental} wu={wu} />}

          {scan.notes && (
            <p className="text-xs text-neutral-500 dark:text-neutral-400 leading-relaxed">{scan.notes}</p>
          )}

          {remove.isError && (
            <p role="alert" className="text-xs text-red-600 dark:text-red-400">
              {(remove.error as Error)?.message || 'Could not delete scan.'}
            </p>
          )}
        </div>

        <div className="px-4 py-2.5 border-t border-neutral-100 dark:border-neutral-800 flex items-center justify-between gap-2 flex-wrap shrink-0">
          <div className="flex items-center gap-2">
            {scan.has_file && (
              <a
                href={`/api/body-comp-scans/${scan.id}/file`}
                target="_blank"
                rel="noopener noreferrer"
                className={SECONDARY_PILL_CLS}
              >
                Original file
              </a>
            )}
            <button type="button" disabled={remove.isPending} onClick={onEdit} className={SECONDARY_PILL_CLS}>
              Edit
            </button>
          </div>
          <div className="flex items-center gap-2">
            {!confirmDelete ? (
              <button
                type="button"
                onClick={() => {
                  remove.reset()
                  setConfirmDelete(true)
                }}
                className="inline-flex items-center justify-center min-h-[36px] sm:min-h-0 px-2.5 py-1 text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 hover:text-red-600 dark:hover:text-red-400 transition-colors"
              >
                Delete
              </button>
            ) : (
              <>
                <button
                  type="button"
                  disabled={remove.isPending}
                  onClick={() => setConfirmDelete(false)}
                  className={SECONDARY_PILL_CLS}
                >
                  Cancel
                </button>
                <button
                  type="button"
                  disabled={remove.isPending}
                  onClick={() =>
                    remove.mutate(scan.id, {
                      onSuccess: () => onClose(),
                    })
                  }
                  className="inline-flex items-center justify-center min-h-[36px] sm:min-h-0 px-3 py-1 rounded-full text-[10px] uppercase tracking-[0.14em] border border-red-300 dark:border-red-800 text-red-600 dark:text-red-400 hover:border-red-600 dark:hover:border-red-400 transition-colors disabled:opacity-50"
                >
                  {remove.isPending ? 'Deleting…' : 'Confirm delete'}
                </button>
              </>
            )}
          </div>
        </div>
      </div>
    </ModalDialog>
  )
}

export function BodyCompScansSection({
  wu,
  trendByDate,
  selectedScanId = null,
  onClearSelectedScan,
}: {
  wu: BodyWeightUnit
  trendByDate?: PhotoTrendLookup
  selectedScanId?: number | null
  onClearSelectedScan?: () => void
}) {
  const { data: scans, isLoading } = useBodyCompScans()
  const location = useLocation()
  const sectionRef = useRef<HTMLElement>(null)
  const [uploading, setUploading] = useState(false)
  const [selected, setSelected] = useState<BodyCompScan | null>(null)
  const [editing, setEditing] = useState<BodyCompScan | null>(null)
  const [showSegments, setShowSegments] = useState(false)

  useEffect(() => {
    if (location.hash !== '#scans') return
    const t = window.setTimeout(() => {
      sectionRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    }, 120)
    return () => window.clearTimeout(t)
  }, [location.hash])

  useEffect(() => {
    if (selectedScanId == null || !scans) return
    const hit = scans.find((s) => s.id === selectedScanId)
    if (hit) setSelected(hit)
    onClearSelectedScan?.()
  }, [selectedScanId, scans, onClearSelectedScan])

  const latest = scans?.[0] ?? null
  const prevSameModality = useMemo(() => {
    if (!latest || !scans) return null
    return scans.find((s) => s.id !== latest.id && s.scan_type === latest.scan_type) ?? null
  }, [latest, scans])

  const latestScaleBf = latest ? (trendByDate?.fat.get(latest.scan_date) ?? null) : null
  const scaleOffset =
    latest && latestScaleBf != null && latest.body_fat_pct != null
      ? latestScaleBf - latest.body_fat_pct
      : null
  const bfDeltaSame =
    latest?.body_fat_pct != null && prevSameModality?.body_fat_pct != null
      ? latest.body_fat_pct - prevSameModality.body_fat_pct
      : null

  return (
    <section
      ref={sectionRef}
      id="scans"
      className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-hidden scroll-mt-16"
    >
      <div className="px-4 py-2.5 border-b border-neutral-100 dark:border-neutral-800 flex items-center justify-between gap-2">
        <div className="flex items-baseline gap-2 min-w-0">
          <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white whitespace-nowrap">
            Clinical Scans
          </h2>
          <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 truncate">
            InBody · DEXA
          </span>
        </div>
        <div className="flex items-center gap-2.5 shrink-0">
          <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums whitespace-nowrap text-neutral-500 dark:text-neutral-400">
            {scans?.length ?? 0}
            <span className="hidden sm:inline">{scans?.length === 1 ? ' scan' : ' scans'}</span>
          </span>
          <CardAddButton label="Upload InBody or DEXA scan" onClick={() => setUploading(true)} />
        </div>
      </div>

      {isLoading ? (
        <div className="p-6">
          <LoadingSpinner size="sm" />
        </div>
      ) : !scans || scans.length === 0 ? (
        <div className="p-5 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <p className="text-sm text-neutral-500 dark:text-neutral-400 max-w-xl">
            Import InBody result sheets (PDF or photo) or DEXA reports to track body fat, skeletal muscle, visceral fat, and segmental balance alongside your scale.
          </p>
          <button
            type="button"
            onClick={() => setUploading(true)}
            className={`${SECONDARY_PILL_CLS} shrink-0 self-start sm:self-center`}
          >
            Upload scan
          </button>
        </div>
      ) : (
        <div className="divide-y divide-neutral-100 dark:divide-neutral-800">
          {latest && (
            <div className="p-4 space-y-3">
              <div className="flex items-center justify-between gap-2 flex-wrap">
                <div className="flex items-center gap-2 min-w-0 flex-wrap">
                  <span
                    className="inline-block h-2 w-2 rounded-sm shrink-0"
                    style={{ backgroundColor: modalityColor(latest.scan_type) }}
                  />
                  <span className="text-xs font-semibold text-neutral-900 dark:text-white">
                    {scanTitle(latest)}
                  </span>
                  <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-400 dark:text-neutral-500 truncate max-w-full">
                    {fmtDate(latest.scan_date)}
                    {latest.facility_name ? ` · ${latest.facility_name}` : ''}
                  </span>
                </div>
                {scaleOffset != null && latestScaleBf != null && (
                  <span className="text-[11px] tabular-nums text-neutral-500 dark:text-neutral-400">
                    Scale {latestScaleBf.toFixed(1)}% ({fmtPtsDelta(scaleOffset)} vs {modalityBadge(latest.scan_type)})
                  </span>
                )}
              </div>

              <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5 tabular-nums">
                <div className="rounded-xl border border-neutral-100 dark:border-neutral-800 px-3 py-2">
                  <div className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
                    Body fat
                  </div>
                  <div className="mt-0.5 text-base font-semibold text-neutral-900 dark:text-white">
                    {latest.body_fat_pct != null ? `${latest.body_fat_pct.toFixed(1)}%` : '—'}
                  </div>
                  {bfDeltaSame != null && (
                    <div className="text-[10px] text-neutral-500 dark:text-neutral-400">
                      {fmtPtsDelta(bfDeltaSame)} vs prior
                    </div>
                  )}
                </div>

                <div className="rounded-xl border border-neutral-100 dark:border-neutral-800 px-3 py-2">
                  <div className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
                    {latest.scan_type === 'dexa' ? 'Lean mass' : 'Skeletal muscle'}
                  </div>
                  <div className="mt-0.5 text-base font-semibold text-neutral-900 dark:text-white">
                    {latest.scan_type === 'dexa'
                      ? formatMass(latest.lean_mass_kg, wu)
                      : formatMass(latest.skeletal_muscle_mass_kg ?? latest.lean_mass_kg, wu)}
                  </div>
                  {latest.weight_kg != null && (
                    <div className="text-[10px] text-neutral-500 dark:text-neutral-400">
                      Wt {formatMass(latest.weight_kg, wu)}
                    </div>
                  )}
                </div>

                <div className="rounded-xl border border-neutral-100 dark:border-neutral-800 px-3 py-2">
                  <div className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
                    Visceral fat
                  </div>
                  <div className="mt-0.5 text-base font-semibold text-neutral-900 dark:text-white">
                    {visceralHeadline(latest).value}
                  </div>
                  {visceralHeadline(latest).sub && (
                    <div className="text-[10px] text-neutral-500 dark:text-neutral-400">
                      {visceralHeadline(latest).sub}
                    </div>
                  )}
                </div>

                <div className="rounded-xl border border-neutral-100 dark:border-neutral-800 px-3 py-2">
                  <div className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
                    {latest.scan_type === 'dexa' ? 'Bone density' : 'ECW / TBW'}
                  </div>
                  <div className="mt-0.5 text-base font-semibold text-neutral-900 dark:text-white">
                    {latest.scan_type === 'dexa'
                      ? latest.bmd_t_score != null
                        ? `T ${latest.bmd_t_score.toFixed(1)}`
                        : latest.bmd_total_g_cm2 != null
                          ? `${latest.bmd_total_g_cm2.toFixed(2)} g/cm²`
                          : '—'
                      : latest.ecw_tbw_ratio != null
                        ? latest.ecw_tbw_ratio.toFixed(3)
                        : latest.inbody_score != null
                          ? `Score ${Math.round(latest.inbody_score)}`
                          : '—'}
                  </div>
                  <div className="text-[10px] text-neutral-500 dark:text-neutral-400">
                    {latest.scan_type === 'dexa'
                      ? latest.almi_kg_m2 != null
                        ? `ALMI ${latest.almi_kg_m2.toFixed(1)}`
                        : latest.ag_ratio != null
                          ? `A/G ${latest.ag_ratio.toFixed(2)}`
                          : 'DEXA'
                      : latest.phase_angle_deg != null
                        ? `Phase ${latest.phase_angle_deg.toFixed(1)} deg`
                        : latest.bmr_kcal != null
                          ? `${Math.round(latest.bmr_kcal)} kcal`
                          : 'Water ratio'}
                  </div>
                </div>
              </div>

              {latest.segmental && Object.keys(latest.segmental).length > 0 && (
                <div>
                  <button
                    type="button"
                    aria-expanded={showSegments}
                    onClick={() => setShowSegments((v) => !v)}
                    className="min-h-[36px] sm:min-h-0 inline-flex items-center py-1 text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white transition-colors"
                  >
                    {showSegments ? 'Hide segmental breakdown' : 'Show segmental breakdown'}
                  </button>
                  {showSegments && (
                    <div className="mt-2.5 pt-2.5 border-t border-neutral-100 dark:border-neutral-800">
                      <SegmentalTable segmental={latest.segmental} wu={wu} />
                    </div>
                  )}
                </div>
              )}
            </div>
          )}

          <div className="divide-y divide-neutral-100 dark:divide-neutral-900">
            {scans.map((s) => (
              <button
                key={s.id}
                type="button"
                onClick={() => setSelected(s)}
                className="w-full px-4 py-2.5 flex items-center justify-between gap-3 text-left hover:bg-neutral-50 dark:hover:bg-neutral-950 transition-colors"
              >
                <div className="flex items-center gap-2 min-w-0">
                  <span
                    className="inline-block h-2 w-2 rounded-sm shrink-0"
                    style={{ backgroundColor: modalityColor(s.scan_type) }}
                  />
                  <span className="text-xs font-medium text-neutral-900 dark:text-white tabular-nums whitespace-nowrap">
                    {fmtDate(s.scan_date)}
                  </span>
                  <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 truncate">
                    {scanTitle(s)}
                  </span>
                </div>
                <div className="flex items-center gap-3 text-xs tabular-nums text-neutral-600 dark:text-neutral-300 shrink-0">
                  {s.body_fat_pct != null && (
                    <span className="font-semibold text-neutral-900 dark:text-white">
                      {s.body_fat_pct.toFixed(1)}%
                    </span>
                  )}
                  {(s.scan_type === 'dexa' ? (s.lean_mass_kg ?? s.skeletal_muscle_mass_kg) : (s.skeletal_muscle_mass_kg ?? s.lean_mass_kg)) != null && (
                    <span className="hidden sm:inline text-neutral-500 dark:text-neutral-400">
                      {formatMass(
                        s.scan_type === 'dexa'
                          ? (s.lean_mass_kg ?? s.skeletal_muscle_mass_kg)
                          : (s.skeletal_muscle_mass_kg ?? s.lean_mass_kg),
                        wu,
                      )}
                    </span>
                  )}
                  <span className="text-neutral-400">›</span>
                </div>
              </button>
            ))}
          </div>
        </div>
      )}

      {uploading && <ScanEditorModal wu={wu} onClose={() => setUploading(false)} />}
      {editing && (
        <ScanEditorModal
          wu={wu}
          existing={editing}
          onClose={() => {
            setEditing(null)
            setSelected(null)
          }}
        />
      )}
      {selected && !editing && (
        <ScanDetailModal
          scan={selected}
          wu={wu}
          scaleBfOnDate={trendByDate?.fat.get(selected.scan_date) ?? null}
          onEdit={() => setEditing(selected)}
          onClose={() => setSelected(null)}
        />
      )}
    </section>
  )
}
