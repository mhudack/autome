import { ReactNode, Suspense, lazy, useState, useEffect, useRef, useId, useCallback } from 'react'
import { useFeatures } from '../../hooks/useFeatures'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { UserMenu } from '../auth/UserMenu'
import { AutomeWordmark } from '../common/AutomeMark'
import { LoadingSpinner } from '../common/LoadingSpinner'
import { ModalDialog } from '../common/ModalDialog'
import { NavIcon, TabIcon, type NavIconName } from './NavIcons'
import { useAuth } from '../../contexts/AuthContext'
import { useTheme } from '../../contexts/ThemeContext'
import { PageErrorBoundary } from '../common/PageErrorBoundary'
import { FeedbackProvider, useOpenFeedback } from '../support/FeedbackProvider'
import { ImportActivityTray, ImportOverlayHost } from '../import/ImportActivityTray'
import { useSupportUnread } from '../../hooks/useSupport'
import { useGlp1Enabled, GLP1_PATH } from '../../hooks/useGlp1Enabled'
import { useGratitudeEnabled, GRATITUDE_PATH } from '../../hooks/useGratitude'
import { useHabitsEnabled, HABITS_PATH } from '../../hooks/useHabitsEnabled'
import { useVisualViewportTop } from '../../hooks/useVisualViewportTop'
import { IS_NATIVE } from '../../lib/config'
import { prefetchRouteChunk } from '../../lib/routePrefetch'

const UniversalSearchResults = lazy(() =>
  import('../search/UniversalSearchResults').then(m => ({ default: m.UniversalSearchResults })),
)

/** True if `itemPath` is the active nav target for `pathname`.
 *  Equality on '/' (so dashboard doesn't match every page), prefix-match
 *  with '/' boundary otherwise — so /wiki matches /wiki/graph and
 *  /wiki/2026-05-03 but not /wikifoo. */
function isPathActive(pathname: string, itemPath: string): boolean {
  if (itemPath === '/') return pathname === '/'
  return pathname === itemPath || pathname.startsWith(itemPath + '/')
}

interface LayoutProps {
  children: ReactNode
}

interface NavItem {
  path: string
  label: string
  icon: NavIconName
}

const navItems: NavItem[] = [
  { path: '/', label: 'Dashboard', icon: 'dashboard' },
  // HUD-416: Recommendations left the nav; /recommendations still works.
]

// Media and Claw folded together (2026-08): what's left after Music, Quotes,
// Podcasts, and Granola transcripts were killed is the desk drawer — books,
// location, wallets, scheduled jobs. Life admin, not health; operator/mike_only only.
const deskItems: (NavItem & { flag: 'mike_only' })[] = [
  { path: '/books', label: 'Books', icon: 'books', flag: 'mike_only' as const },
  { path: '/location', label: 'Location', icon: 'location', flag: 'mike_only' as const },
  { path: '/wallets', label: 'Wallets', icon: 'wallets', flag: 'mike_only' as const },
  { path: '/jobs', label: 'Jobs', icon: 'jobs', flag: 'mike_only' as const },
]

// Reorganized 2026-08 around what a person is doing, not where data comes
// from: what you DO (Daily), what your body MEASURES (Body), what the lab
// SAYS (Lab). Blood Pressure folded into Biometrics — a cuff reading is a
// biometric; the Withings/Oura split is provenance, invisible to the reader.
const dailyItems: NavItem[] = [
  // First: narrative + statistical correlations consolidated under one Daily
  // destination (HUD-533) — the thing to read before deciding anything else.
  { path: '/insights', label: 'Insights', icon: 'insights' },
  { path: '/wiki', label: 'Wiki', icon: 'wiki' },
  { path: '/workouts', label: 'Workouts', icon: 'workouts' },
  { path: '/food', label: 'Food', icon: 'food' },
  { path: '/habits', label: 'Habits', icon: 'habits' },
  { path: '/mood', label: 'Mood', icon: 'mood' },
  { path: '/supplements', label: 'Meds & Supplements', icon: 'supplements' },
]

// HUD-140: in the menu only while GLP-1 tracking is on in Settings. Off (or
// still loading) means absent, not greyed.
const glp1Item: NavItem = { path: GLP1_PATH, label: 'GLP-1', icon: 'glp1' }

// HUD-320: in the menu only while the gratitude journal is on.
const gratitudeItem: NavItem = { path: GRATITUDE_PATH, label: 'Gratitude', icon: 'gratitude' }

const bodyItems: NavItem[] = [
  { path: '/oura', label: 'Biometrics', icon: 'biometrics' },
  { path: '/scales', label: 'Body Comp', icon: 'body-comp' },
  { path: '/blood', label: 'Labs', icon: 'labs' },
  { path: '/imaging', label: 'Imaging', icon: 'imaging' },
  { path: '/dna', label: 'DNA Browser', icon: 'dna' },
  { path: '/biological-age', label: 'Biological Age', icon: 'bio-age' },
  { path: '/health-history', label: 'Health History', icon: 'history' },
  { path: '/summary/doctor', label: 'Doctor Summary', icon: 'doctor-summary' },
  { path: '/actions', label: 'Actions', icon: 'actions' },
]

