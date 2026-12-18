import { hadSession } from './earlyAuth'

/**
 * Prefetches ONLY public static JS route chunks at boot (HUD-525) so
 * ProtectedRoute doesn't serialize route-chunk download behind `/api/auth/status`.
 * Imported exclusively by `main.tsx`.
 *
 * Security invariant: NEVER triggers authenticated data API calls or renders
 * protected UI before AuthContext confirms `isAuthenticated === true`.
 */

const PUBLIC_PREFIXES = ['/login', '/waitlist', '/privacy', '/terms', '/s/']

function isPublicPath(pathname: string): boolean {
  return PUBLIC_PREFIXES.some((p) => pathname === p || pathname.startsWith(p + '/'))
}

export function prefetchBootChunks(pathname: string, opts?: { force?: boolean }): void {
  if ((!opts?.force && !hadSession()) || pathname === '/login') {
    if (pathname === '/' || pathname === '/login') {
      void (import.meta.env.VITE_NATIVE_BUILD === '1'
        ? import('../pages/NativeLogin')
        : import('../pages/Login'))
    }
    return
  }
  if (isPublicPath(pathname)) return

  void import('../AppRoutes')
  if (pathname === '/') {
    void import('../pages/Dashboard')
  } else if (pathname === '/dna' || pathname.startsWith('/dna/')) {
    void import('../pages/DNA')
    if (pathname === '/dna') {
      const params =
        typeof window !== 'undefined'
          ? new URLSearchParams(window.location.search)
          : null
      const tab = params?.get('tab')
      const domain = params?.get('domain')
      if (tab === 'medications' || (!tab && domain === 'medications')) {
        void import('../components/dna/Insights')
      } else if (tab === 'ancestry') {
        void import('../components/genome/Ancestry')
      } else if (
        tab === 'browse' ||
        tab === 'important' ||
        tab === 'clinical' ||
        tab === 'traits' ||
        tab === 'drugs' ||
        tab === 'gwas' ||
        tab === 'clingen'
      ) {
        void import('../pages/VariantBrowser')
      } else if ((!tab && !domain) || tab === 'scores') {
        void import('../components/genome/GenomeMap')
      }
    }
  } else if (pathname === '/blood') {
    void import('../pages/BloodTests')
  } else if (pathname === '/workouts') {
    void import('../pages/Workouts')
  } else if (pathname === '/food') {
    void import('../pages/Food')
  } else if (pathname === '/wiki' || pathname.startsWith('/wiki/')) {
    void import('../pages/Wiki')
  } else if (pathname === '/oura') {
    void import('../pages/Oura')
  } else if (pathname === '/scales') {
    void import('../pages/Withings')
  } else if (pathname === '/supplements') {
    void import('../pages/Supplements')
  } else if (pathname === '/biological-age') {
    void import('../pages/BiologicalAge')
  } else if (pathname === '/habits') {
    void import('../pages/Habits')
  } else if (pathname === '/mood') {
    void import('../pages/Mood')
  } else if (pathname === '/settings') {
    void import('../pages/Settings')
  } else if (
    pathname === '/insights' ||
    pathname === '/narrative' ||
    pathname === '/correlations'
  ) {
    void import('../pages/Insights')
    const tab =
      typeof window !== 'undefined'
        ? new URLSearchParams(window.location.search).get('tab')
        : null
    const hash = typeof window !== 'undefined' ? window.location.hash : ''
    if ((pathname === '/insights' || pathname === '/narrative') && (tab === 'brief' || hash === '#genome-labs')) {
      void import('../components/dna/GenomeLabsBriefCard')
    } else if ((pathname === '/insights' || pathname === '/narrative') && (tab === 'fitness' || hash === '#training')) {
      void import('../components/workouts/FitnessBriefCard')
    } else if ((pathname === '/insights' || pathname === '/narrative') && tab === 'dna') {
      void import('../components/dna/DnaInsightsTab')
    }
  }
}
