/** The one on/off switch.
 *
 * Ink, not colour. THEME.md's rule is that colour survives only where it
 * means something, and "this setting is on" is not a meaning that needs a
 * hue — selection everywhere else in the app is an ink inversion. The first
 * switch in Settings was `bg-blue-600`, which is the Material default rather
 * than a decision, and there was no shared component so the next one was
 * going to be a third thing again.
 *
 * Off is a hairline outline with a muted knob — no grey trough, same as the
 * segmented pills.
 */
export function Switch({
  checked,
  onChange,
  disabled = false,
  label,
}: {
  checked: boolean
  onChange: (next: boolean) => void
  disabled?: boolean
  label?: string
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className={`relative inline-flex h-6 w-11 shrink-0 items-center rounded-full border transition-colors
        disabled:opacity-40
        ${checked
          ? 'bg-neutral-900 dark:bg-white border-neutral-900 dark:border-white'
          : 'bg-transparent border-neutral-300 dark:border-neutral-700'}`}
    >
      <span
        className={`inline-block h-4 w-4 rounded-full transition-transform
          ${checked
            ? 'translate-x-[22px] bg-white dark:bg-black'
            : 'translate-x-[3px] bg-neutral-400 dark:bg-neutral-600'}`}
      />
    </button>
  )
}