function NavDropdown({
  label,
  items,
}: {
  label: string
  items: NavItem[]
}) {
  const [isOpen, setIsOpen] = useState(false)
  const dropdownRef = useRef<HTMLDivElement>(null)
  const location = useLocation()

  const activeItem = items.find(item => isPathActive(location.pathname, item.path))
  const isActive = Boolean(activeItem)

  // Close on navigation
  useEffect(() => {
    setIsOpen(false)
  }, [location.pathname])

  // Close on click outside or Escape
  useEffect(() => {
    if (!isOpen) return
    const handleClickOutside = (e: MouseEvent) => {
      if (dropdownRef.current && !dropdownRef.current.contains(e.target as Node)) {
        setIsOpen(false)
      }
    }
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setIsOpen(false)
    }
    document.addEventListener('mousedown', handleClickOutside)
    document.addEventListener('keydown', handleKeyDown)
    return () => {
      document.removeEventListener('mousedown', handleClickOutside)
      document.removeEventListener('keydown', handleKeyDown)
    }
  }, [isOpen])

  return (
    <div ref={dropdownRef} className="relative">
      <button
        type="button"
        onClick={() => setIsOpen(!isOpen)}
        aria-expanded={isOpen}
        aria-haspopup="menu"
        className={`flex items-center gap-1.5 px-3 py-1.5 rounded-full text-[13px] font-medium transition-colors ${
          isActive
            ? 'nav-active bg-neutral-900 dark:bg-white text-white dark:text-black'
            : isOpen
              ? 'bg-neutral-100 dark:bg-neutral-900 text-neutral-900 dark:text-white'
              : 'text-neutral-600 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white hover:bg-neutral-100/80 dark:hover:bg-neutral-900'
        }`}
      >
        <span>{label}</span>
        <svg
          className={`w-3.5 h-3.5 opacity-60 transition-transform duration-150 ${isOpen ? 'rotate-180 opacity-100' : ''}`}
          fill="none"
          stroke="currentColor"
          viewBox="0 0 24 24"
          aria-hidden="true"
        >
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.75} d="M6 9l6 6 6-6" />
        </svg>
      </button>

      {isOpen && (
        <div
          role="menu"
          className="absolute top-full left-0 mt-2 w-56 bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-1.5 z-50"
        >
          <div className="px-2.5 pt-1 pb-1.5 mb-1 border-b border-neutral-100 dark:border-neutral-800/80 text-[10px] font-semibold uppercase tracking-[0.16em] text-neutral-400 dark:text-neutral-500">
            {label}
          </div>
          <div className="space-y-0.5">
            {items.map((item) => {
              const current = isPathActive(location.pathname, item.path)
              return (
                <Link
                  key={item.path}
                  to={item.path}
                  role="menuitem"
                  onPointerEnter={() => prefetchRouteChunk(item.path)}
                  onFocus={() => prefetchRouteChunk(item.path)}
                  onClick={() => setIsOpen(false)}
                  className={`flex items-center gap-2.5 px-2.5 py-2 rounded-xl text-[13px] transition-colors ${
                    current
                      ? 'bg-neutral-900 dark:bg-white text-white dark:text-black font-medium'
                      : 'text-neutral-700 dark:text-neutral-300 hover:bg-neutral-100 dark:hover:bg-neutral-900 hover:text-neutral-900 dark:hover:text-white'
                  }`}
                >
                  <NavIcon
                    name={item.icon}
                    className={`w-4 h-4 shrink-0 ${
                      current ? 'opacity-100' : 'text-neutral-400 dark:text-neutral-500'
                    }`}
                  />
                  <span className="flex-1 truncate">{item.label}</span>
                  {current && (
                    <span className="w-1.5 h-1.5 rounded-full bg-white dark:bg-black shrink-0" aria-hidden="true" />
                  )}
                </Link>
              )
            })}
          </div>
        </div>
      )}
    </div>
  )
}


function isEditableTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false
  const tag = target.tagName
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return true
  if (target.isContentEditable) return true
  if (target.getAttribute('role') === 'textbox') return true
  return false
}

