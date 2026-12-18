import { useEffect, useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { startWebLogin, useAuth } from '../contexts/AuthContext'
import { ACTION_PILL_CLS, FIELD_CLS, togglePillCls } from '../components/common/controls'
import { AutomeWordmark } from '../components/common/AutomeMark'
import { identify, track } from '../lib/analytics'
import { captureFirstTouch, forgetInviteCode, pendingInviteCode, readChannel, readLastChannel, takeWaitlistEntry, visitInviteCode } from '../lib/channel'
import { countries } from '../lib/countries'

/**
 * The waitlist (HUD-17): where a refused sign-in, or a visitor from the
 * landing page, says what they'd bring. Short on purpose — under a minute,
 * tap-only, nothing preselected — and public, outside the app. A refused
 * Google sign-in arrives with a signed token that fills in the verified
 * email; otherwise the form asks for an email address directly.
 *
 * The confirmation never gives a queue position, and a duplicate gets the
 * same confirmation (nothing tells anyone whether an address is already on
 * the list).
 *
 * Two other ways in arrive here (HUD-18, HUD-23):
 *  - an invitation link (?invite=CODE, taken out of the address on load and
 *    sent with sign-in in a POST body): one button, sign in with Google to
 *    accept it; the survey is a link away for anyone who'd rather wait;
 *  - an AI connector's sign-in for someone not yet admitted
 *    (#token=…&resume=<nonce>&client=<name>): enter an invite code to
 *    continue connecting, or join the waitlist.
 * Invite problems all read the same — nothing says whether a code exists.
 */

const TRACKS: { value: string; label: string }[] = [
  { value: 'apple_watch', label: 'Apple Watch' },
  { value: 'apple_health', label: 'Apple Health' },
  { value: 'oura', label: 'Oura Ring' },
  { value: 'withings', label: 'Withings Scale' },
  { value: 'garmin', label: 'Garmin Watch' },
  { value: 'whoop', label: 'Whoop' },
  { value: 'fitbit', label: 'Fitbit' },
  { value: 'google_health', label: 'Google Health' },
  { value: 'samsung_health', label: 'Samsung Health' },
  { value: 'strava', label: 'Strava' },
  { value: 'strong', label: 'Strong' },
  { value: 'myfitnesspal', label: 'MyFitnessPal' },
  { value: 'cronometer', label: 'Cronometer' },
  { value: 'macrofactor', label: 'MacroFactor' },
  { value: 'other', label: 'Other' },
  { value: 'nothing', label: 'None of these' },
]

type Ai = 'claude' | 'chatgpt' | 'both' | 'neither'
type Entry = 'refused_signin' | 'landing' | 'direct'
type ViewEntry = Entry | 'invite' | 'connector'

const AI_CHOICES: { value: Ai; label: string }[] = [
  { value: 'claude', label: 'Claude' },
  { value: 'chatgpt', label: 'ChatGPT' },
  { value: 'both', label: 'Both' },
  { value: 'neither', label: 'Neither' },
]

const LABEL = 'text-[11px] uppercase tracking-[0.18em] font-semibold text-neutral-500 dark:text-neutral-400'
const LINK = 'underline decoration-dotted underline-offset-2 hover:decoration-solid'

const FAILED = "That didn't go through. Try again."
const INVITE_INVALID = "This invitation isn't valid. It may have been used or expired."
const EXPIRED = 'Your sign-in link expired. Enter your email to join.'
const RESUME_EXPIRED = 'The connection request expired. Start connecting again from your AI.'
// The server's format for a code; anything else can't be one, and gets the
// same message as a code that was used or expired.
const CODE_RE = /^[A-Za-z0-9-]{4,32}$/
// Matches the server's check: local part ≤64, a dot in the domain, a TLD of 2+.
const EMAIL_RE = /^[^\s@]{1,64}@[^\s@]+\.[^\s@.]{2,}$/

function Check({ checked, onChange, children }: { checked: boolean; onChange: (v: boolean) => void; children: React.ReactNode }) {
  return (
    <label className="flex items-start gap-3 py-2 cursor-pointer">
      <input type="checkbox" checked={checked} onChange={e => onChange(e.target.checked)}
        className="mt-0.5 h-4 w-4 accent-neutral-900 dark:accent-white" />
      <span className="text-sm text-neutral-800 dark:text-neutral-100">{children}</span>
    </label>
  )
}

/** "Invite code" with one button. Not a <form>: it can sit inside the
 *  survey's form without submitting it. */
function InviteCodeField({ code, setCode, onSubmit, button, error, busy = false }: {
  code: string; setCode: (v: string) => void; onSubmit: () => void; button: string; error: string | null; busy?: boolean
}) {
  return (
    <div className="space-y-2">
      <label htmlFor="invite-code" className={LABEL}>Invite code</label>
      <div className="flex gap-2">
        <input id="invite-code" type="text" value={code} autoComplete="off" autoCapitalize="characters"
          spellCheck={false} maxLength={32}
          onChange={e => setCode(e.target.value)}
          onKeyDown={e => { if (e.key === 'Enter' && !e.nativeEvent.isComposing && e.keyCode !== 229) { e.preventDefault(); onSubmit() } }}
          className={`${FIELD_CLS} flex-1 min-w-0 text-sm font-mono uppercase`} />
        <button type="button" onClick={onSubmit} disabled={!code.trim() || busy}
          className={`${ACTION_PILL_CLS} disabled:opacity-50`}>
          {button}
        </button>
      </div>
      {error && <FieldError>{error}</FieldError>}
    </div>
  )
}

function FieldError({ children }: { children: React.ReactNode }) {
  return <p className="text-sm text-red-600 dark:text-red-400">{children}</p>
}

interface Arrival {
  token: string | null
  /** An AI connector's pending authorization, to resume after sign-in. */
  resume: string | null
  /** The connector's display name, for the copy only. */
  client: string | null
  inviteInvalid: boolean
  /** The connector's pending authorization ran out (15 minutes). */
  resumeExpired: boolean
  /** The iOS app's "Join the waitlist" and which button it was: its
   *  sign-in runs in the system browser, which can't read the app's note,
   *  so the server says so. */
  appEntry: 'landing' | 'waitlist' | null
  /** The app's PKCE challenge, carried so a sign-in begun on this page
   *  ends in the app that holds the verifier (HUD-103). */
  codeChallenge: string | null
  /** This page is open in the system browser over the iOS app (HUD-56). */
  app: boolean
}

/** What the address carried, read once and then removed from the address
 *  bar so the token can't leak through history, referrers or analytics.
 *  The token arrives as #token=; ?token= is still accepted once for old
 *  links. A failed invite comes back as ?error=invite_invalid (or the same
 *  in the fragment). */
function takeArrival(): Arrival {
  const hash = new URLSearchParams(window.location.hash.replace(/^#/, ''))
  const query = new URLSearchParams(window.location.search)
  const token = hash.get('token') || query.get('token')
  const resume = (hash.get('resume') || query.get('resume') || '').trim().slice(0, 200) || null
  const client = (hash.get('client') || query.get('client') || '').trim().slice(0, 40) || null
  const inviteInvalid = [hash.get('error'), query.get('error')].includes('invite_invalid') || hash.has('invite_error')
  const resumeExpired = query.has('resume_expired')
  const e = hash.get('entry')
  const appEntry = e === 'landing' || e === 'waitlist' ? e : null
  const app = hash.get('app') === '1'
  // The app's PKCE challenge (HUD-103), so a sign-in started here ends in it.
  const cc = (hash.get('cc') || '').trim()
  const codeChallenge = /^[A-Za-z0-9_-]{43}$/.test(cc) ? cc : null
  const keys = ['token', 'resume', 'client', 'error', 'resume_expired']
  if (window.location.hash || keys.some(k => query.has(k))) {
    for (const k of keys) query.delete(k)
    const q = query.toString()
    try { history.replaceState(history.state, '', `${window.location.pathname}${q ? `?${q}` : ''}`) } catch { /* ignore */ }
  }
  return { token, resume, client, inviteInvalid, resumeExpired, appEntry, app, codeChallenge }
}


export default function Waitlist() {
  const [params] = useSearchParams()
  const { login: webLogin } = useAuth()
  const [arrival] = useState(takeArrival)
  const initialToken = arrival.token
  const resume = arrival.resume
  const clientName = arrival.client || 'your AI'
  const [noted] = useState(takeWaitlistEntry)
  const chose = noted ?? arrival.appEntry
  // Opened from the iOS app: sign-ins here go through the app's flow, so an
  // approved person ends up signed in to the app, not to this browser sheet.
  // A restart the server won't carry forward (HUD-106) can only end in the
  // app: this offers the link back.
  const [appRestartFailed, setAppRestartFailed] = useState(false)
  const login = (opts: { invite?: string; intent?: 'waitlist' } = {}) => arrival.app
    ? void startWebLogin(opts.invite ?? pendingInviteCode(), opts.intent, true,
      opts.intent ? (entry === 'landing' ? 'landing' : 'waitlist') : undefined,
      arrival.codeChallenge ?? undefined).then(ok => { if (!ok) setAppRestartFailed(true) })
    : webLogin(opts)
  // Chose to join (a waitlist button sent them through Google) vs turned away
  // at an ordinary sign-in.
  const entry: Entry = chose === 'landing' || params.get('from') === 'landing' ? 'landing'
    : chose === 'waitlist' ? 'direct'
    : initialToken ? 'refused_signin' : 'direct'

  // A refused sign-in's token names a Google-verified address; it's shown,
  // not asked for. "Use a different email" drops the token and shows the input.
  const [token, setToken] = useState<string | null>(initialToken)
  const [verified, setVerified] = useState<string | null>(null)
  const [email, setEmail] = useState('')
  // Until a refused sign-in token lookup answers, wait briefly rather than
  // flashing an empty email input when we already have their Google address.
  const [lookup, setLookup] = useState<'pending' | 'done'>(initialToken ? 'pending' : 'done')
  const [signInNote, setSignInNote] = useState<string | null>(null)
  const [tracks, setTracks] = useState<string[]>([])
  const [tracksOther, setTracksOther] = useState('')
  const [ai, setAi] = useState<Ai | null>(null)
  const [hasBloodTest, setHasBloodTest] = useState(false)
  const [hasDnaFile, setHasDnaFile] = useState(false)
  const [hasWgs, setHasWgs] = useState(false)
  const [country, setCountry] = useState('')
  const [done, setDone] = useState(false)
  const [busy, setBusy] = useState(false)
  const [tried, setTried] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    const prev = document.title
    document.title = 'Join the waitlist · Autome'
    return () => { document.title = prev }
  }, [])

  // Synchronously, before the reads below — as an effect it ran after them,
  // and a returning visitor's invite code never reached the form.
  const channel = useMemo(() => { captureFirstTouch(); return readChannel() }, [])
  const countryList = useMemo(() => countries(), [])
  const channelLast = useMemo(() => readLastChannel(), [])
  // This visit's own invite code wins: it's the link the person just used.
  // Taken out of the address on load (main.tsx), so read from where it went.
  const visitInvite = useMemo(() => visitInviteCode(), [])
  const inviteCodePresent = !!(visitInvite || channel.invite_code || channelLast.invite_code)

  // Which screen first: a connector's front door, an invitation to accept,
  // or the survey. The survey is always one tap away from the other two.
  const [showForm, setShowForm] = useState(!resume && !(visitInvite && !arrival.inviteInvalid))
  const [code, setCode] = useState('')
  // A code that came back refused: beside the code field on the connector's
  // screen, at the top of the survey otherwise.
  const [codeError, setCodeError] = useState<string | null>(arrival.inviteInvalid && resume ? INVITE_INVALID : null)

  useEffect(() => {
    const viewEntry: ViewEntry = resume ? 'connector' : !showForm ? 'invite' : entry
    track('waitlist_viewed', { entry: viewEntry, invite_code_present: inviteCodePresent,
      ...(arrival.app ? { platform: 'ios' } : {}) })
    // Once per arrival; switching to the survey isn't a new view.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // A code that came back refused has done all it can; don't send it again
  // with the next sign-in from this tab.
  useEffect(() => { if (arrival.inviteInvalid) forgetInviteCode() }, [arrival.inviteInvalid])

  const [redeeming, setRedeeming] = useState(false)

  /** Accept a code.
   *  - With a sign-in token (Google turned them away a moment ago, or an AI
   *    connector sent them here): redeem it for that verified address, then
   *    either finish connecting the AI (the server's resume link) or sign in.
   *  - Without one: sign in with Google carrying the code; the server spends
   *    it if the account isn't already allowed in, and sends a bad code back
   *    here with #invite_error. */
  const acceptInvite = async (raw?: string) => {
    const c = (raw ?? code).trim().toUpperCase()
    if (!CODE_RE.test(c)) { setCodeError(INVITE_INVALID); return }
    setCodeError(null)
    track('invite_accept_clicked', { path: resume ? 'oauth' : token ? 'waitlist' : 'signin' }, { beacon: true })
    if (!token) { login({ invite: c }); return }
    setRedeeming(true)
    try {
      const res = await fetch('/api/invites/redeem', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ token, code: c, resume: resume ?? undefined }),
      })
      if (res.status === 429) { setCodeError('Too many tries from this connection. Try again in a few minutes.'); return }
      if (!res.ok) {
        // The sign-in behind the token ended (HUD-105), not the code: back
        // through Google, with the code still here to use.
        const err = await res.json().catch(() => ({})) as { detail?: unknown }
        if (err.detail === 'token_expired') {
          // On the connector's screen a plain sign-in would spend the code
          // and drop the AI connection: the way on is to start again there.
          if (resume) { setCodeError(RESUME_EXPIRED); return }
          setToken(null); setVerified(null); setSignInNote(EXPIRED); return
        }
        setCodeError(INVITE_INVALID)
        return
      }
      const body = await res.json().catch(() => ({})) as { resume_url?: string }
      if (resume && body.resume_url) window.location.assign(body.resume_url)
      else login()
    } catch {
      setCodeError(FAILED)
    } finally {
      setRedeeming(false)
    }
  }

  // The invitation screen names who sent it, and says early if the code
  // can't be used (same message whatever the reason).
  const [inviterName, setInviterName] = useState<string | null>(null)
  const [inviteDead, setInviteDead] = useState(false)
  useEffect(() => {
    if (showForm || resume || !visitInvite) return
    let cancelled = false
    fetch('/api/invites/lookup', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ code: visitInvite }),
    })
      .then(r => (r.ok ? r.json() : null))
      .then((d: { valid?: boolean; inviter_first_name?: string | null } | null) => {
        if (cancelled || !d) return
        if (d.valid === false) { setShowForm(true); setInviteDead(true); forgetInviteCode() }
        else if (d.inviter_first_name) setInviterName(d.inviter_first_name)
      })
      .catch(() => { /* the button still works; the server decides */ })
    return () => { cancelled = true }
  }, [showForm, resume, visitInvite])

  useEffect(() => {
    if (!initialToken) return
    let cancelled = false
    fetch('/api/waitlist/token', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token: initialToken }),
    })
      .then(r => (r.ok ? r.json() : null))
      .then((d: { email?: string } | null) => {
        if (cancelled) return
        if (d?.email) setVerified(d.email)
        else { setToken(null); setSignInNote(EXPIRED) }
      })
      .catch(() => { if (!cancelled) setToken(null) })
      .finally(() => { if (!cancelled) setLookup('done') })
    return () => { cancelled = true }
  }, [initialToken])

  const clearVerifiedEmail = () => {
    setVerified(null)
    setToken(null)
  }

  const effectiveEmail = verified ?? email.trim()
  const emailOk = !!verified || EMAIL_RE.test(email.trim())

  // "Nothing yet" excludes the rest, and any device clears it.
  const toggleTrack = (v: string) =>
    setTracks(t => {
      if (t.includes(v)) return t.filter(x => x !== v)
      if (v === 'nothing') return ['nothing']
      return [...t.filter(x => x !== 'nothing'), v]
    })

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    setTried(true)
    setError(null)
    const effectiveTracks = tracks.length > 0 ? tracks : ['nothing']
    if (ai === null || !emailOk || busy) return
    setBusy(true)
    try {
      const res = await fetch('/api/waitlist', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          email: verified ? undefined : email.trim(),
          token: verified && token ? token : undefined,
          tracks: effectiveTracks,
          tracks_other: effectiveTracks.includes('other') ? tracksOther.trim().slice(0, 40) || undefined : undefined,
          ai,
          has_blood_test: hasBloodTest,
          has_dna_file: hasDnaFile,
          has_wgs: hasWgs,
          country: country || undefined,
          channel,
          channel_last: channelLast,
          // Top level, as the server reads it: an invite code takes
          // attribution over campaign tags.
          invite_code: visitInvite || channel.invite_code || channelLast.invite_code || undefined,
          entry,
        }),
      })
      if (res.status === 401 || res.status === 422) {
        const body = await res.json().catch(() => ({}))
        if (res.status === 401 || body?.detail === 'token_expired' || body?.detail === 'sign_in_required') {
          clearVerifiedEmail()
          setSignInNote(EXPIRED)
        } else if (body?.detail === 'invalid_email') {
          setError('Enter a valid email address.')
        } else {
          setError(FAILED)
        }
        return
      }
      if (res.status === 429) {
        setError('Too many tries from this connection. Try again in a few minutes.')
        return
      }
      if (!res.ok) {
        setError(FAILED)
        return
      }
      track('waitlist_submitted', {
        entry,
        tracks_count: effectiveTracks.includes('nothing') ? 0 : effectiveTracks.length,
        ai,
        has_blood_test: hasBloodTest,
        has_dna_file: hasDnaFile,
        has_wgs: hasWgs,
        invite_code_present: inviteCodePresent,
        ...(arrival.app ? { platform: 'ios' } : {}),
      })
      // Only a Google-verified address is tied to this browser's activity: a
      // typed one could be anyone's, and identifying with it would attach
      // this visitor's history to that person (HUD-125).
      const answer = await res.json().catch(() => null) as { analytics_id?: string | null } | null
      if (verified) identify(answer?.analytics_id)
      setDone(true)
    } catch {
      setError(FAILED)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="min-h-screen bg-neutral-50 dark:bg-neutral-950 text-neutral-900 dark:text-neutral-50">
      <header className="border-b border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black">
        <div className="max-w-2xl mx-auto px-4 sm:px-6 h-14 sm:h-16 flex items-center">
          <Link to="/" className="flex items-center"><AutomeWordmark /></Link>
        </div>
      </header>

      <main className="max-w-2xl mx-auto px-4 sm:px-6 py-10 sm:py-16">
        {appRestartFailed && (
          <div className="mb-8">
            <FieldError>Your sign-in has ended.</FieldError>
            <a href={`fulldna://auth?error=sign_in_expired${arrival.codeChallenge ? `&cc=${arrival.codeChallenge}` : ''}`}
              className={`mt-2 inline-block text-sm ${LINK}`}>Return to the app</a>
          </div>
        )}
        {done ? (
          <section>
            <h1 className="text-2xl sm:text-3xl font-bold leading-tight">You're on the waitlist</h1>
            {resume ? (
              <p className="mt-4 prose-body text-[17px] text-neutral-600 dark:text-neutral-300">
                We'll email {effectiveEmail} when there's a place; then connect {clientName} again.
              </p>
            ) : (
              <p className="mt-4 prose-body text-[17px] text-neutral-600 dark:text-neutral-300">
                We'll email {effectiveEmail} when there's a place for you.
              </p>
            )}
            <p className="mt-3 text-sm text-neutral-500 dark:text-neutral-400">
              To leave the waitlist, contact the operator of this instance.
            </p>
            {arrival.app
              // The challenge goes back so the app knows this link is for
              // the sign-in it has open (HUD-105).
              ? <a href={`fulldna://auth?waitlisted=1${arrival.codeChallenge ? `&cc=${arrival.codeChallenge}` : ''}`} className={`mt-8 inline-block text-sm ${LINK}`}>Return to the app</a>
              : <Link to="/" className={`mt-8 inline-block text-sm ${LINK}`}>Back to Autome</Link>}
          </section>
        ) : !showForm ? (
          resume ? (
            <section className="space-y-8">
              <div>
                <h1 className="text-2xl sm:text-3xl font-bold leading-tight">Autome is invitation-only</h1>
                <p className="mt-3 prose-body text-[17px] text-neutral-600 dark:text-neutral-300">
                  {clientName} is asking to connect to your Autome account. Use an invite code or join the waitlist to continue.
                </p>
              </div>
              <InviteCodeField code={code} setCode={setCode} onSubmit={() => acceptInvite()}
                button={redeeming ? 'Connecting…' : 'Continue connecting'} error={codeError} busy={redeeming} />
              <button type="button" onClick={() => setShowForm(true)} className={`text-sm ${LINK}`}>
                Join the waitlist
              </button>
            </section>
          ) : (
            <section className="space-y-8">
              <div>
                <h1 className="text-2xl sm:text-3xl font-bold leading-tight">You've been invited to Autome</h1>
                <p className="mt-3 prose-body text-[17px] text-neutral-600 dark:text-neutral-300">
                  {inviterName ? `${inviterName} sent you an invite. ` : ''}Sign in with Google to use it.
                </p>
              </div>
              <button type="button" onClick={() => acceptInvite(visitInvite)} className={ACTION_PILL_CLS}>
                Sign in with Google
              </button>
              {codeError && <FieldError>{codeError}</FieldError>}
              <button type="button" onClick={() => setShowForm(true)} className={`block text-sm ${LINK}`}>
                Join the waitlist instead
              </button>
            </section>
          )
        ) : lookup === 'pending' ? (
          <div className="py-12" aria-busy="true" />
        ) : (
          <form onSubmit={submit} noValidate className="space-y-10">
            {(arrival.inviteInvalid || inviteDead) && <FieldError>{INVITE_INVALID}</FieldError>}
            {arrival.resumeExpired && (
              <FieldError>{RESUME_EXPIRED}</FieldError>
            )}
            {signInNote && <FieldError>{signInNote}</FieldError>}
            <div>
              {verified && entry === 'refused_signin' && !resume ? (
                <>
                  <h1 className="text-2xl sm:text-3xl font-bold leading-tight">You're not invited yet</h1>
                  <p className="mt-3 prose-body text-[17px] text-neutral-600 dark:text-neutral-300">
                    {verified} isn't on the invitation list. Join the waitlist and we'll email you when there's a place.
                  </p>
                </>
              ) : (
                <>
                  <h1 className="text-2xl sm:text-3xl font-bold leading-tight">Join the waitlist</h1>
                  <p className="mt-3 prose-body text-[17px] text-neutral-600 dark:text-neutral-300">
                    Four questions.
                  </p>
                </>
              )}
            </div>

            <section>
              <div className={LABEL}>What files are you bringing?</div>
              <div className="mt-2">
                <Check checked={hasWgs} onChange={setHasWgs}>Whole-genome data (.vcf.gz or .genome — Nebula, Nucleus, Sequencing…)</Check>
                <Check checked={hasDnaFile} onChange={setHasDnaFile}>A 23andMe or Ancestry raw download (.txt or .zip)</Check>
                <Check checked={hasBloodTest} onChange={setHasBloodTest}>Blood test PDFs from any clinic or lab</Check>
              </div>
            </section>

            <section className="space-y-3">
              <div className={LABEL}>Which AI do you use?</div>
              <div className="flex flex-wrap gap-2" role="radiogroup" aria-label="Which AI do you use?">
                {AI_CHOICES.map(c => (
                  <button key={c.value} type="button" role="radio" aria-checked={ai === c.value}
                    onClick={() => setAi(c.value)} className={togglePillCls(ai === c.value)}>
                    {c.label}
                  </button>
                ))}
              </div>
              {tried && ai === null && <FieldError>Choose one.</FieldError>}
            </section>

            <section className="space-y-3">
              <div>
                <div className={LABEL}>What services do you use?</div>
                <p className="mt-1 text-xs text-neutral-500 dark:text-neutral-400">Optional — choose any wearables or trackers you also use.</p>
              </div>
              <div className="flex flex-wrap gap-2">
                {TRACKS.map(t => (
                  <button key={t.value} type="button" aria-pressed={tracks.includes(t.value)}
                    onClick={() => toggleTrack(t.value)} className={togglePillCls(tracks.includes(t.value))}>
                    {t.label}
                  </button>
                ))}
              </div>
              {tracks.includes('other') && (
                <input type="text" value={tracksOther} onChange={e => setTracksOther(e.target.value)}
                  placeholder="What else?" maxLength={40} aria-label="Other"
                  className={`${FIELD_CLS} w-full text-sm`} />
              )}
            </section>

            <section className="space-y-3">
              <label htmlFor="waitlist-country" className={LABEL}>Where do you live?</label>
              <select id="waitlist-country" value={country} onChange={e => setCountry(e.target.value)}
                className={`${FIELD_CLS} w-full text-sm`}>
                <option value="">Choose a country (optional)</option>
                {countryList.map(c => <option key={c.code} value={c.code}>{c.name}</option>)}
              </select>
            </section>

            <section className="space-y-2">
              <label htmlFor="waitlist-email" className={LABEL}>Email</label>
              {verified ? (
                <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1">
                  <span id="waitlist-email" className="text-sm text-neutral-800 dark:text-neutral-100">{verified}</span>
                  <button type="button" onClick={clearVerifiedEmail} className={`text-sm ${LINK}`}>
                    Use a different email
                  </button>
                </div>
              ) : (
                <input id="waitlist-email" type="email" value={email} onChange={e => setEmail(e.target.value)}
                  placeholder="Email address" autoComplete="email"
                  className={`${FIELD_CLS} w-full text-sm`} />
              )}
              <p className="text-xs text-neutral-500 dark:text-neutral-400">
                Use the email of the Google account you'll sign in with.
              </p>
              {tried && !emailOk && <FieldError>Enter a valid email address.</FieldError>}
            </section>

            <div className="space-y-3">
              <p className="text-sm text-neutral-600 dark:text-neutral-300">
                We'll email you to confirm, and again when there's a place.
              </p>
              <button type="submit" disabled={busy} className={`${ACTION_PILL_CLS} disabled:opacity-50`}>
                {busy ? 'Joining…' : 'Join the waitlist'}
              </button>
              {error && <FieldError>{error}</FieldError>}
            </div>

            {/* Someone with an invite doesn't need the survey: one field,
                straight into sign-in. */}
            <section className="pt-8 border-t border-neutral-200 dark:border-neutral-800">
              <InviteCodeField code={code} setCode={setCode} onSubmit={() => acceptInvite()}
                button={redeeming ? 'Joining…' : resume ? 'Continue connecting' : 'Use code'} error={codeError} busy={redeeming} />
            </section>
          </form>
        )}
      </main>

      {/* The landing page's footer, so privacy and terms are a tap away from
          every state of this page (HUD-62). */}
      <footer className="border-t border-neutral-200 dark:border-neutral-800">
        <div className="max-w-2xl mx-auto px-4 sm:px-6 py-6 flex flex-row items-center justify-center sm:justify-between gap-2 text-xs uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
          <span>Autome</span>
          <span className="sm:hidden text-neutral-400 dark:text-neutral-600" aria-hidden="true">·</span>
          <span className="flex gap-4">
            <Link to="/privacy" className="hover:opacity-60">Privacy</Link>
            <Link to="/terms" className="hover:opacity-60">Terms</Link>
          </span>
        </div>
      </footer>
    </div>
  )
}
