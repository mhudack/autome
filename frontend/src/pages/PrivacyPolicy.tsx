import { useEffect } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { AutomeWordmark } from '../components/common/AutomeMark'

const EFFECTIVE_DATE = 'November 25, 2026'
const CONTACT_EMAIL = (import.meta.env.VITE_CONTACT_EMAIL as string | undefined) || 'support@example.com'

const SECTION_HEAD = 'text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white'
const PROSE = 'prose-body !max-w-none text-[15px] text-neutral-700 dark:text-neutral-300'

export function PrivacyPolicy() {
  const navigate = useNavigate()

  useEffect(() => {
    const prev = document.title
    document.title = 'Privacy Policy — Autome'
    return () => { document.title = prev }
  }, [])

  const goBack = () => {
    if (window.history.length > 1) navigate(-1)
    else navigate('/')
  }

  return (
    <div className="min-h-screen bg-neutral-50 dark:bg-neutral-950 text-neutral-900 dark:text-neutral-50 flex flex-col">
      <header className="sticky top-0 z-40 border-b border-neutral-200 dark:border-neutral-800 bg-neutral-50/90 dark:bg-neutral-950/90 backdrop-blur-md pt-[env(safe-area-inset-top)]">
        <div className="max-w-3xl mx-auto px-4 sm:px-6 h-14 flex items-center justify-between gap-4">
          <div className="flex items-center gap-3 min-w-0">
            <button
              type="button"
              onClick={goBack}
              className="text-xs text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white transition-colors shrink-0"
              aria-label="Go back"
            >
              ← Back
            </button>
            <span className="text-neutral-300 dark:text-neutral-700" aria-hidden="true">/</span>
            <Link to="/" className="flex items-center shrink-0">
              <AutomeWordmark />
            </Link>
          </div>
          <nav aria-label="Legal pages" className="flex items-center gap-4 text-xs uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 shrink-0">
            <span className="text-neutral-900 dark:text-white font-semibold">Privacy</span>
            <Link to="/terms" className="hover:text-neutral-900 dark:hover:text-white transition-colors">Terms</Link>
          </nav>
        </div>
      </header>

      <main className="flex-1 max-w-3xl w-full mx-auto px-4 sm:px-6 py-12 sm:py-16 space-y-10">
        <div className="border-b border-neutral-200 dark:border-neutral-800 pb-6">
          <div className="text-[10px] uppercase tracking-[0.18em] text-neutral-500 dark:text-neutral-400">
            Effective {EFFECTIVE_DATE} · England &amp; Wales
          </div>
          <h1 className="mt-3 text-2xl sm:text-3xl font-bold tracking-tight text-neutral-900 dark:text-white">
            Privacy Policy
          </h1>
          <p className="prose-body !max-w-none mt-4 text-[17px] text-neutral-600 dark:text-neutral-300">
            Autome is an open-source personal health and genomics platform. This policy explains, in plain English, what data you can put into Autome, where it lives, who processes it, and how you can export or permanently delete it.
          </p>
        </div>

        <section className="space-y-3 rounded-2xl border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black p-5 sm:p-6">
          <h2 className={SECTION_HEAD}>At a glance</h2>
          <ul className={`${PROSE} list-disc pl-5 space-y-2`}>
            <li><strong>We do not sell your data.</strong> Your genome, blood tests, and health records are never sold, rented, or shared with insurers, employers, advertisers, or data brokers.</li>
            <li><strong>No Autome model training.</strong> Autome does not train AI models on your files or health records. When you connect an external AI client or account (such as Claude or ChatGPT), that provider processes queries under its own terms with you.</li>
            <li><strong>Not a medical provider or HIPAA covered entity.</strong> Autome is a consumer personal health tool — we are not doctors and do not provide medical advice. Always consult a qualified physician.</li>
            <li><strong>You stay in control.</strong> You can export your full record as a ZIP archive or permanently delete your account, genome, and uploaded files yourself in Settings.</li>
          </ul>
        </section>

        <section className="space-y-3">
          <h2 className={SECTION_HEAD}>1. Data Controller &amp; Contact</h2>
          <p className={PROSE}>
            The operator of this Autome deployment is the data controller for data stored on this instance. For privacy questions, data access requests, or deletion inquiries, email{' '}
            <a href={`mailto:${CONTACT_EMAIL}`} className="underline decoration-dotted underline-offset-2 text-neutral-900 dark:text-white hover:decoration-solid">
              {CONTACT_EMAIL}
            </a>.
          </p>
        </section>

        <section className="space-y-3">
          <h2 className={SECTION_HEAD}>2. Data We Collect &amp; Why</h2>
          <p className={PROSE}>
            We collect only the information needed to run your account and the health records you actively choose to upload or connect:
          </p>
          <ul className={`${PROSE} list-disc pl-5 space-y-2`}>
            <li><strong>Account &amp; sign-in details:</strong> Your Google account email address, display name, and sign-in session metadata when you join the waitlist or sign in.</li>
            <li><strong>Genetic files &amp; derived annotations:</strong> Whole-genome files (<code>.vcf.gz</code>, <code>.genome</code>) and consumer DNA exports (23andMe, AncestryDNA) that you upload, together with normalized variant calls, coverage depth, PharmCAT/CPIC pharmacogenomic calls, polygenic scores, and your explicit APOE disclosure preference.</li>
            <li><strong>Blood tests, imaging &amp; health history:</strong> Lab report PDFs and CSVs, extracted and unit-converted biomarkers, imaging reports, progress photos, personal medical history, medications, supplements, and actions you log.</li>
            <li><strong>Optional wearables &amp; daily tracking:</strong> Only when you choose to connect or enter them — Oura sleep/HRV/activity, Withings weight/body composition/blood pressure, Apple Health (HealthKit) data, meals and nutrition logs, workouts, daily notes, mood check-ins, and habits.</li>
            <li><strong>Product telemetry &amp; diagnostics:</strong> Route shapes, onboarding funnel events, MCP tool/parameter names (excluding private GLP-1 steps), genome upload source/vendor metadata, and coarse IP-based geolocation, keyed to a random per-account <code>analytics_id</code> — never your name or email — with scrubbing so biomarkers, genotypes, and medical text are not sent to analytics.</li>
          </ul>
        </section>

        <section className="space-y-3">
          <h2 className={SECTION_HEAD}>3. Lawful Basis (UK GDPR &amp; Special Category Data)</h2>
          <p className={PROSE}>
            Genetic data and health data are Special Category Data under Article 9 of the UK GDPR. We process your genetic, laboratory, wearable, and health records solely on the basis of your <strong>explicit consent</strong> (UK GDPR Article 6(1)(a) and Article 9(2)(a)), given when you choose to upload files, connect an integration, or enter records. You may withdraw your consent at any time by disconnecting an integration or deleting your account in Settings.
          </p>
          <p className={PROSE}>
            We process basic account, authentication, security, error-monitoring, and abuse-prevention records as necessary to provide the service you requested (Article 6(1)(b)) and for our legitimate interests in keeping the service secure and reliable (Article 6(1)(f)).
          </p>
        </section>

        <section className="space-y-3">
          <h2 className={SECTION_HEAD}>4. How Your Data Is Isolated &amp; Protected</h2>
          <p className={PROSE}>
            Every API route and MCP tool enforces per-account application scoping (verified by automated two-account isolation tests), and read-only SQL sessions run under per-account PostgreSQL row-level security (RLS) roles. All traffic is encrypted in transit over HTTPS/TLS. Sensitive disclosures such as APOE status stay withheld behind an explicit opt-in gate, and untrusted document uploads (such as lab PDFs and meal photos) are parsed in an isolated single-turn extraction mode with no tools and no access to any other account.
          </p>
          <p className={PROSE}>
            In-app operator support access to an individual account&apos;s health records is disabled by default and requires a time-limited support grant explicitly approved by you, with every read logged. Limited operator infrastructure and maintenance access exists solely as needed to operate, back up, debug, and secure the service.
          </p>
        </section>

        <section className="space-y-3">
          <h2 className={SECTION_HEAD}>5. Subprocessors &amp; Third-Party Services</h2>
          <p className={PROSE}>
            We rely on a transparent set of infrastructure and service providers to operate Autome:
          </p>
          <ul className={`${PROSE} list-disc pl-5 space-y-2`}>
            <li><strong>Deployment host &amp; PostgreSQL database:</strong> The server and database configured by the operator of this Autome instance where your primary record lives.</li>
            <li><strong>Cloudflare (CDN/WAF &amp; Email Service):</strong> Reverse proxy, TLS termination, and abuse protection in front of the service (which sees visitor IP addresses on HTTP requests), plus outbound email delivery. Standard transactional emails (waitlist, invites, export ready, account deleted) never contain health or genomic data. Optional weekly digest emails include summary wellness and lab metrics (never genetic results, diagnoses, or medications). Full support-thread email replies are sent only if you explicitly opt in.</li>
            <li><strong>Google LLC:</strong> OAuth 2.0 authentication when you sign in with Google.</li>
            <li><strong>Anthropic (Claude):</strong> Used for isolated single-turn extraction of uploaded lab PDFs, imaging reports, meal photos/descriptions, progress photos, and workout logs, as well as generating DNA insights, life insights, and optional per-user isolated assistant replies. Autome never trains models on your data; where features run through a connected Claude account or beta token, Anthropic&apos;s terms for that account govern processing.</li>
            <li><strong>Sentry:</strong> Error tracking and performance monitoring (configured with PII and request bodies excluded; request paths and query strings may appear in error diagnostics).</li>
            <li><strong>PostHog:</strong> Product analytics proxied through <code>/ingest</code> (forwarding IP for coarse geolocation), keyed only to a random <code>analytics_id</code>, recording route shapes, MCP tool names, and upload-source metadata without health values or genotypes.</li>
            <li><strong>Apple (APNs &amp; HealthKit):</strong> Apple Push Notification Service (<code>api.push.apple.com</code>) receives iOS device tokens and notification payloads when push alerts are enabled. Data synced from Apple HealthKit is used solely for your personal record and is never used for advertising, marketing, or data brokerage, and never sold or shared with third parties, in compliance with Apple&apos;s HealthKit guidelines.</li>
            <li><strong>Optional integrations &amp; public reference lookups:</strong> Only when you use them — Oura, Withings, Genome Computer (optional WGS ordering/import), OpenFoodFacts (barcode lookup), Nominatim / postcodes.io / Open-Meteo (location and weather), and public scientific reference databases (ClinVar, CPIC, PGS Catalog, Ensembl, gnomAD) queried without sending your personal identity.</li>
            <li><strong>AI clients you connect via MCP:</strong> If you explicitly authorize your own Claude, ChatGPT, Codex, or other MCP client over OAuth 2.1, Autome returns only the records your client queries under your OAuth grant. Once returned to your chosen AI client, that provider processes the data under your own account and agreement with them. You can revoke any MCP OAuth grant at any time in Settings.</li>
          </ul>
        </section>

        <section className="space-y-3">
          <h2 className={SECTION_HEAD}>6. Cookies &amp; Local Storage</h2>
          <p className={PROSE}>
            Autome uses essential HTTP cookies to keep you signed in securely, browser <code>localStorage</code> for interface preferences (such as light/dark theme and setup progress cache), and PostHog web analytics persistence (<code>localStorage</code> and cookies) to measure pageviews and onboarding flows across visits. You can clear cookies and local storage or block analytics in your browser settings at any time.
          </p>
        </section>

        <section className="space-y-3">
          <h2 className={SECTION_HEAD}>7. International Data Transfers</h2>
          <p className={PROSE}>
            Your primary database and uploaded files live on the infrastructure configured for this deployment. Any optional external providers (AI models, wearables, analytics, or external AI clients you connect) process data only when enabled by you or your instance operator.
          </p>
        </section>

        <section className="space-y-3">
          <h2 className={SECTION_HEAD}>8. Shutdown, Acquisition &amp; What We Never Do</h2>
          <p className={PROSE}>
            Autome is designed to be funded by user access and subscriptions, not data monetization. We will never sell your genetic or health data, share it with insurance companies, employers, or advertisers, or train Autome AI models on your records.
          </p>
          <p className={PROSE}>
            If Autome is ever acquired, reorganized, or shut down, your genetic and health data will not be sold or transferred to a third party for any new or unrelated purpose without your affirmative opt-in consent. In the event of a shutdown, we will provide advance notice by email so you can export your full archive before all records are permanently erased.
          </p>
        </section>

        <section className="space-y-3">
          <h2 className={SECTION_HEAD}>9. Retention, Export &amp; Self-Serve Deletion</h2>
          <p className={PROSE}>
            We keep your records only while your account remains active. At any time in <strong>Settings</strong>, you can:
          </p>
          <ul className={`${PROSE} list-disc pl-5 space-y-2`}>
            <li><strong>Export your data:</strong> Generate and download a complete ZIP archive of your database records and files.</li>
            <li><strong>Delete your account:</strong> Immediately revoke your Autome sessions, OAuth grants, and tokens (and Oura tokens where supported), and permanently erase your account, database rows, genome, uploaded files, and per-account SQL reader role within 30 days, and clear your PostHog analytics person record. Deletion cannot be undone; download your export first and disconnect external providers (such as Withings or Oura) in their own settings if desired.</li>
          </ul>
          <p className={PROSE}>
            <strong>Limited post-deletion exceptions:</strong> After account deletion, we retain only: (a) a do-not-email suppression record if your address previously bounced or opted out so we never email you again; (b) a minimal deletion audit record (kept up to 3 years for compliance); (c) session-revocation markers until token expiry and the account-deleted confirmation outbox entry (30 days); (d) unattributed shared reference caches (such as variant allele frequencies and coarse geocode cells); and (e) rolling infrastructure volume snapshots, which automatically expire on their backup retention schedule.
          </p>
        </section>

        <section className="space-y-3">
          <h2 className={SECTION_HEAD}>10. Your Rights (UK, EU &amp; US Consumer Health Privacy)</h2>
          <p className={PROSE}>
            Under UK GDPR and EU GDPR, you have the right to access your personal data, obtain a portable copy, correct inaccurate data, erase your data, withdraw consent at any time, restrict or object to processing, and lodge a complaint with the UK Information Commissioner&apos;s Office (ICO) at{' '}
            <a href="https://ico.org.uk" target="_blank" rel="noopener noreferrer" className="underline decoration-dotted underline-offset-2 text-neutral-900 dark:text-white hover:decoration-solid">
              ico.org.uk
            </a>{' '}
            (or your local EU supervisory authority).
          </p>
          <p className={PROSE}>
            <strong>US Consumer Health Data Notice (including Washington MHMDA, Nevada SB 370 &amp; California CPRA):</strong> Autome collects only the consumer health and genetic data categories described in Section 2 at your explicit direction to provide the service you requested. We do not sell consumer health data or share it for cross-context behavioral advertising. You have the right to confirm whether we hold your consumer health data, access and export it, withdraw consent, and request permanent deletion directly in Settings or by emailing{' '}
            <a href={`mailto:${CONTACT_EMAIL}`} className="underline decoration-dotted underline-offset-2 text-neutral-900 dark:text-white hover:decoration-solid">
              {CONTACT_EMAIL}
            </a>.
          </p>
        </section>

        <section className="space-y-3">
          <h2 className={SECTION_HEAD}>11. Children &amp; Policy Updates</h2>
          <p className={PROSE}>
            Autome is intended only for individuals aged 18 and over. We do not knowingly collect data from anyone under 18. If we make material changes to this Privacy Policy, we will update the effective date above and notify active users by email or in-app notice.
          </p>
        </section>
      </main>

      <footer className="border-t border-neutral-200 dark:border-neutral-800">
        <div className="max-w-3xl mx-auto px-4 sm:px-6 pt-6 pb-[calc(1.5rem+env(safe-area-inset-bottom))] flex flex-col sm:flex-row items-center justify-between gap-2 text-xs text-neutral-500 dark:text-neutral-400">
          <span className="text-center sm:text-left">Informational only — not medical advice. Always consult your physician.</span>
          <div className="flex items-center gap-4 uppercase tracking-[0.14em] shrink-0">
            <Link to="/" className="hover:text-neutral-900 dark:hover:text-white">Home</Link>
            <Link to="/terms" className="hover:text-neutral-900 dark:hover:text-white">Terms</Link>
          </div>
        </div>
      </footer>
    </div>
  )
}

export default PrivacyPolicy