function GlobalSearch({
  isOpen,
  setIsOpen,
}: {
  isOpen: boolean
  setIsOpen: (open: boolean) => void
}) {
  const [query, setQuery] = useState('')
  const [activeOptionId, setActiveOptionId] = useState<string | undefined>(undefined)
  const inputRef = useRef<HTMLInputElement>(null)
  const inputId = useId()
  const listboxId = useId()
  const navigate = useNavigate()
  const location = useLocation()
  const prevRouteRef = useRef(`${location.pathname}${location.search}`)

  const handleClose = useCallback(() => {
    setIsOpen(false)
    setQuery('')
    setActiveOptionId(undefined)
  }, [setIsOpen])

  // Global keyboard shortcuts: Cmd/Ctrl+K toggles search from anywhere; `/`
  // opens search when not typing in an editable field or another modal.
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && !e.altKey && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        if (isOpen) {
          handleClose()
        } else {
          setIsOpen(true)
        }
        return
      }
      if (
        e.key === '/' &&
        !e.metaKey &&
        !e.ctrlKey &&
        !e.altKey &&
        !e.defaultPrevented &&
        !isOpen &&
        !isEditableTarget(e.target) &&
        !document.querySelector('dialog[open]')
      ) {
        e.preventDefault()
        setIsOpen(true)
      }
    }
    document.addEventListener('keydown', handleKeyDown)
    return () => document.removeEventListener('keydown', handleKeyDown)
  }, [isOpen, setIsOpen, handleClose])

  // Focus input when opening
  useEffect(() => {
    if (isOpen && inputRef.current) {
      inputRef.current.focus()
    }
  }, [isOpen])

  // Close cleanly if navigation happens while open
  useEffect(() => {
    const routeKey = `${location.pathname}${location.search}`
    if (routeKey !== prevRouteRef.current) {
      prevRouteRef.current = routeKey
      if (isOpen) handleClose()
    }
  }, [location.pathname, location.search, isOpen, handleClose])

  // Commands sit above search results: "Send feedback" (HUD-68) shows on
  // an empty query and on any query that names it.
  const openFeedback = useOpenFeedback()
  const trimmed = query.trim()
  const q = trimmed.toLowerCase()
  const showFeedbackCommand =
    q.length < 2 ||
    /^(send|feed|supp|help|bug|repo|prob|idea|ques)/.test(q) ||
    'send feedback'.includes(q)
  const runFeedback = () => {
    handleClose()
    openFeedback({ entry: 'cmdk' })
  }

  const handleViewAll = () => {
    const url = trimmed ? `/search?q=${encodeURIComponent(trimmed)}` : '/search'
    navigate(url)
    handleClose()
  }

  // Only renders the overlay when open (opened by Cmd+K, `/`, or the header search button)
  if (!isOpen) return null

  return (
    <ModalDialog
      onClose={handleClose}
      ariaLabel="Search"
      className="w-[calc(100%-1.5rem)] sm:w-[calc(100%-2rem)] max-w-2xl mt-3 sm:mt-[max(4rem,10vh)] mb-auto mx-auto"
    >
      <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-hidden">
        {/* Search input */}
        <div className="flex items-center gap-2.5 px-4 py-3 border-b border-neutral-200 dark:border-neutral-800">
          <svg className="w-4 h-4 text-neutral-400 shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.75} d="M21 21l-6-6m2-5a7 7 0 11-14 0 7 7 0 0114 0z" />
          </svg>
          <label htmlFor={inputId} className="sr-only">
            Search across Autome
          </label>
          <input
            id={inputId}
            ref={inputRef}
            type="text"
            role="combobox"
            aria-expanded={trimmed.length >= 2}
            aria-controls={listboxId}
            aria-activedescendant={activeOptionId}
            aria-autocomplete="list"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search DNA, labs, correlations, meds, wiki, workouts…"
            autoComplete="off"
            autoCorrect="off"
            autoCapitalize="none"
            spellCheck={false}
            className="flex-1 min-w-0 bg-transparent border-none outline-none no-focus-ring text-base sm:text-sm text-neutral-900 dark:text-white placeholder:text-neutral-400 dark:placeholder:text-neutral-500"
            onKeyDown={(e) => {
              if (e.key === 'Escape') {
                e.preventDefault()
                handleClose()
              } else if (e.key === 'Enter') {
                if (e.nativeEvent.isComposing || e.keyCode === 229) return
                if (e.shiftKey) {
                  e.preventDefault()
                  handleViewAll()
                } else if (showFeedbackCommand && trimmed.length < 2) {
                  e.preventDefault()
                  runFeedback()
                }
              }
            }}
          />
          {query && (
            <button
              type="button"
              onClick={() => {
                setQuery('')
                inputRef.current?.focus()
              }}
              aria-label="Clear search"
              className="p-1.5 rounded-lg text-neutral-400 hover:text-neutral-900 dark:hover:text-white hover:bg-neutral-100 dark:hover:bg-neutral-900"
            >
              <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.75} d="M6 18L18 6M6 6l12 12" />
              </svg>
            </button>
          )}
          <button
            type="button"
            onClick={handleClose}
            aria-label="Close search"
            className="shrink-0 p-1.5 sm:px-2 sm:py-1 rounded-lg text-neutral-500 hover:text-neutral-900 dark:hover:text-white hover:bg-neutral-100 dark:hover:bg-neutral-900"
          >
            <span className="hidden sm:inline text-[10px] uppercase tracking-[0.12em]">Esc</span>
            <svg className="w-5 h-5 sm:hidden" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.75} d="M6 18L18 6M6 6l12 12" />
            </svg>
          </button>
        </div>

        {/* Commands & quick jump */}
        {(showFeedbackCommand || trimmed.length < 2) && (
          <div className="divide-y divide-neutral-100 dark:divide-neutral-800 border-b border-neutral-100 dark:border-neutral-800">
            {showFeedbackCommand && (
              <button
                type="button"
                onClick={runFeedback}
                className="w-full flex items-baseline justify-between gap-3 px-4 py-2.5 text-left hover:bg-neutral-50 dark:hover:bg-neutral-900/60 transition-colors"
              >
                <span className="text-[13px] text-neutral-900 dark:text-white">Send feedback</span>
                <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">Command</span>
              </button>
            )}
            {trimmed.length < 2 && (
              <button
                type="button"
                onClick={handleViewAll}
                className="w-full flex items-baseline justify-between gap-3 px-4 py-2.5 text-left hover:bg-neutral-50 dark:hover:bg-neutral-900/60 transition-colors"
              >
                <span className="text-[13px] text-neutral-900 dark:text-white">Open full search page</span>
                <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">/search</span>
              </button>
            )}
          </div>
        )}

        {/* Results */}
        <Suspense fallback={<div className="p-6 flex justify-center"><LoadingSpinner size="sm" /></div>}>
          <UniversalSearchResults
            query={query}
            isOpen={true}
            onClose={handleClose}
            onNavigate={handleClose}
            inline={true}
            listboxId={listboxId}
            onActiveOptionChange={setActiveOptionId}
          />
        </Suspense>

        {/* Footer with view all link */}
        {trimmed.length >= 2 && (
          <div className="flex items-center justify-between gap-3 px-4 py-2.5 border-t border-neutral-200 dark:border-neutral-800 bg-neutral-50 dark:bg-neutral-950">
            <span className="hidden sm:inline text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500">
              ↑↓ Navigate · ↵ Open · Esc Close
            </span>
            <button
              type="button"
              onClick={handleViewAll}
              className="w-full sm:w-auto text-center sm:text-right text-[11px] uppercase tracking-[0.14em] text-neutral-600 dark:text-neutral-300 hover:text-neutral-900 dark:hover:text-white transition-colors"
            >
              View all in Search <span className="text-neutral-400 dark:text-neutral-500">⇧↵</span>
            </button>
          </div>
        )}
      </div>
    </ModalDialog>
  )
}

