import { createContext, useCallback, useContext, useEffect, useMemo, useState, ReactNode } from 'react'

type Theme = 'light' | 'dark'
/** What the reader asked for. `system` means "whatever the OS is doing", and
 *  is the default — not a third state they have to find and pick. */
type Preference = Theme | 'system'

interface ThemeContextType {
  theme: Theme
  preference: Preference
  toggleTheme: () => void
  /** Hand control back to the OS. */
  followSystem: () => void
}

const ThemeContext = createContext<ThemeContextType | undefined>(undefined)

/** Deliberately not the old `theme` key.
 *
 *  The previous version read the system preference once, then wrote the
 *  result to localStorage on every effect run — including the first. So the
 *  system was consulted exactly once, on first visit, and the answer was
 *  immediately frozen as though it had been chosen. A machine that went dark
 *  at sunset, or a first visit that happened to be in daylight, pinned the app
 *  to that forever.
 *
 *  Every existing value under `theme` is indistinguishable from that
 *  accident, so it is not migrated. A new key starts everyone back on the
 *  system, and an explicit toggle pins it — which is the only thing that ever
 *  should have.
 */
const KEY = 'theme-preference'
const DARK_QUERY = '(prefers-color-scheme: dark)'

function readPreference(): Preference {
  try {
    const stored = localStorage.getItem(KEY)
    if (stored === 'light' || stored === 'dark' || stored === 'system') return stored
  } catch {
    // Private browsing, or storage disabled. Following the OS is a fine
    // answer and needs no storage at all.
  }
  return 'system'
}

function systemTheme(): Theme {
  return typeof window !== 'undefined' && window.matchMedia(DARK_QUERY).matches
    ? 'dark'
    : 'light'
}

/** Put the theme on the document before React renders anything.
 *
 *  Tailwind's dark mode is class-based, so until `.dark` is on the root the
 *  page is styled light. Applying it from a React effect means the first
 *  paint on a dark machine is white — a flash on every load, worst on the
 *  dashboard because it is the landing page and the heaviest.
 *
 *  The usual fix is an inline script in index.html; this app's CSP is
 *  `script-src 'self'` and would refuse it. It does not need one: main.tsx is
 *  a bundled module served from /assets, and calling this at the top of it
 *  runs before the first React paint.
 */
export function applyStoredTheme(): void {
  const preference = readPreference()
  const theme = preference === 'system' ? systemTheme() : preference
  document.documentElement.classList.toggle('dark', theme === 'dark')
  document.documentElement.style.colorScheme = theme
}

export function ThemeProvider({ children }: { children: ReactNode }) {
  const [preference, setPreference] = useState<Preference>(readPreference)
  const [system, setSystem] = useState<Theme>(systemTheme)

  // Follow the OS while it is still the OS's decision. Reading the query once
  // at startup is what made this "detect dark mode" only in the sense that a
  // stopped clock detects the time.
  useEffect(() => {
    const mq = window.matchMedia(DARK_QUERY)
    const onChange = (e: MediaQueryListEvent) => setSystem(e.matches ? 'dark' : 'light')
    mq.addEventListener('change', onChange)
    // Catch a change that landed between the first render and this effect.
    setSystem(mq.matches ? 'dark' : 'light')
    return () => mq.removeEventListener('change', onChange)
  }, [])

  const theme: Theme = preference === 'system' ? system : preference

  // Paint. Nothing is written to storage here — that was the other half of the
  // bug, and an effect that persists on every run cannot tell a choice from a
  // default.
  useEffect(() => {
    document.documentElement.classList.toggle('dark', theme === 'dark')
    // The browser's own chrome — form controls, scrollbars — follows this.
    document.documentElement.style.colorScheme = theme
  }, [theme])

  const remember = useCallback((next: Preference) => {
    setPreference(next)
    try {
      if (next === 'system') localStorage.removeItem(KEY)
      else localStorage.setItem(KEY, next)
    } catch {
      // Unstorable is survivable: the choice holds for this session.
    }
  }, [])

  const toggleTheme = useCallback(
    () => remember(theme === 'dark' ? 'light' : 'dark'),
    [remember, theme],
  )
  const followSystem = useCallback(() => remember('system'), [remember])

  const value = useMemo<ThemeContextType>(
    () => ({ theme, preference, toggleTheme, followSystem }),
    [theme, preference, toggleTheme, followSystem],
  )

  return (
    <ThemeContext.Provider value={value}>
      {children}
    </ThemeContext.Provider>
  )
}

export function useTheme() {
  const context = useContext(ThemeContext)
  if (!context) {
    throw new Error('useTheme must be used within a ThemeProvider')
  }
  return context
}
