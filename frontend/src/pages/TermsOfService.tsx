import { useEffect } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { AutomeWordmark } from '../components/common/AutomeMark'

const EFFECTIVE_DATE = 'November 26, 2026'
const CONTACT_EMAIL = (import.meta.env.VITE_CONTACT_EMAIL as string | undefined) || 'support@example.com'

const SECTION_HEAD = 'text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white'
const SUBSECTION_HEAD = 'text-[11px] font-semibold uppercase tracking-[0.16em] text-neutral-900 dark:text-white'
const PROSE = 'prose-body !max-w-none text-[15px] text-neutral-700 dark:text-neutral-300'

export function TermsOfService() {
  const navigate = useNavigate()

  useEffect(() => {
    const prev = document.title
    document.title = 'Terms of Service — Autome'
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
            <Link to="/privacy" className="hover:text-neutral-900 dark:hover:text-white transition-colors">Privacy</Link>
            <span className="text-neutral-900 dark:text-white font-semibold">Terms</span>
          </nav>
        </div>
      </header>

      <main className="flex-1 max-w-3xl w-full mx-auto px-4 sm:px-6 py-12 sm:py-16 space-y-10">
        <div className="border-b border-neutral-200 dark:border-neutral-800 pb-6">
          <div className="text-[10px] uppercase tracking-[0.18em] text-neutral-500 dark:text-neutral-400">
            Effective {EFFECTIVE_DATE} · England &amp; Wales
          </div>
          <h1 className="mt-3 text-2xl sm:text-3xl font-bold tracking-tight text-neutral-900 dark:text-white">
            Terms of Service
          </h1>
          <p className="prose-body !max-w-none mt-4 text-[17px] text-neutral-600 dark:text-neutral-300">
            These Terms govern your access to and use of this Autome deployment. By creating an account or using Autome, you agree to these Terms and to our{' '}
            <Link to="/privacy" className="underline decoration-dotted underline-offset-2 text-neutral-900 dark:text-white hover:decoration-solid">
              Privacy Policy
            </Link>.
          </p>
        </div>

        <section className="space-y-3 rounded-2xl border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black p-5 sm:p-6">
          <h2 className={SECTION_HEAD}>1. Not Medical Advice — Always Consult Your Physician</h2>
          <p className={PROSE}>
            <strong>Autome is not a doctor, healthcare provider, pharmacy, clinical laboratory, or regulated medical device, and does not provide medical advice, diagnosis, screening, or treatment.</strong>
          </p>
          <p className={PROSE}>
            Everything shown in Autome — including variant lookups, ClinVar annotations, polygenic risk scores, Genes vs. Reality comparisons, CPIC pharmacogenomic references, extracted blood-test trends, Doctor Summaries, and AI-generated answers — is provided strictly for personal informational, educational, and doctor-preparation purposes.
          </p>
          <p className={PROSE}>
            <strong>Always consult a qualified physician or prescribing clinician before making any medical decision, and never start, stop, or change any medication, dose, supplement, or treatment based on information in Autome.</strong> If you think you may have a medical emergency, contact emergency services immediately (999 in the UK, 911 in the US, or 112 in the EU).
          </p>

          <div className="border-t border-neutral-200 dark:border-neutral-800 pt-4 space-y-2.5">
            <h3 className={SUBSECTION_HEAD}>AI-Generated Content, Hallucinations &amp; Bugs — Use at Your Own Risk</h3>
            <p className={PROSE}>
              <strong>Basically everything in Autome is AI-generated and may contain mistakes.</strong> The software itself, its data-parsing and normalization pipelines, genetic and pharmacogenomic explanations, lab-report extractions, biomarker interpretations, Doctor Summaries, insights, nutrition estimates, and copy across the product were largely or entirely created or generated with AI.
            </p>
            <p className={PROSE}>
              <strong>Some conclusions, summaries, interpretations, references, or data shown in the product may be hallucinated, fabricated, misparsed, outdated, or wrong.</strong> There may also be software bugs — including calculation errors, unit-conversion mistakes, missing or mismatched genetic variants, or incorrect displays — that silently distort what you see.
            </p>
            <p className={PROSE}>
              <strong>Use Autome strictly at your own risk.</strong> Never treat any conclusion, score, extraction, or statement in Autome as verified fact without checking your original records and consulting a qualified professional.
            </p>
          </div>

          <div className="border-t border-neutral-200 dark:border-neutral-800 pt-4 space-y-2.5">
            <h3 className={SUBSECTION_HEAD}>A Personal Hobby Project — Made Available as a Gift</h3>
            <p className={PROSE}>
              <strong>Autome is a personal hobby project made available to the public strictly as a hobby and a gift — not as a commercial, clinical, or professionally validated service.</strong> It should be treated as a hobby project and must not be relied on as anything other than a hobby project. There is no promise of accuracy, clinical rigor, ongoing maintenance, support, or continued availability.
            </p>
          </div>
        </section>

        <section className="space-y-3">
          <h2 className={SECTION_HEAD}>2. Limits of Genetic, Pharmacogenomic &amp; Lab Data</h2>
          <ul className={`${PROSE} list-disc pl-5 space-y-2`}>
            <li><strong>Not clinical diagnostic testing:</strong> Consumer DNA files (23andMe, AncestryDNA) and direct-to-consumer or research whole-genome VCFs can contain sequencing errors, unassayed sites, coverage gaps, or reference-build discrepancies. Any actionable genetic or pharmacogenomic finding must be confirmed through clinical-grade testing ordered and interpreted by a qualified clinician.</li>
            <li><strong>Published literature evolves:</strong> Annotations drawn from public resources (such as ClinVar, CPIC, PharmCAT, PGS Catalog, and gnomAD) reflect published research at a point in time and may change as scientific evidence advances. Polygenic scores are population-level statistical estimates and have reduced accuracy across some ancestries.</li>
            <li><strong>Verify extracted lab reports:</strong> Automated extraction of blood-test PDFs, imaging reports, and meal logs can misread values, units, or reference ranges. You are responsible for checking extracted figures against your original laboratory reports.</li>
          </ul>
        </section>

        <section className="space-y-3">
          <h2 className={SECTION_HEAD}>3. Eligibility &amp; Authority Over Uploaded Data</h2>
          <p className={PROSE}>
            You must be at least 18 years old to use Autome. You confirm that any genetic file, blood test, imaging report, or health record you upload belongs to you, or that you have explicit lawful authority to upload and manage it on behalf of that individual. You are responsible for maintaining the security of your Google sign-in and any connected devices.
          </p>
        </section>

        <section className="space-y-3">
          <h2 className={SECTION_HEAD}>4. Connected AI Clients (MCP) &amp; Third-Party Integrations</h2>
          <p className={PROSE}>
            Autome allows you to connect third-party AI tools (such as Claude, ChatGPT, Codex, or other MCP clients) and wearable services (such as Oura, Withings, or Apple Health) using OAuth or device permissions. Connecting any third-party service is optional and entirely at your direction.
          </p>
          <p className={PROSE}>
            AI models — including external AI clients you connect to Autome — can produce incomplete, inaccurate, or hallucinated statements. You are responsible for reviewing AI outputs against your source records and confirming any health or medication question with your physician. Third-party services are governed by their own terms and privacy policies, and you can revoke any OAuth grant in Settings at any time.
          </p>
        </section>

        <section className="space-y-3">
          <h2 className={SECTION_HEAD}>5. Your Content &amp; License</h2>
          <p className={PROSE}>
            You retain full ownership of the files and health data you upload to Autome. You grant us only a limited, revocable, non-exclusive license to host, parse, normalize, annotate, and display your content solely to operate and improve the service for you in accordance with our{' '}
            <Link to="/privacy" className="underline decoration-dotted underline-offset-2 text-neutral-900 dark:text-white hover:decoration-solid">
              Privacy Policy
            </Link>.
          </p>
        </section>

        <section className="space-y-3">
          <h2 className={SECTION_HEAD}>6. Acceptable Use</h2>
          <p className={PROSE}>
            You agree not to: (a) attempt to access any other user&apos;s data or bypass authentication, row-level security, or rate limits; (b) upload malicious files, malware, or files you lack lawful authority to share; (c) use Autome to provide clinical diagnostic or medical services to third parties; or (d) reverse-engineer, scrape, or disrupt the service.
          </p>
        </section>

        <section className="space-y-3">
          <h2 className={SECTION_HEAD}>7. Service Availability &amp; Termination</h2>
          <p className={PROSE}>
            Because Autome is a personal hobby project made available to the public as a gift, it is provided on an &ldquo;as is&rdquo; and &ldquo;as available&rdquo; basis with no guarantee of uptime, maintenance, support, or continued operation. Features or access may change or end at any time, and we may suspend or terminate access if these Terms are breached or to protect the security of users. You may stop using Autome, export your data, and permanently delete your account at any time in Settings.
          </p>
        </section>

        <section className="space-y-3">
          <h2 className={SECTION_HEAD}>8. Disclaimers &amp; Limitation of Liability</h2>
          <p className={PROSE}>
            Nothing in these Terms excludes or limits our liability for death or personal injury caused by our negligence, for fraud or fraudulent misrepresentation, or for any other liability that cannot lawfully be excluded or limited under the laws of England and Wales.
          </p>
          <p className={PROSE}>
            Subject to the paragraph above and to the maximum extent permitted by law: (a) Autome is provided without warranties of any kind, whether express or implied, including accuracy, completeness, fitness for a particular purpose, or uninterrupted availability; (b) we are not liable for any health, medical, or treatment decision made in reliance on Autome, on any AI-generated content, hallucination, or software bug in Autome, or on any third-party AI connected to it; and (c) we are not liable for indirect, incidental, special, or consequential loss, or loss of data, and our total aggregate liability arising out of or relating to your use of Autome will not exceed the greater of the fees you paid us in the 12 months before the claim or £100.
          </p>
        </section>

        <section className="space-y-3">
          <h2 className={SECTION_HEAD}>9. Governing Law &amp; Jurisdiction</h2>
          <p className={PROSE}>
            These Terms and any dispute or claim arising out of or in connection with them (including non-contractual disputes or claims) are governed by and construed in accordance with the <strong>laws of England and Wales</strong>. The courts of England and Wales have jurisdiction to settle any such dispute, without limiting any mandatory statutory consumer protections that apply in the country where you reside.
          </p>
        </section>

        <section className="space-y-3">
          <h2 className={SECTION_HEAD}>10. Changes &amp; Contact</h2>
          <p className={PROSE}>
            We may update these Terms from time to time. When we make material changes, we will update the effective date above and notify active users. Continued use of Autome after updated Terms take effect constitutes acceptance of them. Questions about these Terms can be sent to{' '}
            <a href={`mailto:${CONTACT_EMAIL}`} className="underline decoration-dotted underline-offset-2 text-neutral-900 dark:text-white hover:decoration-solid">
              {CONTACT_EMAIL}
            </a>.
          </p>
        </section>
      </main>

      <footer className="border-t border-neutral-200 dark:border-neutral-800">
        <div className="max-w-3xl mx-auto px-4 sm:px-6 pt-6 pb-[calc(1.5rem+env(safe-area-inset-bottom))] flex flex-col sm:flex-row items-center justify-between gap-2 text-xs text-neutral-500 dark:text-neutral-400">
          <span className="text-center sm:text-left">Hobby project · AI-generated · informational only — not medical advice. Use at your own risk.</span>
          <div className="flex items-center gap-4 uppercase tracking-[0.14em] shrink-0">
            <Link to="/" className="hover:text-neutral-900 dark:hover:text-white">Home</Link>
            <Link to="/privacy" className="hover:text-neutral-900 dark:hover:text-white">Privacy</Link>
          </div>
        </div>
      </footer>
    </div>
  )
}

export default TermsOfService