/** Monochrome fixed bottom tab bar on native iOS / TestFlight (md:hidden):
 *  one tap to the daily destinations, plus Menu for the full drawer. */
function MobileBottomBar({
  pathname,
  menuOpen,
  onToggleMenu,
  onNavigate,
}: {
  pathname: string
  menuOpen: boolean
  onToggleMenu: () => void
  onNavigate: () => void
}) {
  const itemCls = (active: boolean) =>
    `relative flex-1 flex flex-col items-center justify-center gap-1 pt-2 pb-1.5 min-h-[54px] transition-colors ${
      active
        ? 'text-neutral-900 dark:text-white font-semibold'
        : 'text-neutral-500 dark:text-neutral-400 hover:text-neutral-800 dark:hover:text-neutral-200'
    }`
  const labelCls = 'text-[9px] uppercase tracking-[0.12em] leading-none'
  const indicator = (active: boolean) =>
    active ? (
      <span
        className="absolute top-0 left-1/2 -translate-x-1/2 w-6 h-[2px] rounded-full bg-neutral-900 dark:bg-white"
        aria-hidden="true"
      />
    ) : null

  const homeActive = !menuOpen && isPathActive(pathname, '/')
  const foodActive = !menuOpen && isPathActive(pathname, '/food')
  const wikiActive = !menuOpen && isPathActive(pathname, '/wiki')
  const workoutsActive = !menuOpen && isPathActive(pathname, '/workouts')

  return (
    <nav
      aria-label="Primary mobile navigation"
      data-mobile-bottom-bar
      className="md:hidden print:hidden fixed inset-x-0 bottom-0 z-40 bg-white/95 dark:bg-black/95 backdrop-blur-md border-t border-neutral-200 dark:border-neutral-800 pb-[env(safe-area-inset-bottom)]"
    >
      <div className="flex items-stretch">
        <Link to="/" onClick={onNavigate} onTouchStart={() => prefetchRouteChunk('/')} onPointerEnter={() => prefetchRouteChunk('/')} aria-current={homeActive ? 'page' : undefined} className={itemCls(homeActive)}>
          {indicator(homeActive)}
          <TabIcon tab="home" active={homeActive} />
          <span className={labelCls}>Home</span>
        </Link>
        <Link to="/food" onClick={onNavigate} onTouchStart={() => prefetchRouteChunk('/food')} onPointerEnter={() => prefetchRouteChunk('/food')} aria-current={foodActive ? 'page' : undefined} className={itemCls(foodActive)}>
          {indicator(foodActive)}
          <TabIcon tab="food" active={foodActive} />
          <span className={labelCls}>Food</span>
        </Link>
        <Link to="/wiki" onClick={onNavigate} onTouchStart={() => prefetchRouteChunk('/wiki')} onPointerEnter={() => prefetchRouteChunk('/wiki')} aria-current={wikiActive ? 'page' : undefined} className={itemCls(wikiActive)}>
          {indicator(wikiActive)}
          <TabIcon tab="wiki" active={wikiActive} />
          <span className={labelCls}>Wiki</span>
        </Link>
        <Link to="/workouts" onClick={onNavigate} onTouchStart={() => prefetchRouteChunk('/workouts')} onPointerEnter={() => prefetchRouteChunk('/workouts')} aria-current={workoutsActive ? 'page' : undefined} className={itemCls(workoutsActive)}>
          {indicator(workoutsActive)}
          <TabIcon tab="workouts" active={workoutsActive} />
          <span className={labelCls}>Workouts</span>
        </Link>
        <button
          type="button"
          onClick={onToggleMenu}
          aria-expanded={menuOpen}
          className={itemCls(menuOpen)}
        >
          {indicator(menuOpen)}
          <TabIcon tab="menu" active={menuOpen} menuOpen={menuOpen} />
          <span className={labelCls}>Menu</span>
        </button>
      </div>
    </nav>
  )
}

