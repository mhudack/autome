import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../lib/api'
import type { Recommendation, RecRating, RecStatus } from '../lib/recommendations'

/** HUD-392. Claude adds items through MCP; this page reads, edits, deletes. */
export function useRecommendations() {
  return useQuery({
    queryKey: ['recommendations'],
    queryFn: () => api.get<{ recommendations: Recommendation[]; count: number }>(
      '/api/recommendations?include_dropped=true'),
  })
}

export function useUpdateRecommendation() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ id, ...body }: {
      id: number; status?: RecStatus; rating?: RecRating | null; notes?: string | null
    }) => api.patch<Recommendation>(`/api/recommendations/${id}`, body),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['recommendations'] }),
  })
}

export function useDeleteRecommendation() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (id: number) => api.delete<{ deleted: boolean; id: number }>(`/api/recommendations/${id}`),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['recommendations'] }),
  })
}
