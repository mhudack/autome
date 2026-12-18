/**
 * Monochrome geometric stroke icons for Autome navigation chrome (desktop
 * dropdowns, mobile drawer, user menu, and the native TestFlight bottom tab
 * bar). Drawn on a unified 24×24 optical grid with round caps/joins to match
 * the Direction 4A contour stroke grammar — replacing platform-inconsistent
 * desaturated system emoji.
 */

export type NavIconName =
  | 'dashboard'
  | 'insights'
  | 'narrative'
  | 'correlations'
  | 'wiki'
  | 'workouts'
  | 'food'
  | 'habits'
  | 'mood'
  | 'supplements'
  | 'glp1'
  | 'gratitude'
  | 'biometrics'
  | 'body-comp'
  | 'labs'
  | 'imaging'
  | 'dna'
  | 'bio-age'
  | 'history'
  | 'doctor-summary'
  | 'actions'
  | 'books'
  | 'location'
  | 'wallets'
  | 'jobs'
  | 'settings'
  | 'upload'
  | 'feedback'
  | 'support'
  | 'sun'
  | 'moon'
  | 'sign-out'

const BASE = {
  viewBox: '0 0 24 24',
  fill: 'none',
  stroke: 'currentColor',
  strokeLinecap: 'round' as const,
  strokeLinejoin: 'round' as const,
  'aria-hidden': true as const,
}

