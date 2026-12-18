/**
 * Keeps the on-screen keyboard up while focus moves to a field that doesn't
 * exist yet.
 *
 * iOS (Safari and the app's WKWebView) shows the keyboard for a programmatic
 * focus() only inside a user gesture, or when the keyboard is already up and
 * focus moves from one field to another. The outliner's Enter creates the new
 * line on the server first and focuses it when the reply arrives, well
 * outside the keypress, so the new line got the caret without the keyboard
 * and the person had to tap it to carry on typing (HUD-113).
 *
 * holdKeyboard(), called synchronously in the keypress, moves focus to an
 * invisible field so the keyboard stays up. When the new line mounts, its
 * focus() is a field-to-field move, which iOS allows. Anything typed in the
 * meantime lands in the holder and takeHeldText() hands it to the new line.
 * Once the work behind the hold has finished, a hold nobody claims within
 * HOLD_MS is dropped, text and all, so the keyboard can't stay up typing
 * into nothing.
 */

const HOLD_MS = 8000

let holder: HTMLTextAreaElement | null = null
let owner: symbol | null = null
let expiry: ReturnType<typeof setTimeout> | null = null

function ensureHolder(): HTMLTextAreaElement {
  if (holder && holder.isConnected) return holder
  const el = document.createElement('textarea')
  el.setAttribute('aria-hidden', 'true')
  el.tabIndex = -1
  el.autocomplete = 'off'
  // 16px so iOS doesn't zoom the page into it; transparent and inert so it
  // never shows or takes a tap.
  Object.assign(el.style, {
    position: 'fixed',
    left: '0px',
    top: '0px',
    width: '1px',
    height: '1px',
    opacity: '0',
    fontSize: '16px',
    padding: '0',
    border: '0',
    pointerEvents: 'none',
    resize: 'none',
  })
  document.body.appendChild(el)
  holder = el
  return el
}

/** Is a hold live and the holder still focused? */
function holding(): boolean {
  return owner !== null && holder !== null && document.activeElement === holder
}

/** Focus the holder, placed over `near` so the page doesn't scroll to it.
 *  `carry` is text already typed that the next field should get. Returns
 *  the hold's token, for expireHold() and releaseKeyboard(). */
export function holdKeyboard(near?: Element | null, carry = ''): symbol {
  const el = ensureHolder()
  const rect = near?.getBoundingClientRect()
  el.style.top = `${Math.max(0, rect?.top ?? 0)}px`
  el.style.left = `${Math.max(0, rect?.left ?? 0)}px`
  // A second hold before the first was claimed keeps what was typed so far.
  if (!holding()) el.value = ''
  el.value += carry
  const token = Symbol('keyboard-hold')
  owner = token
  if (expiry) { clearTimeout(expiry); expiry = null }
  el.focus({ preventScroll: true })
  return token
}

/** Start the clock on hold `token`: called once the work it covers has
 *  settled, so a slow save never costs what was typed while it ran. */
export function expireHold(token: symbol) {
  if (token !== owner) return
  if (expiry) clearTimeout(expiry)
  expiry = setTimeout(() => releaseKeyboard(token), HOLD_MS)
}

/** Text typed into the holder during the hold, line breaks included, or ''
 *  if there is no live hold. Ends the hold: call it just before focusing the
 *  field that takes over. */
export function takeHeldText(): string {
  if (!holding() || !holder) return ''
  const text = holder.value.replace(/\r/g, '')
  holder.value = ''
  owner = null
  if (expiry) { clearTimeout(expiry); expiry = null }
  return text
}

/** End the hold `token` (or any hold, without one): clear what was typed
 *  and let the keyboard go if the holder still has focus. */
export function releaseKeyboard(token?: symbol) {
  if (token && token !== owner) return
  owner = null
  if (expiry) { clearTimeout(expiry); expiry = null }
  if (!holder) return
  holder.value = ''
  if (document.activeElement === holder) holder.blur()
}
