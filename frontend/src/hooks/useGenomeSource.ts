import { useQuery } from '@tanstack/react-query'
import { api } from '../lib/api'

/** The person's genome provenance — GET /api/genome/source (HUD-29, spec §5).
 *  Every genome page reads it to know whether absence means "not tested by
 *  your chip" (array) or the depth rule (whole genome). */

export type GenomeKind = 'wgs_vcf' | 'genome_bundle' | 'array'

export interface GenomeField {
  source: GenomeKind | null
  vendor: '23andme' | 'ancestry' | null
  chip: string | null
  build_original: string | null
  sites_assayed: number | null
  primary: boolean
  label: string | null          // "23andMe v5", "AncestryDNA v2"
}

export interface GenomeSourceRow {
  id: number | null
  kind: GenomeKind
  vendor: '23andme' | 'ancestry' | null
  chip: string | null
  build_in: string | null
  build_out: string | null
  counts: Record<string, number | Record<string, number> | null> & {
    rows?: number; called?: number; no_call?: number; lifted?: number; unlifted?: number
    stored?: number; skipped?: Record<string, number>
  }
  coverage: { sites_assayed?: number; sites_called?: number; call_rate?: number | null } & Record<string, unknown>
  concordance: { sites?: number; agree?: number; rate?: number | null; sample_mismatch?: boolean; against?: string } | null
  sex_inferred: string | null
  is_primary: boolean
  imported_at: string | null
  superseded_at: string | null
  job_id: string | null
}

export interface GenomeSourceResponse {
  genome: GenomeField
  primary: GenomeSourceRow | null
  sources: GenomeSourceRow[]
  coverage: {
    assay: 'array' | 'wgs'
    sites_assayed: number | null
    rows: number | null
    variant_calls: number | null
    reference_calls: number | null
    no_calls: number | null
  } | null
}

export function useGenomeSource() {
  const q = useQuery<GenomeSourceResponse>({
    queryKey: ['genomeSource'],
    queryFn: () => api.get<GenomeSourceResponse>('/api/genome/source'),
    staleTime: 60_000,
  })
  const genome = q.data?.genome
  return {
    ...q,
    genome,
    isArray: genome?.source === 'array',
    /** "23andMe v5" or null. */
    chipLabel: genome?.source === 'array' ? (genome.label || 'genotyping chip') : null,
    hasWgs: (
      genome?.source === 'wgs_vcf'
      || genome?.source === 'genome_bundle'
      || (q.data?.sources || []).some(s => s.is_primary && s.kind !== 'array')
    ),
  }
}

/** Fixed wording (spec §4.9 / §5). One place so every page says it the same way. */
export const NOT_TESTED = 'Not tested by your chip'
export const NO_CALL_CHIP = 'No call: on the chip, no genotype reported.'
export const ARRAY_ROW_LABEL = 'Array genotype · not clinically confirmed'
export const UNCONFIRMED_HEADER =
  'Unconfirmed chip calls. Rare-variant calls from genotyping chips require confirmation by sequencing.'
export const CYP2D6_ARRAY = 'Copy number and gene deletions/duplications not assayable from a chip.'
export const UPGRADE_LINE = 'Whole-genome sequencing reads the positions this chip does not.'

export function notAssayedSentence(chip: string | null): string {
  return `Not assayed: this position is not on the ${chip || 'genotyping'} chip.`
}