export function NavIcon({
  name,
  className = 'w-4 h-4 shrink-0',
}: {
  name: NavIconName
  className?: string
}) {
  const sw = 1.65
  switch (name) {
    case 'dashboard':
      return (
        <svg {...BASE} strokeWidth={sw} className={className}>
          <rect x="3.5" y="3.5" width="17" height="7" rx="1.75" />
          <rect x="3.5" y="13.5" width="7.25" height="7" rx="1.75" />
          <rect x="13.25" y="13.5" width="7.25" height="7" rx="1.75" />
        </svg>
      )
    case 'insights':
    case 'narrative':
      return (
        <svg {...BASE} strokeWidth={sw} className={className}>
          <path d="M4 6.5h16M4 12h12M4 17.5h8.5" />
          <circle cx="18.5" cy="16.5" r="2" />
        </svg>
      )
    case 'correlations':
      return (
        <svg {...BASE} strokeWidth={sw} className={className}>
          <path d="M4 19h16" />
          <path d="M5.5 16.5 18.5 6.5" strokeDasharray="2.5 2.5" />
          <circle cx="7" cy="15" r="1.5" />
          <circle cx="12" cy="11.5" r="1.5" />
          <circle cx="17" cy="7.5" r="1.5" />
        </svg>
      )
    case 'wiki':
      return (
        <svg {...BASE} strokeWidth={sw} className={className}>
          <path d="M12 5.5c-2-1.1-4.8-1.4-7.75-1v13.5c2.95-.4 5.75-.1 7.75 1 2-1.1 4.8-1.4 7.75-1V4.5c-2.95-.4-5.75-.1-7.75 1Z" />
          <path d="M12 5.5V19" />
        </svg>
      )
    case 'workouts':
      return (
        <svg {...BASE} strokeWidth={sw} className={className}>
          <path d="M7.5 12h9" />
          <rect x="5" y="7" width="2.5" height="10" rx="1" />
          <rect x="16.5" y="7" width="2.5" height="10" rx="1" />
          <path d="M2.5 9.5v5M21.5 9.5v5" />
        </svg>
      )
    case 'food':
      return (
        <svg {...BASE} strokeWidth={sw} className={className}>
          <path d="M6.5 3.5v5.75a2.75 2.75 0 0 0 5.5 0V3.5" />
          <path d="M9.25 3.5v17" />
          <path d="M17.25 3.5c-1.75 1.5-2.5 4-2.5 6.75v2.25h2.5v8" />
        </svg>
      )
    case 'habits':
      return (
        <svg {...BASE} strokeWidth={sw} className={className}>
          <circle cx="12" cy="12" r="8.5" />
          <path d="m8.75 12.25 2.25 2.25 4.5-4.75" />
        </svg>
      )
    case 'mood':
      return (
        <svg {...BASE} strokeWidth={sw} className={className}>
          <circle cx="12" cy="12" r="8.5" />
          <path d="M9 10h.01M15 10h.01" strokeWidth={2.2} />
          <path d="M9 14.5c.85 1 1.9 1.5 3 1.5s2.15-.5 3-1.5" />
        </svg>
      )
    case 'supplements':
      return (
        <svg {...BASE} strokeWidth={sw} className={className}>
          <path d="M12.03 7.03a3.5 3.5 0 0 1 4.94 4.94l-5 5a3.5 3.5 0 0 1-4.94-4.94l5-5Z" />
          <path d="M9.53 9.53 14.47 14.47" />
        </svg>
      )
    case 'glp1':
      return (
        <svg {...BASE} strokeWidth={sw} className={className}>
          <path d="m17.5 3.5 3 3M19 5l-2.5 2.5" />
          <path d="m14.5 5.5 4 4L10 18l-4-4 8.5-8.5Z" />
          <path d="M8 16 3.5 20.5" />
          <path d="m12 10 2 2M9.5 12.5l2 2" />
        </svg>
      )
    case 'gratitude':
      return (
        <svg {...BASE} strokeWidth={sw} className={className}>
          <path d="M12 4.5v2.5M12 17v2.5M4.5 12H7M17 12h2.5M6.7 6.7l1.75 1.75M15.55 15.55l1.75 1.75M17.3 6.7l-1.75 1.75M8.45 15.55 6.7 17.3" />
          <circle cx="12" cy="12" r="2.75" />
        </svg>
      )
    case 'biometrics':
      return (
        <svg {...BASE} strokeWidth={sw} className={className}>
          <path d="M3 12.5h3.75l2.25-5.5 3.5 10 2.75-6.5 1.75 2H21" />
        </svg>
      )
    case 'body-comp':
      return (
        <svg {...BASE} strokeWidth={sw} className={className}>
          <rect x="4" y="4" width="16" height="16" rx="3" />
          <path d="M8 10.5a5 5 0 0 1 8 0" />
          <path d="m12 11 1.75-2.25" />
        </svg>
      )
    case 'labs':
      return (
        <svg {...BASE} strokeWidth={sw} className={className}>
          <path d="M9.5 3.5h5M10.5 3.5v5.25l-4.6 8A2 2 0 0 0 7.65 20h8.7a2 2 0 0 0 1.75-3.25l-4.6-8V3.5" />
          <path d="M8 15h8" />
        </svg>
      )
    case 'imaging':
      return (
        <svg {...BASE} strokeWidth={sw} className={className}>
          <rect x="3.5" y="4.5" width="17" height="15" rx="2.5" />
          <circle cx="12" cy="12" r="3.5" />
          <path d="M12 8.5v7M8.5 12h7" />
        </svg>
      )
    case 'dna':
      return (
        <svg {...BASE} strokeWidth={sw} className={className}>
          <path d="M7 3.5c0 4.5 10 4.5 10 9s-10 4.5-10 8" />
          <path d="M17 3.5c0 4.5-10 4.5-10 9s10 4.5 10 8" />
          <path d="M8.5 6.5h7M9 12h6M8.5 17.5h7" />
        </svg>
      )
    case 'bio-age':
      return (
        <svg {...BASE} strokeWidth={sw} className={className}>
          <path d="M7 3.5h10M7 20.5h10" />
          <path d="M8 3.5v2.5c0 2.5 4 4.5 4 6s-4 3.5-4 6v2.5" />
          <path d="M16 3.5v2.5c0 2.5-4 4.5-4 6s4 3.5 4 6v2.5" />
        </svg>
      )
    case 'history':
      return (
        <svg {...BASE} strokeWidth={sw} className={className}>
          <rect x="5" y="3.5" width="14" height="17" rx="2" />
          <path d="M9 8.5h6M9 12h6M9 15.5h4" />
        </svg>
      )
    case 'doctor-summary':
      return (
        <svg {...BASE} strokeWidth={sw} className={className}>
          <rect x="5" y="3.5" width="14" height="17" rx="2" />
          <path d="M12 7.5v4M10 9.5h4" />
          <path d="M8.5 14.5h7M8.5 17.5h4.5" />
        </svg>
      )
    case 'actions':
      return (
        <svg {...BASE} strokeWidth={sw} className={className}>
          <path d="M9 6h11M9 12h11M9 18h11" />
          <path d="m4 6 1.25 1.25L7 5.25M4 12l1.25 1.25L7 11.25M4 18l1.25 1.25L7 17.25" />
        </svg>
      )
    case 'books':
      return (
        <svg {...BASE} strokeWidth={sw} className={className}>
          <path d="M5 4.5h3.5v15H5zM10.25 4.5h3.5v15h-3.5zM15.5 5l3.5-.75 2 14.5-3.5.75z" />
        </svg>
      )
    case 'location':
      return (
        <svg {...BASE} strokeWidth={sw} className={className}>
          <path d="M12 20.5s6.5-5.6 6.5-10.25a6.5 6.5 0 1 0-13 0C5.5 14.9 12 20.5 12 20.5Z" />
          <circle cx="12" cy="10.25" r="2.25" />
        </svg>
      )
    case 'wallets':
      return (
        <svg {...BASE} strokeWidth={sw} className={className}>
          <rect x="3.5" y="6" width="17" height="12.5" rx="2.25" />
          <path d="M15.5 12.25h5" />
          <circle cx="15.5" cy="12.25" r="0.75" fill="currentColor" stroke="none" />
        </svg>
      )
    case 'jobs':
      return (
        <svg {...BASE} strokeWidth={sw} className={className}>
          <circle cx="12" cy="12" r="8.5" />
          <path d="M12 7.5V12l3 2" />
        </svg>
      )
    case 'settings':
      return (
        <svg {...BASE} strokeWidth={sw} className={className}>
          <path d="M4 7h10M18 7h2M4 12h4M12 12h8M4 17h10M18 17h2" />
          <circle cx="16" cy="7" r="2" />
          <circle cx="10" cy="12" r="2" />
          <circle cx="16" cy="17" r="2" />
        </svg>
      )
    case 'upload':
      return (
        <svg {...BASE} strokeWidth={sw} className={className}>
          <path d="M12 16V4.5M7.5 9 12 4.5 16.5 9" />
          <path d="M4.5 15.5v3a1.5 1.5 0 0 0 1.5 1.5h12a1.5 1.5 0 0 0 1.5-1.5v-3" />
        </svg>
      )
    case 'feedback':
      return (
        <svg {...BASE} strokeWidth={sw} className={className}>
          <rect x="3.5" y="5.5" width="17" height="13" rx="2" />
          <path d="m4.5 7 7.5 5.5L19.5 7" />
        </svg>
      )
    case 'support':
      return (
        <svg {...BASE} strokeWidth={sw} className={className}>
          <path d="M5 6.5h14a1.5 1.5 0 0 1 1.5 1.5v8A1.5 1.5 0 0 1 19 17.5h-8l-4 3v-3H5A1.5 1.5 0 0 1 3.5 16V8A1.5 1.5 0 0 1 5 6.5Z" />
        </svg>
      )
    case 'sun':
      return (
        <svg {...BASE} strokeWidth={sw} className={className}>
          <circle cx="12" cy="12" r="4" />
          <path d="M12 3v2M12 19v2M3 12h2M19 12h2M5.6 5.6l1.45 1.45M16.95 16.95l1.45 1.45M18.4 5.6l-1.45 1.45M7.05 16.95 5.6 18.4" />
        </svg>
      )
    case 'moon':
      return (
        <svg {...BASE} strokeWidth={sw} className={className}>
          <path d="M19.5 14.5A7.5 7.5 0 0 1 9.5 4.5a7.5 7.5 0 1 0 10 10Z" />
        </svg>
      )
    case 'sign-out':
      return (
        <svg {...BASE} strokeWidth={sw} className={className}>
          <path d="M10 4.5H6a1.5 1.5 0 0 0-1.5 1.5v12A1.5 1.5 0 0 0 6 19.5h4" />
          <path d="M14.5 8.5 19 12l-4.5 3.5M19 12H9.5" />
        </svg>
      )
  }
}

