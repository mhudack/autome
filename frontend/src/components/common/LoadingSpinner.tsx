import { AUTOME_MARK_PATHS } from './AutomeMark'

interface LoadingSpinnerProps {
  size?: 'sm' | 'md' | 'lg'
  className?: string
}

/**
 * The loading state is the mark: a dash of ink travelling simultaneously across
 * all three Direction 4A biometric contours in clockwise lockstep.
 *
 * Same 24-unit paths as the header, favicon, and iOS icon (THEME.md "Mark",
 * docs/brand-kit/). `pathLength={100}` normalizes each arc to 100 units so the
 * three traces sweep together in unison over a faint neutral track — calm,
 * synchronized, and monochrome. Respects `prefers-reduced-motion` via
 * `.autome-spinner-dash` in index.css.
 */
export function LoadingSpinner({ size = 'md', className = '' }: LoadingSpinnerProps) {
  const sizeClasses = {
    sm: 'w-6 h-6',
    md: 'w-10 h-10',
    lg: 'w-14 h-14',
  }

  return (
    <div className={`flex justify-center items-center ${className}`} role="status" aria-label="Loading">
      <svg
        className={`${sizeClasses[size]} text-neutral-900 dark:text-neutral-50`}
        viewBox="0 0 24 24"
        fill="none"
        strokeWidth={1.3}
        strokeLinecap="round"
        strokeLinejoin="round"
        aria-hidden="true"
      >
        {/* Faint monochrome full track so the 4A mark stays readable under the dash. */}
        {AUTOME_MARK_PATHS.map((d) => (
          <path key={`track-${d}`} d={d} className="stroke-neutral-200 dark:stroke-neutral-800" />
        ))}
        {/* Synchronized travelling ink dash across all three contours. */}
        {AUTOME_MARK_PATHS.map((d) => (
          <path
            key={`dash-${d}`}
            d={d}
            className="autome-spinner-dash"
            stroke="currentColor"
            pathLength={100}
            strokeDasharray="28 72"
            style={{ animation: 'autome-contour-trace 1.6s linear infinite' }}
          />
        ))}
      </svg>
    </div>
  )
}
