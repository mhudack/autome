import type {
  VariantListResponse,
  VariantDetail,
  StatsOverview,
  DashboardStats,
  ChromosomeDistribution,
  ProcessingTask,
  PharmGKBListResponse,
  GWASListResponse,
  NotableFindingsResponse,
} from '../types'

const API_BASE = '/api'

/** An HTTP failure that keeps its status, so a caller can tell a confirmed
 *  404 apart from a 500 or a network failure. */
export class ApiError extends Error {
  status: number
  constructor(status: number) {
    super(`API error: ${status}`)
    this.status = status
  }
}

async function fetchJson<T>(url: string): Promise<T> {
  const response = await fetch(url)
  if (!response.ok) {
    throw new ApiError(response.status)
  }
  return response.json()
}

// Variants
export interface VariantFilters {
  page?: number
  page_size?: number
  chrom?: string
  zygosity?: string
  has_annotation?: boolean
  min_magnitude?: number
  repute?: string
  sort_by?: string
  sort_order?: string
}

export async function fetchVariants(filters: VariantFilters = {}): Promise<VariantListResponse> {
  const params = new URLSearchParams()

  Object.entries(filters).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== '') {
      params.set(key, String(value))
    }
  })

  return fetchJson(`${API_BASE}/variants/?${params}`)
}

export async function fetchImportantVariants(
  page = 1,
  pageSize = 50,
  minMagnitude = 2.0,
  repute?: string
): Promise<VariantListResponse> {
  const params = new URLSearchParams({
    page: String(page),
    page_size: String(pageSize),
    min_magnitude: String(minMagnitude),
  })

  if (repute) {
    params.set('repute', repute)
  }

  return fetchJson(`${API_BASE}/variants/important?${params}`)
}

export async function fetchClinicalVariants(
  page = 1,
  pageSize = 50,
  significance?: string,
  totalHint?: number
): Promise<VariantListResponse> {
  const params = new URLSearchParams({
    page: String(page),
    page_size: String(pageSize),
  })

  if (significance) {
    params.set('significance', significance)
  }
  // The server skips its count query on pages after the first when told the
  // total it already reported.
  if (totalHint != null && page > 1) {
    params.set('total_hint', String(totalHint))
  }

  return fetchJson(`${API_BASE}/variants/clinical?${params}`)
}

export async function fetchTraitVariants(
  page = 1,
  pageSize = 50
): Promise<VariantListResponse> {
  const params = new URLSearchParams({
    page: String(page),
    page_size: String(pageSize),
  })

  return fetchJson(`${API_BASE}/variants/traits?${params}`)
}

export async function fetchVariantByRsid(rsid: string): Promise<VariantDetail> {
  return fetchJson(`${API_BASE}/variants/rsid/${rsid}`)
}

export async function fetchVariantById(id: number): Promise<VariantDetail> {
  return fetchJson(`${API_BASE}/variants/${id}`)
}

// Search
export async function searchVariants(
  query: string,
  page = 1,
  pageSize = 50
): Promise<VariantListResponse> {
  const params = new URLSearchParams({
    q: query,
    page: String(page),
    page_size: String(pageSize),
  })

  return fetchJson(`${API_BASE}/search/?${params}`)
}

export async function autocompleteRsid(prefix: string, limit = 10): Promise<{
  suggestions: Array<{ rsid: string; magnitude: number | null; summary: string | null }>
}> {
  return fetchJson(`${API_BASE}/search/rsid/${prefix}?limit=${limit}`)
}

// Stats
export async function fetchStatsOverview(): Promise<StatsOverview> {
  return fetchJson(`${API_BASE}/stats/overview`)
}

export async function fetchDashboardStats(): Promise<DashboardStats> {
  return fetchJson(`${API_BASE}/stats/dashboard`)
}

export async function fetchChromosomeDistribution(): Promise<ChromosomeDistribution> {
  return fetchJson(`${API_BASE}/stats/chromosomes`)
}

export async function fetchProcessingStatus(): Promise<{ tasks: ProcessingTask[] }> {
  return fetchJson(`${API_BASE}/stats/processing`)
}

// PharmGKB
export async function fetchPharmGKBVariants(
  page = 1,
  pageSize = 50,
  drug?: string,
  gene?: string
): Promise<PharmGKBListResponse> {
  const params = new URLSearchParams({
    page: String(page),
    page_size: String(pageSize),
  })

  if (drug) params.set('drug', drug)
  if (gene) params.set('gene', gene)

  return fetchJson(`${API_BASE}/variants/pharmacogenomics/list?${params}`)
}

// GWAS
export async function fetchGWASVariants(
  page = 1,
  pageSize = 50,
  trait?: string,
  gene?: string,
  minPValue?: number
): Promise<GWASListResponse> {
  const params = new URLSearchParams({
    page: String(page),
    page_size: String(pageSize),
  })

  if (trait) params.set('trait', trait)
  if (gene) params.set('gene', gene)
  if (minPValue !== undefined) params.set('min_p_value', String(minPValue))

  return fetchJson(`${API_BASE}/variants/gwas/list?${params}`)
}

// Notable Findings (combined from all sources)
export async function fetchNotableFindings(limit = 20): Promise<NotableFindingsResponse> {
  return fetchJson(`${API_BASE}/variants/notable?limit=${limit}`)
}
