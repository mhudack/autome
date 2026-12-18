import { useEffect } from 'react'
import { Navigate, Outlet, useLocation, useNavigate } from 'react-router-dom'
import { useAuth } from '../../contexts/AuthContext'
import { LoadingSpinner } from '../common/LoadingSpinner'
import { rememberReturnPath, takeReturnPath } from '../../lib/returnPath'

export function ProtectedRoute() {
  const { isAuthenticated, isLoading } = useAuth()
  const location = useLocation()
  const navigate = useNavigate()

  // Back to the page that was asked for before sign-in (lib/returnPath).
  // In an effect, so the one-time read happens once per sign-in.
  useEffect(() => {
    if (!isAuthenticated) return
    const back = takeReturnPath()
    if (back && back !== location.pathname + location.search + location.hash) navigate(back, { replace: true })
    // Only on the transition to signed in.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isAuthenticated])

  if (isLoading) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-neutral-50 dark:bg-neutral-950">
        <div className="text-center">
          <LoadingSpinner size="lg" />
          <p className="mt-4 text-neutral-600 dark:text-neutral-400">Loading...</p>
        </div>
      </div>
    )
  }

  if (!isAuthenticated) {
    rememberReturnPath(location.pathname + location.search + location.hash)
    return <Navigate to="/login" replace />
  }

  return <Outlet />
}
