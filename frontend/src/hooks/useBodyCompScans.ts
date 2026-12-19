import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

export type ScanType = 'inbody' | 'dexa'

export interface BodyCompSegment {
  lean_kg?: number | null
  lean_pct_ideal?: number | null
  fat_kg?: number | null
  fat_pct?: number | null
  fat_pct_ideal?: number | null
  ecw_tbw?: number | null
}

export type SegmentKey = 'left_arm' | 'right_arm' | 'trunk' | 'left_leg' | 'right_leg'

export interface BodyCompScanPayload {
  scan_type: ScanType
  scan_date: string | null
  scan_time?: string | null
  device_model?: string | null
  facility_name?: string | null
  weight_kg?: number | null
  body_fat_pct?: number | null
  fat_mass_kg?: number | null
  lean_mass_kg?: number | null
  skeletal_muscle_mass_kg?: number | null
  bone_mineral_content_kg?: number | null
  total_body_water_kg?: number | null
  visceral_fat_level?: number | null
  visceral_fat_area_cm2?: number | null
  visceral_fat_mass_g?: number | null
  bmr_kcal?: number | null
  ecw_tbw_ratio?: number | null
  phase_angle_deg?: number | null
  inbody_score?: number | null
  bmd_total_g_cm2?: number | null
  bmd_t_score?: number | null
  bmd_z_score?: number | null
  almi_kg_m2?: number | null
  ag_ratio?: number | null
  segmental?: Partial<Record<SegmentKey, BodyCompSegment>> | null
  notes?: string | null
}

export interface BodyCompScan extends BodyCompScanPayload {
  id: number
  scan_date: string
  has_file: boolean
  created_at: string | null
}

export interface ExtractScanResponse {
  extracted: BodyCompScanPayload
  pages_read: number
}

export function useBodyCompScans() {
  return useQuery({
    queryKey: ['body-comp-scans'],
    queryFn: async (): Promise<BodyCompScan[]> => {
      const r = await fetch('/api/body-comp-scans', { credentials: 'include' })
      if (!r.ok) throw new Error(`scans ${r.status}`)
      return r.json()
    },
  })
}

export function useExtractBodyCompScan() {
  return useMutation({
    mutationFn: async ({
      file,
      scanTypeHint,
    }: {
      file: File
      scanTypeHint?: ScanType
    }): Promise<ExtractScanResponse> => {
      const form = new FormData()
      form.append('file', file, file.name || 'scan.pdf')
      if (scanTypeHint) form.append('scan_type_hint', scanTypeHint)
      const r = await fetch('/api/body-comp-scans/extract', {
        method: 'POST',
        body: form,
        credentials: 'include',
      })
      if (!r.ok) {
        const err = await r.json().catch(() => null)
        throw new Error(err?.detail || `Extraction failed (${r.status})`)
      }
      return r.json()
    },
  })
}

export function useCreateBodyCompScan() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({
      payload,
      file,
    }: {
      payload: BodyCompScanPayload
      file?: File | null
    }): Promise<BodyCompScan> => {
      const form = new FormData()
      form.append('payload', JSON.stringify(payload))
      if (file) form.append('file', file, file.name || 'scan.pdf')
      const r = await fetch('/api/body-comp-scans', {
        method: 'POST',
        body: form,
        credentials: 'include',
      })
      if (!r.ok) {
        const err = await r.json().catch(() => null)
        throw new Error(err?.detail || `Save failed (${r.status})`)
      }
      return r.json()
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: ['body-comp-scans'] }),
  })
}

export function useUpdateBodyCompScan() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({
      id,
      payload,
    }: {
      id: number
      payload: BodyCompScanPayload
    }): Promise<BodyCompScan> => {
      const r = await fetch(`/api/body-comp-scans/${id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
        credentials: 'include',
      })
      if (!r.ok) {
        const err = await r.json().catch(() => null)
        throw new Error(err?.detail || `Update failed (${r.status})`)
      }
      return r.json()
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: ['body-comp-scans'] }),
  })
}

export function useDeleteBodyCompScan() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (id: number) => {
      const r = await fetch(`/api/body-comp-scans/${id}`, {
        method: 'DELETE',
        credentials: 'include',
      })
      if (!r.ok) {
        const err = await r.json().catch(() => null)
        throw new Error(err?.detail || `Delete failed (${r.status})`)
      }
      return r.json()
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: ['body-comp-scans'] }),
  })
}
