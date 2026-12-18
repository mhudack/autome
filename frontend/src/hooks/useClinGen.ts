import { useQuery, useInfiniteQuery } from '@tanstack/react-query'
import { api } from '../lib/api'

export interface GeneValidityRecord {
  id: number
  gene_symbol: string
  hgnc_id: string | null
  disease: string | null
  mondo_id: string | null
  moi: string | null
  classification: string | null
  online_report: string | null
  classification_date: string | null
  gcep: string | null
}

export interface VariantPathogenicityRecord {
  id: number
  variant_id: string | null
  gene_symbol: string | null
  caid: string | null
  disease: string | null
  classification: string | null
  criteria: string | null
  report_link: string | null
  vcep: string | null
}

export interface DosageSensitivityRecord {
  id: number
  gene_symbol: string
  hgnc_id: string | null
  haploinsufficiency: string | null
  haploinsufficiency_desc: string | null
  triplosensitivity: string | null
  triplosensitivity_desc: string | null
  online_report: string | null
}

export interface PaginatedResponse<T> {
  items: T[]
  total: number
  page: number
  page_size: number
  total_pages: number
}

export interface ClinGenSummary {
  gene_validity_count: number
  variant_pathogenicity_count: number
  dosage_sensitivity_count: number
  definitive_genes: number
  pathogenic_variants: number
}

const API_BASE = '/api/clingen'

export function useClinGenSummary() {
  return useQuery({
    queryKey: ['clingen', 'summary'],
    queryFn: () => api.get<ClinGenSummary>(`${API_BASE}/summary`),
  })
}

interface GeneValidityParams {
  page?: number
  pageSize?: number
  gene?: string
  classification?: string
  search?: string
}


interface VariantPathogenicityParams {
  page?: number
  pageSize?: number
  gene?: string
  classification?: string
  search?: string
}


interface DosageSensitivityParams {
  page?: number
  pageSize?: number
  gene?: string
  search?: string
}


/**
 * Infinite versions, for the scrolling `BrowserPage` shell.
 *
 * ClinGen's envelope is `{items, total, page, total_pages}` rather than the
 * variants API's `{data, has_more}`, so "is there more" is a page comparison
 * here rather than a flag.
 */
const INFINITE_PAGE_SIZE = 100

function nextClinGenPage<T>(lastPage: PaginatedResponse<T>): number | undefined {
  return lastPage.page < lastPage.total_pages ? lastPage.page + 1 : undefined
}

export function useInfiniteGeneValidity(params: Omit<GeneValidityParams, 'page' | 'pageSize'> = {}) {
  const { gene, classification, search } = params
  return useInfiniteQuery({
    queryKey: ['clingen', 'gene-validity', 'infinite', gene, classification, search],
    queryFn: ({ pageParam = 1 }) => {
      const queryParams = new URLSearchParams()
      queryParams.set('page', String(pageParam))
      queryParams.set('page_size', String(INFINITE_PAGE_SIZE))
      if (gene) queryParams.set('gene', gene)
      if (classification) queryParams.set('classification', classification)
      if (search) queryParams.set('search', search)
      return api.get<PaginatedResponse<GeneValidityRecord>>(
        `${API_BASE}/gene-validity?${queryParams}`
      )
    },
    getNextPageParam: nextClinGenPage,
    initialPageParam: 1,
  })
}

export function useInfiniteVariantPathogenicity(
  params: Omit<VariantPathogenicityParams, 'page' | 'pageSize'> = {}
) {
  const { gene, classification, search } = params
  return useInfiniteQuery({
    queryKey: ['clingen', 'variants', 'infinite', gene, classification, search],
    queryFn: ({ pageParam = 1 }) => {
      const queryParams = new URLSearchParams()
      queryParams.set('page', String(pageParam))
      queryParams.set('page_size', String(INFINITE_PAGE_SIZE))
      if (gene) queryParams.set('gene', gene)
      if (classification) queryParams.set('classification', classification)
      if (search) queryParams.set('search', search)
      return api.get<PaginatedResponse<VariantPathogenicityRecord>>(
        `${API_BASE}/variants?${queryParams}`
      )
    },
    getNextPageParam: nextClinGenPage,
    initialPageParam: 1,
  })
}

export function useInfiniteDosageSensitivity(
  params: Omit<DosageSensitivityParams, 'page' | 'pageSize'> = {}
) {
  const { gene, search } = params
  return useInfiniteQuery({
    queryKey: ['clingen', 'dosage', 'infinite', gene, search],
    queryFn: ({ pageParam = 1 }) => {
      const queryParams = new URLSearchParams()
      queryParams.set('page', String(pageParam))
      queryParams.set('page_size', String(INFINITE_PAGE_SIZE))
      if (gene) queryParams.set('gene', gene)
      if (search) queryParams.set('search', search)
      return api.get<PaginatedResponse<DosageSensitivityRecord>>(
        `${API_BASE}/dosage?${queryParams}`
      )
    },
    getNextPageParam: nextClinGenPage,
    initialPageParam: 1,
  })
}
