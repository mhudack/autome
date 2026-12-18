import { useQuery, useInfiniteQuery } from '@tanstack/react-query'
import {
  fetchVariants,
  fetchImportantVariants,
  fetchClinicalVariants,
  fetchTraitVariants,
  fetchPharmGKBVariants,
  fetchGWASVariants,
  fetchNotableFindings,
  fetchVariantByRsid,
  fetchVariantById,
  searchVariants,
  type VariantFilters,
} from '../services/api'

export function useVariants(filters: VariantFilters = {}) {
  return useQuery({
    queryKey: ['variants', filters],
    queryFn: () => fetchVariants(filters),
  })
}

export function useInfiniteVariants(filters: Omit<VariantFilters, 'page'> = {}) {
  return useInfiniteQuery({
    queryKey: ['variants', 'infinite', filters],
    queryFn: ({ pageParam = 1 }) => fetchVariants({ ...filters, page: pageParam }),
    getNextPageParam: (lastPage) => (lastPage.has_more ? lastPage.page + 1 : undefined),
    initialPageParam: 1,
  })
}

export function useVariantByRsid(rsid: string | undefined) {
  return useQuery({
    queryKey: ['variant', 'rsid', rsid],
    queryFn: () => fetchVariantByRsid(rsid!),
    enabled: !!rsid,
  })
}

export function useVariantById(id: number | undefined) {
  return useQuery({
    queryKey: ['variant', 'id', id],
    queryFn: () => fetchVariantById(id!),
    enabled: !!id,
  })
}

/**
 * Infinite variants of the paged hooks above.
 *
 * The DNA browsers all scroll rather than page (see `BrowserPage`), so they
 * want `useInfiniteQuery`, not a page number in component state. The paged
 * hooks stay because other callers still use them.
 *
 * Page size is 100 rather than 50: rows are 52px, so 50 barely fills the
 * viewport and you hit the fetch boundary before you have finished reading the
 * first screen.
 */
const INFINITE_PAGE_SIZE = 100

export function useInfiniteImportantVariants(minMagnitude = 2.0, repute?: string) {
  return useInfiniteQuery({
    queryKey: ['variants', 'important', 'infinite', minMagnitude, repute],
    queryFn: ({ pageParam = 1 }) =>
      fetchImportantVariants(pageParam, INFINITE_PAGE_SIZE, minMagnitude, repute),
    getNextPageParam: (lastPage) => (lastPage.has_more ? lastPage.page + 1 : undefined),
    initialPageParam: 1,
  })
}

/**
 * The clinical list's count query is a join across the whole ClinVar
 * intersection, so page 1 pays for it once and every later page hands the
 * total back as `total_hint` instead of counting again. The page param
 * carries both numbers so the hint travels with the page it belongs to.
 */
interface ClinicalPageParam {
  page: number
  total_hint?: number
}

export function useInfiniteClinicalVariants(significance?: string) {
  return useInfiniteQuery({
    queryKey: ['variants', 'clinical', 'infinite', significance],
    queryFn: ({ pageParam }) =>
      fetchClinicalVariants(pageParam.page, INFINITE_PAGE_SIZE, significance, pageParam.total_hint),
    getNextPageParam: (lastPage, allPages): ClinicalPageParam | undefined =>
      lastPage.has_more
        ? { page: lastPage.page + 1, total_hint: allPages[0]?.total ?? lastPage.total }
        : undefined,
    initialPageParam: { page: 1 } as ClinicalPageParam,
  })
}

export function useInfiniteTraitVariants() {
  return useInfiniteQuery({
    queryKey: ['variants', 'traits', 'infinite'],
    queryFn: ({ pageParam = 1 }) => fetchTraitVariants(pageParam, INFINITE_PAGE_SIZE),
    getNextPageParam: (lastPage) => (lastPage.has_more ? lastPage.page + 1 : undefined),
    initialPageParam: 1,
  })
}

export function useInfinitePharmGKBVariants(drug?: string, gene?: string) {
  return useInfiniteQuery({
    queryKey: ['variants', 'pharmgkb', 'infinite', drug, gene],
    queryFn: ({ pageParam = 1 }) =>
      fetchPharmGKBVariants(pageParam, INFINITE_PAGE_SIZE, drug, gene),
    getNextPageParam: (lastPage) => (lastPage.has_more ? lastPage.page + 1 : undefined),
    initialPageParam: 1,
  })
}

export function useInfiniteGWASVariants(trait?: string, gene?: string, minPValue?: number) {
  return useInfiniteQuery({
    queryKey: ['variants', 'gwas', 'infinite', trait, gene, minPValue],
    queryFn: ({ pageParam = 1 }) =>
      fetchGWASVariants(pageParam, INFINITE_PAGE_SIZE, trait, gene, minPValue),
    getNextPageParam: (lastPage) => (lastPage.has_more ? lastPage.page + 1 : undefined),
    initialPageParam: 1,
  })
}

export function useInfiniteSearchVariants(query: string) {
  return useInfiniteQuery({
    queryKey: ['search', 'infinite', query],
    queryFn: ({ pageParam = 1 }) => searchVariants(query, pageParam, INFINITE_PAGE_SIZE),
    getNextPageParam: (lastPage) => (lastPage.has_more ? lastPage.page + 1 : undefined),
    initialPageParam: 1,
    enabled: query.length >= 2,
  })
}

/** The top findings across every annotation source, as `/variants/notable`
 *  ranks them. Rendered on the Important Findings page. */
export function useNotableFindings(limit = 20) {
  return useQuery({
    queryKey: ['variants', 'notable', limit],
    queryFn: () => fetchNotableFindings(limit),
  })
}