/**
 * Redrawn native TestFlight bottom-bar icons (22×22 optical grid).
 * Active tabs gain a subtle tonal fill and firmer stroke weight (1.9 vs 1.55)
 * so the selected destination reads cleanly at a glance without color noise.
 */
export function TabIcon({
  tab,
  active,
  menuOpen = false,
}: {
  tab: 'home' | 'food' | 'wiki' | 'workouts' | 'menu'
  active: boolean
  menuOpen?: boolean
}) {
  const sw = active ? 1.9 : 1.55
  const tint = active ? 'currentColor' : 'none'
  const tintOpacity = active ? 0.14 : 0
  const cls = 'w-[22px] h-[22px]'

  switch (tab) {
    case 'home':
      return (
        <svg {...BASE} strokeWidth={sw} className={cls}>
          <path
            d="M3.75 10.5 12 3.75l8.25 6.75v8.25a1.5 1.5 0 0 1-1.5 1.5H5.25a1.5 1.5 0 0 1-1.5-1.5V10.5Z"
            fill={tint}
            fillOpacity={tintOpacity}
          />
          <path d="M9.5 20.25v-5.5a1 1 0 0 1 1-1h3a1 1 0 0 1 1 1v5.5" />
        </svg>
      )
    case 'food':
      return (
        <svg {...BASE} strokeWidth={sw} className={cls}>
          <path d="M6.25 3.75v5.5a2.75 2.75 0 0 0 5.5 0v-5.5" />
          <path d="M9 3.75v16.5" />
          <path
            d="M17.25 3.75c-1.85 1.55-2.75 4.15-2.75 7v2h2.75v7.5"
            fill={tint}
            fillOpacity={tintOpacity}
          />
        </svg>
      )
    case 'wiki':
      return (
        <svg {...BASE} strokeWidth={sw} className={cls}>
          <path
            d="M12 5.75c-2-1.15-4.75-1.45-7.75-1v13.5c3-.45 5.75-.15 7.75 1 2-1.15 4.75-1.45 7.75-1V4.75c-3-.45-5.75-.15-7.75 1Z"
            fill={tint}
            fillOpacity={tintOpacity}
          />
          <path d="M12 5.75v13.5M6.75 9.25h2.75M6.75 12.25h2.75M14.5 9.25h2.75M14.5 12.25h2.25" />
        </svg>
      )
    case 'workouts':
      return (
        <svg {...BASE} strokeWidth={sw} className={cls}>
          <path d="M8 12h8" />
          <rect x="5.25" y="6.75" width="2.75" height="10.5" rx="1" fill={tint} fillOpacity={tintOpacity} />
          <rect x="16" y="6.75" width="2.75" height="10.5" rx="1" fill={tint} fillOpacity={tintOpacity} />
          <rect x="2.75" y="9" width="2.5" height="6" rx="0.8" fill={tint} fillOpacity={tintOpacity} />
          <rect x="18.75" y="9" width="2.5" height="6" rx="0.8" fill={tint} fillOpacity={tintOpacity} />
        </svg>
      )
    case 'menu':
      if (menuOpen) {
        return (
          <svg {...BASE} strokeWidth={1.9} className={cls}>
            <path d="M6.5 6.5 17.5 17.5M17.5 6.5 6.5 17.5" />
          </svg>
        )
      }
      return (
        <svg {...BASE} strokeWidth={sw} className={cls}>
          <rect x="4" y="4" width="6.5" height="6.5" rx="1.75" fill={tint} fillOpacity={tintOpacity} />
          <rect x="13.5" y="4" width="6.5" height="6.5" rx="1.75" fill={tint} fillOpacity={tintOpacity} />
          <rect x="4" y="13.5" width="6.5" height="6.5" rx="1.75" fill={tint} fillOpacity={tintOpacity} />
          <rect x="13.5" y="13.5" width="6.5" height="6.5" rx="1.75" fill={tint} fillOpacity={tintOpacity} />
        </svg>
      )
  }
}
