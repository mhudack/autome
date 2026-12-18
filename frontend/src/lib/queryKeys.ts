/** Shared React Query keys kept tiny and dependency-free so AppRoutes /
 *  UploadContext can invalidate domain caches without pulling 20 kB+ lib files. */
export const INSIGHTS_QUERY_KEY = ['dna', 'insights'] as const
export const HEALTH_ACTIONS_QUERY_KEY = ['health-actions'] as const
