import { useState } from 'react'
import { useRenphoConnect, type RenphoSyncResult } from '../../hooks/useRenpho'
import { ACTION_PILL_CLS, FIELD_CLS, SECONDARY_PILL_CLS } from '../common/controls'
import { ModalDialog } from '../common/ModalDialog'

/**
 * Shared modal for connecting or re-authenticating a RENPHO Health account.
 * Used from Settings → Devices, Add Data → Connections, and the Body Comp empty state.
 */
export function RenphoConnectModal({
  onClose,
  onSuccess,
  title = 'Connect RENPHO',
}: {
  onClose: () => void
  onSuccess?: (result: RenphoSyncResult) => void
  title?: string
}) {
  const connect = useRenphoConnect()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [formError, setFormError] = useState<string | null>(null)

  const handleClose = () => {
    if (connect.isPending) return
    setPassword('')
    connect.reset()
    onClose()
  }

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    setFormError(null)
    if (!email.trim() || !password) {
      setFormError('Enter your RENPHO Health email and password.')
      return
    }
    try {
      const result = await connect.mutateAsync({ email: email.trim(), password })
      onSuccess?.(result)
      onClose()
    } catch (err) {
      setFormError(err instanceof Error ? err.message : 'Could not connect to RENPHO.')
    } finally {
      setPassword('')
      connect.reset()
    }
  }

  return (
    <ModalDialog
      mobileSheet
      onClose={handleClose}
      ariaLabel={title}
      className="w-full sm:w-[calc(100%-2rem)] max-w-md"
    >
      <div className="bg-white dark:bg-black rounded-t-2xl sm:rounded-2xl border border-neutral-200 dark:border-neutral-800 w-full overflow-hidden">
        <div className="p-4 border-b border-neutral-200 dark:border-neutral-800 flex items-center justify-between gap-3">
          <div>
            <h2 className="font-body text-base font-semibold text-neutral-900 dark:text-white">
              {title}
            </h2>
            <p className="text-xs text-neutral-500 dark:text-neutral-400 mt-0.5">
              Syncs weight and body composition from your RENPHO Health profile.
            </p>
          </div>
          <button
            type="button"
            onClick={handleClose}
            disabled={connect.isPending}
            aria-label="Close"
            className="min-h-[44px] min-w-[44px] sm:min-h-0 sm:min-w-0 inline-flex items-center justify-center text-neutral-400 hover:text-neutral-700 dark:hover:text-neutral-200 text-2xl leading-none disabled:opacity-50"
          >
            &times;
          </button>
        </div>

        <form onSubmit={submit} className="p-4 space-y-4">
          <div className="space-y-3">
            <div>
              <label
                htmlFor="renpho-email"
                className="block text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 mb-1"
              >
                RENPHO email
              </label>
              <input
                id="renpho-email"
                type="email"
                required
                autoComplete="username"
                autoCapitalize="none"
                spellCheck={false}
                maxLength={320}
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="RENPHO email"
                disabled={connect.isPending}
                className={`${FIELD_CLS} w-full text-base sm:text-sm`}
              />
            </div>
            <div>
              <label
                htmlFor="renpho-password"
                className="block text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 mb-1"
              >
                RENPHO password
              </label>
              <input
                id="renpho-password"
                type="password"
                required
                autoComplete="current-password"
                maxLength={1024}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="RENPHO password"
                disabled={connect.isPending}
                className={`${FIELD_CLS} w-full text-base sm:text-sm`}
              />
            </div>
            <p className="text-[11px] leading-relaxed text-neutral-500 dark:text-neutral-400">
              Uses an unofficial RENPHO Health connection. Autome sends your password to RENPHO once
              and stores an encrypted session token. Signing in may sign you out of the RENPHO app.
            </p>
          </div>

          {formError && (
            <p className="text-xs text-red-600 dark:text-red-400 leading-relaxed">{formError}</p>
          )}

          <div className="flex items-center justify-end gap-2 pt-2 border-t border-neutral-100 dark:border-neutral-800">
            <button
              type="button"
              onClick={handleClose}
              disabled={connect.isPending}
              className={`${SECONDARY_PILL_CLS} flex-1 sm:flex-none min-h-[44px] sm:min-h-0`}
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={connect.isPending}
              className={`${ACTION_PILL_CLS} flex-1 sm:flex-none min-h-[44px] sm:min-h-0 disabled:opacity-50`}
            >
              {connect.isPending ? 'Connecting…' : 'Connect and sync'}
            </button>
          </div>
        </form>
      </div>
    </ModalDialog>
  )
}
