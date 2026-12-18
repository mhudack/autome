/**
 * Generic API client for fetch requests.
 */

const API_BASE = ''

interface RequestOptions {
  headers?: Record<string, string>
  /** Aborts the request (e.g. AbortSignal.timeout). */
  signal?: AbortSignal
}

/** A failed request that keeps what the server said: the HTTP status, the
 *  machine-readable `code` when the endpoint sends one, and `detail`, which is
 *  user-ready copy on endpoints that send a code. Switch on `code` (then
 *  `status`), never on the wording. `message` is the detail when it's a
 *  string, so callers that only read `.message` see what they always did. */
export class ApiRequestError extends Error {
  status: number
  code: string | null
  detail: string | null
  constructor(status: number, code: string | null, detail: string | null) {
    super(detail || `API error: ${status}`)
    this.name = 'ApiRequestError'
    this.status = status
    this.code = code
    this.detail = detail
  }
}

async function handleResponse<T>(response: Response): Promise<T> {
  if (!response.ok) {
    const body = await response.json().catch(() => null)
    const detail = typeof body?.detail === 'string' ? body.detail : (body ? null : response.statusText || null)
    const code = typeof body?.code === 'string' ? body.code : null
    throw new ApiRequestError(response.status, code, detail)
  }
  // 204 No Content / empty bodies (common for DELETE) have nothing to parse —
  // calling response.json() on them throws and would reject an otherwise
  // successful request, skipping mutation onSuccess handlers.
  if (response.status === 204) return undefined as T
  const text = await response.text()
  if (!text) return undefined as T
  return JSON.parse(text) as T
}

export const api = {
  async get<T>(url: string, options?: RequestOptions): Promise<T> {
    const response = await fetch(`${API_BASE}${url}`, {
      method: 'GET',
      headers: options?.headers ? { ...options.headers } : undefined,
      credentials: 'include',
      signal: options?.signal,
    })
    return handleResponse<T>(response)
  },

  async post<T>(url: string, data?: unknown, options?: RequestOptions): Promise<T> {
    const isFormData = data instanceof FormData
    const headers: Record<string, string> = {
      ...options?.headers,
    }

    // Don't set Content-Type for FormData - browser will set it with boundary
    if (!isFormData) {
      headers['Content-Type'] = 'application/json'
    }

    const response = await fetch(`${API_BASE}${url}`, {
      method: 'POST',
      headers,
      credentials: 'include',
      body: isFormData ? data : JSON.stringify(data),
    })
    return handleResponse<T>(response)
  },

  async put<T>(url: string, data?: unknown, options?: RequestOptions): Promise<T> {
    const response = await fetch(`${API_BASE}${url}`, {
      method: 'PUT',
      headers: {
        'Content-Type': 'application/json',
        ...options?.headers,
      },
      credentials: 'include',
      body: JSON.stringify(data),
    })
    return handleResponse<T>(response)
  },

  async patch<T>(url: string, data?: unknown, options?: RequestOptions): Promise<T> {
    const response = await fetch(`${API_BASE}${url}`, {
      method: 'PATCH',
      headers: {
        'Content-Type': 'application/json',
        ...options?.headers,
      },
      credentials: 'include',
      body: JSON.stringify(data),
    })
    return handleResponse<T>(response)
  },

  async delete<T>(url: string, options?: RequestOptions): Promise<T> {
    const response = await fetch(`${API_BASE}${url}`, {
      method: 'DELETE',
      headers: options?.headers ? { ...options.headers } : undefined,
      credentials: 'include',
    })
    return handleResponse<T>(response)
  },
}