/** Help, in the phone menu: Send feedback and the person's requests. */
function MobileHelpItems({
  pathname,
  tileCls,
  iconCls,
  onDone,
}: {
  pathname: string
  tileCls: (active: boolean) => string
  iconCls: (active: boolean) => string
  onDone: () => void
}) {
  const openFeedback = useOpenFeedback()
  const unread = useSupportUnread().data?.count ?? 0
  const supportActive = isPathActive(pathname, '/support')
  return (
    <>
      <button type="button" onClick={() => { onDone(); openFeedback({ entry: 'menu' }) }} className={tileCls(false)}>
        <NavIcon name="feedback" className={iconCls(false)} />
        <span className="truncate">Feedback</span>
      </button>
      <Link to="/support" onClick={onDone} className={tileCls(supportActive)}>
        <NavIcon name="support" className={iconCls(supportActive)} />
        <span className="flex-1 truncate">Support</span>
        {unread > 0 && (
          <span className={`px-1.5 py-0.5 rounded-full text-[10px] font-semibold tabular-nums ${
            supportActive
              ? 'bg-white dark:bg-black text-neutral-900 dark:text-white'
              : 'bg-neutral-900 dark:bg-white text-white dark:text-black'
          }`}>
            {unread}
          </span>
        )}
      </Link>
    </>
  )
}

/** Isolates `useVisualViewportTop()` state so iOS keyboard/viewport panning
 *  only updates the `<header>` transform without re-rendering all of `Layout`. */
function StickyAppHeader({ children }: { children: ReactNode }) {
  const vvTop = useVisualViewportTop()
  return (
    <header
      data-app-header
      className="print:hidden bg-white/95 dark:bg-black/95 backdrop-blur-sm border-b border-neutral-200 dark:border-neutral-800 sticky top-0 z-50 pt-[env(safe-area-inset-top)]"
      style={vvTop > 0 ? { transform: `translate3d(0, ${vvTop}px, 0)` } : undefined}
    >
      {children}
    </header>
  )
}

