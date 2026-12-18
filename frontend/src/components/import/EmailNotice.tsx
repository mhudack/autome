import { useAuth } from '../../contexts/AuthContext'

/** Set the expectation while a DNA upload is processed (HUD-302): the server
 *  emails the account address when the whole analysis ends. */
export function EmailNotice({ className = '' }: { className?: string }) {
  const { user } = useAuth()
  if (!user?.email) return null
  return (
    <span className={`block break-words ${className}`}>
      This can take a while. We'll email you at {user.email} when it's ready.
    </span>
  )
}
