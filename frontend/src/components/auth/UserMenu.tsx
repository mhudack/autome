import { useState, useRef, useEffect } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { useAuth } from '../../contexts/AuthContext'
import { useTheme } from '../../contexts/ThemeContext'
import { useOpenFeedback } from '../support/FeedbackProvider'
import { useSupportUnread } from '../../hooks/useSupport'
import { NavIcon } from '../layout/NavIcons'

export function UserMenu() {
  const { user, logout } = useAuth()
  const { theme, toggleTheme } = useTheme()
  const location = useLocation()
  const [isOpen, setIsOpen] = useState(false)
  const openFeedback = useOpenFeedback()
  const unread = useSupportUnread(isOpen).data?.count ?? 0
  const menuRef = useRef<HTMLDivElement>(null)

  // Close menu on route change
  useEffect(() => {
    setIsOpen(false)
  }, [location.pathname])

  // Close menu on outside click or Escape
  useEffect(() => {
    if (!isOpen) return
    function handleClickOutside(event: MouseEvent) {
      if (menuRef.current && !menuRef.current.contains(event.target as Node)) {
        setIsOpen(false)
      }
    }
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === 'Escape') setIsOpen(false)
    }

    document.addEventListener('mousedown', handleClickOutside)
    document.addEventListener('keydown', handleKeyDown)
    return () => {
      document.removeEventListener('mousedown', handleClickOutside)
      document.removeEventListener('keydown', handleKeyDown)
    }
  }, [isOpen])

  if (!user) return null

  const isRoute = (p: string) => location.pathname === p || location.pathname.startsWith(p + '/')
  const rowCls = (active = false) =>
    `flex items-center gap-2.5 w-full text-left px-2.5 py-2 rounded-xl text-[13px] transition-colors ${
      active
        ? 'bg-neutral-900 dark:bg-white text-white dark:text-black font-medium'
        : 'text-neutral-700 dark:text-neutral-300 hover:bg-neutral-100 dark:hover:bg-neutral-900 hover:text-neutral-900 dark:hover:text-white'
    }`
  const iconCls = (active = false) =>
    `w-4 h-4 shrink-0 ${active ? 'opacity-100' : 'text-neutral-400 dark:text-neutral-500'}`

  return (
    <div className="relative" ref={menuRef}>
      <button
        type="button"
        onClick={() => setIsOpen(!isOpen)}
        aria-expanded={isOpen}
        aria-haspopup="menu"
        className={`flex items-center gap-2 pl-1 pr-2 py-1 rounded-full transition-colors ${
          isOpen
            ? 'bg-neutral-100 dark:bg-neutral-900'
            : 'hover:bg-neutral-100/80 dark:hover:bg-neutral-900'
        }`}
      >
        {user.picture ? (
          <img
            src={user.picture}
            alt={user.name}
            className="w-7 h-7 rounded-full border border-neutral-200 dark:border-neutral-800 object-cover"
          />
        ) : (
          <div className="w-7 h-7 rounded-full bg-neutral-900 dark:bg-white flex items-center justify-center text-white dark:text-black text-xs font-semibold">
            {user.name.charAt(0).toUpperCase()}
          </div>
        )}
        <span className="hidden sm:block text-[13px] font-medium text-neutral-700 dark:text-neutral-200">
          {user.name}
        </span>
        <svg
          className={`w-3.5 h-3.5 text-neutral-400 transition-transform duration-150 ${isOpen ? 'rotate-180 text-neutral-900 dark:text-white' : ''}`}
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
          className="absolute right-0 mt-2 w-60 rounded-2xl bg-white dark:bg-black border border-neutral-200 dark:border-neutral-800 p-1.5 z-50"
        >
          <div className="px-2.5 py-2 mb-1 border-b border-neutral-100 dark:border-neutral-800">
            <p className="text-[13px] font-medium text-neutral-900 dark:text-white truncate">{user.name}</p>
            <p className="text-[11px] text-neutral-500 dark:text-neutral-400 truncate">{user.email}</p>
          </div>

          <div className="space-y-0.5">
            <Link
              to="/upload?from=nav"
              role="menuitem"
              onClick={() => setIsOpen(false)}
              className={rowCls(isRoute('/upload'))}
            >
              <NavIcon name="upload" className={iconCls(isRoute('/upload'))} />
              <span>Add data</span>
            </Link>
            <Link
              to="/settings"
              role="menuitem"
              onClick={() => setIsOpen(false)}
              className={rowCls(isRoute('/settings'))}
            >
              <NavIcon name="settings" className={iconCls(isRoute('/settings'))} />
              <span>Settings</span>
            </Link>
          </div>

          {/* Help (HUD-68) */}
          <div className="border-t border-neutral-100 dark:border-neutral-800 mt-1.5 pt-1.5 space-y-0.5">
            <div className="px-2.5 pt-0.5 pb-1 text-[10px] font-semibold uppercase tracking-[0.16em] text-neutral-400 dark:text-neutral-500">
              Help
            </div>
            <button
              type="button"
              role="menuitem"
              onClick={() => { setIsOpen(false); openFeedback({ entry: 'menu' }) }}
              className={rowCls(false)}
            >
              <NavIcon name="feedback" className={iconCls(false)} />
              <span>Send feedback</span>
            </button>
            <Link
              to="/support"
              role="menuitem"
              onClick={() => setIsOpen(false)}
              className={rowCls(isRoute('/support'))}
            >
              <NavIcon name="support" className={iconCls(isRoute('/support'))} />
              <span className="flex-1">Support requests</span>
              {unread > 0 && (
                <span className={`px-1.5 py-0.5 rounded-full text-[10px] font-semibold tabular-nums ${
                  isRoute('/support')
                    ? 'bg-white dark:bg-black text-neutral-900 dark:text-white'
                    : 'bg-neutral-900 dark:bg-white text-white dark:text-black'
                }`}>
                  {unread}
                </span>
              )}
            </Link>
          </div>

          <div className="border-t border-neutral-100 dark:border-neutral-800 mt-1.5 pt-1.5 space-y-0.5">
            <button
              type="button"
              role="menuitem"
              onClick={toggleTheme}
              className={rowCls(false)}
            >
              <NavIcon
                name={theme === 'light' ? 'moon' : 'sun'}
                className={iconCls(false)}
              />
              <span>{theme === 'light' ? 'Dark Mode' : 'Light Mode'}</span>
            </button>
            <button
              type="button"
              role="menuitem"
              onClick={() => {
                setIsOpen(false)
                logout()
              }}
              className={rowCls(false)}
            >
              <NavIcon name="sign-out" className={iconCls(false)} />
              <span>Sign out</span>
            </button>
          </div>
        </div>
      )}
    </div>
  )
}