export function Layout({ children }: LayoutProps) {
  const location = useLocation()
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false)
  const [searchOpen, setSearchOpen] = useState(false)
  const { logout } = useAuth()
  const { theme, toggleTheme } = useTheme()
  // Flagged pages (Books, Location, Wallets, Jobs) only for people
  // the flag is on for — the server refuses their API to everyone else.
  const { data: features } = useFeatures()
  const visibleDesk = deskItems.filter(i => !('flag' in i) || !i.flag || features?.[i.flag])
  const glp1On = useGlp1Enabled() === true
  const gratitudeOn = useGratitudeEnabled() === true
  // HUD-435: Habits is in the menu unless turned off (present while loading).
  const habitsOn = useHabitsEnabled() !== false
  const baseDaily = habitsOn ? dailyItems : dailyItems.filter(i => i.path !== HABITS_PATH)
  const glp1Daily = glp1On ? [...baseDaily, glp1Item] : baseDaily
  const visibleDaily = gratitudeOn ? [...glp1Daily, gratitudeItem] : glp1Daily

  const mobileTileCls = (active: boolean) =>
    `flex items-center gap-2.5 px-3 py-2.5 min-h-[44px] rounded-xl text-[13px] font-medium transition-colors ${
      active
        ? 'nav-active bg-neutral-900 dark:bg-white text-white dark:text-black border border-neutral-900 dark:border-white'
        : 'bg-neutral-50/70 dark:bg-neutral-950/70 border border-neutral-200/80 dark:border-neutral-800 text-neutral-700 dark:text-neutral-300 hover:border-neutral-400 dark:hover:border-neutral-600'
    }`

  const mobileIconCls = (active: boolean) =>
    `w-4 h-4 shrink-0 ${active ? 'opacity-100' : 'text-neutral-400 dark:text-neutral-500'}`

  return (
    <FeedbackProvider>
    <div className="print-ground min-h-screen flex flex-col bg-neutral-50 dark:bg-neutral-950 transition-colors">
      {/* Header — stays pinned to the visual viewport top when the iOS
          virtual keyboard pans the page, with an opaque safe-area shield so
          scrolled content never collides with the status bar (HUD-506). */}
      <StickyAppHeader>
        <div
          aria-hidden="true"
          data-safe-area-top-shield
          className="pointer-events-none absolute inset-x-0 top-0 h-[env(safe-area-inset-top,0px)] bg-white dark:bg-black"
        />
        <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
          <div className="flex justify-between items-center h-14 sm:h-16">
            {/* Logo + left-anchored primary desktop nav (anchored left so async
                right-side pills like ImportActivityTray never shift nav links). */}
            <div className="flex items-center gap-6">
              <Link to="/" className="flex items-center shrink-0">
                <AutomeWordmark />
              </Link>

              {/* Desktop Navigation */}
              <nav className="hidden md:flex items-center gap-1">
                {/* Dashboard link */}
                <Link
                  to="/"
                  className={`px-3 py-1.5 rounded-full text-[13px] font-medium transition-colors ${
                    isPathActive(location.pathname, "/")
                      ? 'nav-active bg-neutral-900 dark:bg-white text-white dark:text-black'
                      : 'text-neutral-600 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white hover:bg-neutral-100/80 dark:hover:bg-neutral-900'
                  }`}
                >
                  Dashboard
                </Link>
                <NavDropdown label="Daily" items={visibleDaily} />
                <NavDropdown label="Body" items={bodyItems} />
                {visibleDesk.length > 0 && (
                  <NavDropdown label="Desk" items={visibleDesk} />
                )}
                {navItems.slice(1).map((item) => {
                  const isActive = isPathActive(location.pathname, item.path)
                  return (
                    <Link
                      key={item.path}
                      to={item.path}
                      className={`px-3 py-1.5 rounded-full text-[13px] font-medium transition-colors ${
                        isActive
                          ? 'nav-active bg-neutral-900 dark:bg-white text-white dark:text-black'
                          : 'text-neutral-600 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white hover:bg-neutral-100/80 dark:hover:bg-neutral-900'
                      }`}
                    >
                      {item.label}
                    </Link>
                  )
                })}
              </nav>
            </div>

            {/* Right-anchored desktop utilities: flex-1 justify-end keeps the
                wrapper's bounding box fixed so async ImportActivityTray mounts
                in open space with 0px shift on Search/UserMenu or the wrapper. */}
            <div className="hidden md:flex flex-1 items-center justify-end gap-1.5">
              <ImportActivityTray mode="desktop" />
              <button
                type="button"
                onClick={() => setSearchOpen(true)}
                aria-label="Search"
                title="Search (⌘K or /)"
                data-desktop-search-btn
                className={`inline-flex items-center gap-2 px-3 py-1.5 rounded-full border text-[12px] transition-colors ${
                  isPathActive(location.pathname, '/search')
                    ? 'nav-active bg-neutral-900 dark:bg-white text-white dark:text-black border-neutral-900 dark:border-white font-medium'
                    : 'border-neutral-200 dark:border-neutral-800 text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white hover:border-neutral-400 dark:hover:border-neutral-600'
                }`}
              >
                <svg className="w-3.5 h-3.5 shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.75} d="M21 21l-6-6m2-5a7 7 0 11-14 0 7 7 0 0114 0z" />
                </svg>
                <span>Search</span>
                <kbd
                  className={`hidden lg:inline text-[10px] leading-none tracking-[0.06em] px-1.5 py-0.5 rounded border ${
                    isPathActive(location.pathname, '/search')
                      ? 'border-white/30 dark:border-black/20 text-white/80 dark:text-black/70'
                      : 'border-neutral-200 dark:border-neutral-800 text-neutral-400 dark:text-neutral-500'
                  }`}
                >
                  ⌘K
                </kbd>
              </button>
              <div className="ml-1 pl-2 border-l border-neutral-200 dark:border-neutral-800">
                <UserMenu />
              </div>
            </div>

            {/* Mobile header actions: imports pill + search button + menu button */}
            {/* Mobile controls: search always; top-right hamburger on mobile web only
                (native iOS / TestFlight uses the bottom bar's Menu button instead). */}
            <div className="flex items-center gap-1 md:hidden">
              <ImportActivityTray mode="mobile" />
              <button
                type="button"
                onClick={() => { setMobileMenuOpen(false); setSearchOpen(true) }}
                aria-label="Search"
                data-mobile-search-btn
                className="w-11 h-11 flex items-center justify-center rounded-full text-neutral-600 dark:text-neutral-300 hover:bg-neutral-100 dark:hover:bg-neutral-900"
              >
                <svg className="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.75} d="M21 21l-6-6m2-5a7 7 0 11-14 0 7 7 0 0114 0z" />
                </svg>
              </button>
              {!IS_NATIVE && (
                <button
                  type="button"
                  onClick={() => setMobileMenuOpen(!mobileMenuOpen)}
                  aria-label={mobileMenuOpen ? 'Close menu' : 'Open menu'}
                  data-mobile-menu-btn
                  className="w-11 h-11 flex items-center justify-center rounded-full text-neutral-600 dark:text-neutral-300 hover:bg-neutral-100 dark:hover:bg-neutral-900"
                >
                  {mobileMenuOpen ? (
                    <svg className="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.75} d="M6 18L18 6M6 6l12 12" />
                    </svg>
                  ) : (
                    <svg className="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.75} d="M4 7h16M4 12h16M4 17h16" />
                    </svg>
                  )}
                </button>
              )}
            </div>
          </div>
        </div>

        {/* Mobile Navigation */}
        {mobileMenuOpen && (
          <nav className={`md:hidden border-t border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black overflow-y-auto overscroll-contain ${
            IS_NATIVE
              ? 'max-h-[calc(100dvh-7rem-env(safe-area-inset-top)-env(safe-area-inset-bottom))] sm:max-h-[calc(100dvh-7.5rem-env(safe-area-inset-top)-env(safe-area-inset-bottom))] pb-3'
              : 'max-h-[calc(100dvh-3.5rem-env(safe-area-inset-top))] pb-[env(safe-area-inset-bottom)]'
          }`}>
            <div className="px-4 py-3 space-y-3">
              {/* Dashboard */}
              <Link
                to="/"
                onClick={() => setMobileMenuOpen(false)}
                className={mobileTileCls(isPathActive(location.pathname, "/"))}
              >
                <NavIcon name="dashboard" className={mobileIconCls(isPathActive(location.pathname, "/"))} />
                <span>Dashboard</span>
              </Link>

              {/* Daily Section */}
              <div>
                <div className="px-1 pb-1.5 text-[10px] font-semibold text-neutral-400 dark:text-neutral-500 uppercase tracking-[0.16em]">
                  Daily
                </div>
                <div className="grid grid-cols-2 gap-1.5">
                  {visibleDaily.map((item) => {
                    const active = isPathActive(location.pathname, item.path)
                    return (
                      <Link key={item.path} to={item.path} onClick={() => setMobileMenuOpen(false)} className={mobileTileCls(active)}>
                        <NavIcon name={item.icon} className={mobileIconCls(active)} />
                        <span className="truncate">{item.label}</span>
                      </Link>
                    )
                  })}
                </div>
              </div>

              {/* Body Section */}
              <div>
                <div className="px-1 pb-1.5 text-[10px] font-semibold text-neutral-400 dark:text-neutral-500 uppercase tracking-[0.16em]">
                  Body
                </div>
                <div className="grid grid-cols-2 gap-1.5">
                  {bodyItems.map((item) => {
                    const active = isPathActive(location.pathname, item.path)
                    return (
                      <Link key={item.path} to={item.path} onClick={() => setMobileMenuOpen(false)} className={mobileTileCls(active)}>
                        <NavIcon name={item.icon} className={mobileIconCls(active)} />
                        <span className="truncate">{item.label}</span>
                      </Link>
                    )
                  })}
                </div>
              </div>

              {/* Desk Section (operator/mike_only only) */}
              {visibleDesk.length > 0 && (
                <div>
                  <div className="px-1 pb-1.5 text-[10px] font-semibold text-neutral-400 dark:text-neutral-500 uppercase tracking-[0.16em]">
                    Desk
                  </div>
                  <div className="grid grid-cols-2 gap-1.5">
                    {visibleDesk.map((item) => {
                      const active = isPathActive(location.pathname, item.path)
                      return (
                        <Link key={item.path} to={item.path} onClick={() => setMobileMenuOpen(false)} className={mobileTileCls(active)}>
                          <NavIcon name={item.icon} className={mobileIconCls(active)} />
                          <span className="truncate">{item.label}</span>
                        </Link>
                      )
                    })}
                  </div>
                </div>
              )}

              {/* Other */}
              {navItems.length > 1 && (
                <div className="pt-2 border-t border-neutral-200 dark:border-neutral-800 grid grid-cols-2 gap-1.5">
                  {navItems.slice(1).map((item) => {
                    const active = isPathActive(location.pathname, item.path)
                    return (
                      <Link key={item.path} to={item.path} onClick={() => setMobileMenuOpen(false)} className={mobileTileCls(active)}>
                        <NavIcon name={item.icon} className={mobileIconCls(active)} />
                        <span className="truncate">{item.label}</span>
                      </Link>
                    )
                  })}
                </div>
              )}

              {/* Account actions, under a rule: the things you reach for
                  occasionally, kept out of the way of the pages you don't. */}
              <div className="pt-3 border-t border-neutral-200 dark:border-neutral-800">
                <div className="px-1 pb-1.5 text-[10px] font-semibold text-neutral-400 dark:text-neutral-500 uppercase tracking-[0.16em]">
                  Account
                </div>
                <div className="grid grid-cols-2 gap-1.5">
                  <Link
                    to="/settings"
                    onClick={() => setMobileMenuOpen(false)}
                    className={mobileTileCls(isPathActive(location.pathname, '/settings'))}
                  >
                    <NavIcon name="settings" className={mobileIconCls(isPathActive(location.pathname, '/settings'))} />
                    <span>Settings</span>
                  </Link>
                  <Link
                    to="/upload?from=nav"
                    onClick={() => setMobileMenuOpen(false)}
                    className={mobileTileCls(isPathActive(location.pathname, '/upload'))}
                  >
                    <NavIcon name="upload" className={mobileIconCls(isPathActive(location.pathname, '/upload'))} />
                    <span>Add data</span>
                  </Link>
                  <MobileHelpItems
                    pathname={location.pathname}
                    tileCls={mobileTileCls}
                    iconCls={mobileIconCls}
                    onDone={() => setMobileMenuOpen(false)}
                  />
                  <button
                    type="button"
                    onClick={toggleTheme}
                    className={mobileTileCls(false)}
                  >
                    <NavIcon name={theme === 'dark' ? 'sun' : 'moon'} className={mobileIconCls(false)} />
                    <span className="truncate">{theme === 'dark' ? 'Light Mode' : 'Dark Mode'}</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => { setMobileMenuOpen(false); logout() }}
                    className={mobileTileCls(false)}
                  >
                    <NavIcon name="sign-out" className={mobileIconCls(false)} />
                    <span className="truncate">Sign out</span>
                  </button>
                </div>
              </div>
            </div>
          </nav>
        )}
      </StickyAppHeader>

      {/* Global universal search modal (Cmd+K on desktop, header icon on mobile) */}
      <GlobalSearch isOpen={searchOpen} setIsOpen={setSearchOpen} />

      {/* Main content — min-h-[100dvh] keeps the footer below the initial
          viewport so staggered module loading never blasts the footer out of
          view (eliminates -751px footer CLS across every page). */}
      <main className="flex-1 min-h-[100dvh]">
        <div className="max-w-7xl mx-auto px-2 sm:px-6 lg:px-8 py-3 sm:py-8 print:p-0 print:max-w-none">
          <PageErrorBoundary resetKey={location.pathname}>
            {/* Pages are lazy chunks (AppRoutes): the header stays while one
                loads, rather than the whole app blanking to a spinner. */}
            <Suspense fallback={<div className="min-h-[85dvh] py-16 flex justify-center"><LoadingSpinner size="lg" /></div>}>
              {children}
            </Suspense>
          </PageErrorBoundary>
        </div>
      </main>

      {/* Footer — extra bottom clearance on native iOS for the fixed bottom bar */}
      <footer className={`print:hidden bg-white dark:bg-black border-t border-neutral-200 dark:border-neutral-800 ${IS_NATIVE ? 'pb-[calc(3.5rem+env(safe-area-inset-bottom))] md:pb-0' : ''}`}>
        <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-4">
          <div className="flex flex-row items-center justify-center sm:justify-between gap-2">
            <p className="text-xs uppercase tracking-[0.18em] text-neutral-500 dark:text-neutral-400">
              Autome
            </p>
            <span className="sm:hidden text-xs text-neutral-400 dark:text-neutral-600" aria-hidden="true">·</span>
            <div className="flex items-center gap-4 text-sm">
              <Link to="/privacy" className="text-xs uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 hover:opacity-60">
                Privacy
              </Link>
              <Link to="/terms" className="text-xs uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 hover:opacity-60">
                Terms
              </Link>
            </div>
          </div>
        </div>
      </footer>

      {IS_NATIVE && (
        <MobileBottomBar
          pathname={location.pathname}
          menuOpen={mobileMenuOpen}
          onToggleMenu={() => setMobileMenuOpen((v) => !v)}
          onNavigate={() => setMobileMenuOpen(false)}
        />
      )}
      <ImportOverlayHost />
    </div>
    </FeedbackProvider>
  )
}
